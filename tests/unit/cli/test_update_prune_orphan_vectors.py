"""``repowise update`` prunes orphaned vectors whose SQL row is gone (#7324).

Mirrors ``FullTextSearch.prune_orphans`` for the vector store: deletes leftover
page and decision vectors with no live SQL row for this repository, sparing
canonical and retained rekeyed decision vectors, never running during a pending
decision rekey, never embedding anything, and never touching missing vectors.
A page of the same id in another repository of the store keeps nothing here.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from repowise.cli.commands.doctor_cmd import repo_checks
from repowise.cli.commands.update_cmd.command import UpdateOutcome, run_update
from repowise.cli.helpers import save_state
from repowise.cli.providers.vector_store import prune_orphaned_vectors
from repowise.core.ingestion.git_indexer import GIT_HISTORY_VERSION, GIT_HISTORY_VERSION_KEY
from repowise.core.persistence.vector_store.numpy_store import read_vector_manifest

BODY = (
    "## Overview\n\n"
    "Resolves each import against the package manifest before descending, so "
    "a symlinked workspace member is visited once rather than once per alias "
    "that reaches it. Cycles break on the real path, never the alias.\n"
)

OWN = "file_page:own.py"
MISSING_VEC = "file_page:missing_vec.py"
TOMBSTONED = "file_page:removed.py"
SHARED = "file_page:scripts/smoke.mjs"  # a page here and in the other repository
OTHER_ONLY = "file_page:scripts/theirs.mjs"  # a page in the other repository alone
ORPHAN_PAGE = "file_page:src/microdot/gone.py"
DECISION_LIVE = "decision:canonical"
DECISION_RETAINED = "decision:retained-source"
DECISION_OTHER = "decision:beta-canonical"
DECISION_ORPHAN = "decision:unbound"


class _FixedWidthEmbedder:
    """Stub embedder standing in for a real non-mock model (384-wide)."""

    dimensions = 384
    _model_name = "test-384"

    async def embed(self, texts: list[str]) -> list[list[float]]:
        raise AssertionError("prune must never call embed()")


async def _seed_repo(tmp_path: Path, *, dim: int = 384) -> tuple[Path, str]:
    import git as gitpython

    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
    )
    from repowise.core.persistence.crud import (
        get_repository_by_path,
        upsert_page,
        upsert_repository,
    )
    from repowise.core.persistence.models import REKEYED_REASON, DecisionAlias, DecisionRecord
    from repowise.core.persistence.vector_store import NumpyVectorStore
    from repowise.core.pipeline.full_index import index_repo_full

    repo_path = (tmp_path / "alpha").resolve()
    repo_path.mkdir()
    git_repo = gitpython.Repo.init(repo_path)
    (repo_path / "own.py").write_text("def own():\n    return 1\n", encoding="utf-8")
    git_repo.index.add(["own.py"])
    actor = gitpython.Actor("test", "test@example.com")
    commit = git_repo.index.commit("init", author=actor, committer=actor)

    repowise_dir = repo_path / ".repowise"
    repowise_dir.mkdir()
    await index_repo_full(repo_path)
    save_state(
        repo_path,
        {
            "last_sync_commit": commit.hexsha,
            "last_docs_commit": commit.hexsha,
            "docs_enabled": False,
            GIT_HISTORY_VERSION_KEY: GIT_HISTORY_VERSION,
        },
    )

    engine = create_engine(f"sqlite+aiosqlite:///{repowise_dir / 'wiki.db'}")
    sf = create_session_factory(engine)
    async with get_session(sf) as session:
        alpha = await get_repository_by_path(session, str(repo_path))
        assert alpha is not None
        beta = await upsert_repository(
            session,
            name="beta",
            local_path=str((tmp_path / "beta").resolve()),
            url="https://example.test/beta",
        )
        for page_id, owner, freshness in (
            (OWN, alpha.id, "fresh"),
            (MISSING_VEC, alpha.id, "fresh"),
            (TOMBSTONED, alpha.id, "tombstone"),
            (SHARED, alpha.id, "fresh"),
            (SHARED, beta.id, "fresh"),
            (OTHER_ONLY, beta.id, "fresh"),
        ):
            path = page_id.split(":", 1)[1]
            await upsert_page(
                session,
                page_id=page_id,
                repository_id=owner,
                page_type="file_page",
                title=f"File: {path}",
                content=BODY,
                summary="",
                target_path=path,
                source_hash="",
                model_name="mock",
                provider_name="mock",
                freshness_status=freshness,
            )
        session.add(
            DecisionRecord(
                id="canonical",
                repository_id=alpha.id,
                title="Keep",
                decision="Keep",
            )
        )
        await session.flush()
        session.add(
            DecisionAlias(
                alias_id="retained-source",
                decision_id="canonical",
                repository_id=alpha.id,
                reason=REKEYED_REASON,
            )
        )
        session.add(
            DecisionRecord(
                id="beta-canonical",
                repository_id=beta.id,
                title="Other repo decision",
                decision="Keep in shared store",
            )
        )
        await session.commit()

    vec = [0.25] * dim
    store = NumpyVectorStore(repowise_dir / "vectors", embedder=_FixedWidthEmbedder())
    await store.upsert_vectors(
        [
            (OWN, vec, {"title": OWN}),
            (TOMBSTONED, vec, {"title": TOMBSTONED}),
            (SHARED, vec, {"title": SHARED}),
            (OTHER_ONLY, vec, {"title": OTHER_ONLY}),
            (ORPHAN_PAGE, vec, {"title": ORPHAN_PAGE}),
            (DECISION_LIVE, vec, {"title": "Keep"}),
            (DECISION_RETAINED, vec, {"title": "Keep"}),
            (DECISION_OTHER, vec, {"title": "Other repo decision"}),
            (DECISION_ORPHAN, vec, {"title": "Orphan"}),
        ]
    )
    await store.close()
    await engine.dispose()
    return repo_path, commit.hexsha


async def _vector_ids(repo_path: Path) -> set[str]:
    from repowise.core.persistence.vector_store import NumpyVectorStore
    from repowise.core.providers.embedding.base import MockEmbedder

    store = NumpyVectorStore(repo_path / ".repowise" / "vectors", embedder=MockEmbedder())
    try:
        await store.open()
        return await store.list_page_ids()
    finally:
        await store.close()


def _run_update(repo_path: Path, *, dry_run: bool = False) -> UpdateOutcome:
    return run_update(
        path=str(repo_path),
        provider_name=None,
        model=None,
        since=None,
        reasoning=None,
        cascade_budget=None,
        dry_run=dry_run,
        workspace=False,
        no_workspace=True,
        repo_alias=None,
    )


def test_update_prunes_orphan_vectors_and_keeps_shared_and_decisions(
    tmp_path: Path, monkeypatch
) -> None:
    from repowise.core.providers.embedding.base import MockEmbedder

    repo_path, _ = asyncio.run(_seed_repo(tmp_path))

    async def _forbid_embed(self, texts):
        raise AssertionError("orphan prune must not embed anything")

    monkeypatch.setattr(MockEmbedder, "embed", _forbid_embed)

    # Dry run leaves every vector untouched.
    dry_outcome = _run_update(repo_path, dry_run=True)
    assert dry_outcome == UpdateOutcome.NOOP
    assert ORPHAN_PAGE in asyncio.run(_vector_ids(repo_path))

    # Real update prunes orphans (page, decision, tombstone) without touching
    # live pages, canonical/rekeyed decisions, other-repo decisions, or missing vectors.
    outcome = _run_update(repo_path)
    assert outcome == UpdateOutcome.NOOP

    remaining = asyncio.run(_vector_ids(repo_path))
    assert remaining == {OWN, SHARED, DECISION_LIVE, DECISION_RETAINED, DECISION_OTHER}
    assert MISSING_VEC not in remaining

    manifest = read_vector_manifest(repo_path / ".repowise" / "vectors")
    assert manifest is not None
    assert manifest["dim"] == 384
    assert manifest["embedder"] == "_FixedWidthEmbedder:test-384"

    _all_ok, checks = repo_checks._run_repo_checks(repo_path, repair=False)
    vec_row = next(c for c in checks if c.name == "SQL ↔ Vector Store")
    assert "0 orphaned" in vec_row.detail
    assert "1 missing" in vec_row.detail


def test_update_after_commit_prunes_orphan_vectors(tmp_path: Path, monkeypatch) -> None:
    import git as gitpython

    from repowise.core.providers.embedding.base import MockEmbedder

    repo_path, _ = asyncio.run(_seed_repo(tmp_path))
    git_repo = gitpython.Repo(repo_path)
    (repo_path / "own.py").write_text("def own():\n    return 2\n", encoding="utf-8")
    git_repo.index.add(["own.py"])
    actor = gitpython.Actor("test", "test@example.com")
    git_repo.index.commit("bump return value", author=actor, committer=actor)

    async def _forbid_embed(self, texts):
        raise AssertionError("orphan prune must not embed anything")

    monkeypatch.setattr(MockEmbedder, "embed", _forbid_embed)

    outcome = _run_update(repo_path)
    assert outcome == UpdateOutcome.REGENERATED

    remaining = asyncio.run(_vector_ids(repo_path))
    assert remaining == {OWN, SHARED, DECISION_LIVE, DECISION_RETAINED, DECISION_OTHER}
    assert MISSING_VEC not in remaining


def test_prune_skips_when_decision_rekey_is_pending(tmp_path: Path) -> None:
    repo_path, _ = asyncio.run(_seed_repo(tmp_path))
    store_dir = repo_path / ".repowise" / "vectors"
    (store_dir / "decision-vectors-alpha.undo").write_text("{}", encoding="utf-8")

    pruned = asyncio.run(prune_orphaned_vectors(repo_path))

    assert pruned == 0
    remaining = asyncio.run(_vector_ids(repo_path))
    assert {ORPHAN_PAGE, DECISION_ORPHAN, TOMBSTONED} <= remaining
