"""``doctor --repair`` isolates each repository in a shared store (#6748).

Two repositories sharing one database and both indexing files at the same
relative path each own their own ``wiki_pages`` row and ``page_fts`` entry.
Running ``repowise doctor --repair`` in one repository deletes only that
repository's genuine orphans and never touches the other repository's pages
or search entries.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from repowise.cli.commands.doctor_cmd import repo_checks

BODY = (
    "## Overview\n\n"
    "Resolves each import against the package manifest before descending, so "
    "a symlinked workspace member is visited once rather than once per alias "
    "that reaches it. Cycles break on the real path, never the alias.\n"
)
OWN = "file_page:own.py"  # this repository's page
OTHER = "file_page:other.py"  # the other repository's page, in the shared FTS
SHARED = "file_page:scripts/smoke.mjs"  # both have the file; the other owns the row
GONE = "file_page:gone.py"  # no row in any repository: a real orphan


async def _build_store(tmp_path: Path) -> tuple[Path, str, str]:
    import git as gitpython

    from repowise.core.persistence import (
        FullTextSearch,
        create_engine,
        create_session_factory,
        get_session,
    )
    from repowise.core.persistence.crud import upsert_page, upsert_repository
    from repowise.core.persistence.database import init_db
    from repowise.core.persistence.vector_store import NumpyVectorStore
    from repowise.core.providers.embedding.base import MockEmbedder

    repo_path = (tmp_path / "alpha").resolve()
    repo_path.mkdir()
    gitpython.Repo.init(repo_path)
    repowise_dir = repo_path / ".repowise"
    repowise_dir.mkdir()

    engine = create_engine(f"sqlite+aiosqlite:///{repowise_dir / 'wiki.db'}")
    await init_db(engine)
    sf = create_session_factory(engine)
    async with get_session(sf) as session:
        alpha = await upsert_repository(
            session, name="alpha", local_path=str(repo_path), url="https://example.test/alpha"
        )
        beta = await upsert_repository(
            session,
            name="beta",
            local_path=str((tmp_path / "beta").resolve()),
            url="https://example.test/beta",
        )
        for page_id, owner in (
            (OWN, alpha.id),
            (SHARED, alpha.id),
            (OTHER, beta.id),
            (SHARED, beta.id),
        ):
            path = page_id.split(":", 1)[1]
            await upsert_page(
                session,
                page_id=page_id,
                repository_id=owner,
                page_type="file_page",
                title=f"File: {path}",
                content=f"{BODY}\nRepo={owner}\n",
                summary="",
                target_path=path,
                source_hash="",
                model_name="mock",
                provider_name="mock",
            )
        await session.commit()

    fts_alpha = FullTextSearch(engine, repository_id=alpha.id)
    await fts_alpha.ensure_index()
    for page_id in (OWN, SHARED, GONE):
        path = page_id.split(":", 1)[1]
        await fts_alpha.index(
            page_id, f"File: {path}", f"{BODY}\nRepo={alpha.id}\n", summary="", target_path=path
        )
    fts_beta = FullTextSearch(engine, repository_id=beta.id)
    for page_id in (OTHER, SHARED):
        path = page_id.split(":", 1)[1]
        await fts_beta.index(
            page_id, f"File: {path}", f"{BODY}\nRepo={beta.id}\n", summary="", target_path=path
        )
    # alpha's own vector store: its own page, its version of the shared file,
    # and a leftover with no row anywhere.
    store = NumpyVectorStore(repowise_dir / "vectors", embedder=MockEmbedder())
    for page_id in (OWN, SHARED, GONE):
        await store.embed_and_upsert(page_id, BODY, {"title": page_id})
    await store.close()
    await engine.dispose()
    return repo_path, alpha.id, beta.id


async def _entries(repo_path: Path, alpha_id: str, beta_id: str) -> tuple[set[str], set[str], set[str]]:
    from repowise.core.persistence import FullTextSearch, create_engine
    from repowise.core.persistence.vector_store import NumpyVectorStore
    from repowise.core.providers.embedding.base import MockEmbedder

    repowise_dir = repo_path / ".repowise"
    engine = create_engine(f"sqlite+aiosqlite:///{repowise_dir / 'wiki.db'}")
    alpha_fts_ids = await FullTextSearch(engine, repository_id=alpha_id).list_indexed_ids()
    beta_fts_ids = await FullTextSearch(engine, repository_id=beta_id).list_indexed_ids()
    await engine.dispose()
    store = NumpyVectorStore(repowise_dir / "vectors", embedder=MockEmbedder())
    await store.open()
    vector_ids = await store.list_page_ids()
    await store.close()
    return alpha_fts_ids, beta_fts_ids, vector_ids


def _rows(repo_path: Path, repair: bool = False) -> dict[str, tuple[bool, str]]:
    _all_ok, checks = repo_checks._run_repo_checks(repo_path, repair=repair)
    return {c.name: (c.ok, c.detail) for c in checks}


def test_repair_keeps_entries_another_repository_owns(tmp_path: Path) -> None:
    repo_path, alpha_id, beta_id = asyncio.run(_build_store(tmp_path))

    rows = _rows(repo_path)
    assert rows["SQL ↔ FTS Index"] == (False, "0 missing, 1 orphaned")
    assert rows["SQL ↔ Vector Store"] == (False, "0 missing, 1 orphaned")

    _rows(repo_path, repair=True)
    alpha_fts_ids, beta_fts_ids, vector_ids = asyncio.run(_entries(repo_path, alpha_id, beta_id))
    assert alpha_fts_ids == {OWN, SHARED}
    assert beta_fts_ids == {OTHER, SHARED}
    assert vector_ids == {OWN, SHARED}

    rows = _rows(repo_path)
    assert rows["SQL ↔ FTS Index"] == (True, "in sync")
    assert rows["SQL ↔ Vector Store"] == (True, "in sync")


def test_shared_store_colliding_paths_stay_in_sync_and_repair_is_noop(tmp_path: Path, monkeypatch) -> None:
    """Two repos in REPOWISE_DB_URL with identical file paths keep zero drift (#6748)."""
    from types import SimpleNamespace

    import git as gitpython
    from sqlalchemy import func, select
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from repowise.core.persistence import FullTextSearch, create_engine, upsert_pages_from_generated
    from repowise.core.persistence.crud import upsert_repository
    from repowise.core.persistence.database import init_db
    from repowise.core.persistence.models import Page
    from repowise.core.persistence.vector_store import NumpyVectorStore
    from repowise.core.providers.embedding.base import MockEmbedder

    shared_db = (tmp_path / "shared.db").resolve()
    db_url = f"sqlite+aiosqlite:///{shared_db.as_posix()}"

    repo_a = (tmp_path / "repo-a").resolve()
    repo_b = (tmp_path / "repo-b").resolve()
    for p in (repo_a, repo_b):
        p.mkdir()
        gitpython.Repo.init(p)
        (p / ".repowise").mkdir()

    paths = ("scripts/check-eol.mjs", "scripts/smoke.mjs")

    def _gen(rel: str, tag: str) -> SimpleNamespace:
        return SimpleNamespace(
            page_id=f"file_page:{rel}",
            page_type="file_page",
            title=f"File: {rel}",
            content=f"## Overview\n\n{tag} Reconciles release metadata across packages.\n",
            summary=f"Summary for {tag}",
            digest="",
            target_path=rel,
            source_hash=f"src-{tag}",
            content_hash=f"cnt-{tag}",
            model_name="mock",
            provider_name="mock",
            input_tokens=1,
            output_tokens=1,
            cached_tokens=0,
            generation_level=2,
            confidence=0.9,
            freshness_status="fresh",
            metadata={"file_vocabulary": tag},
            parent_page_id=None,
            display_order=0,
            section_number=None,
            structural_key=None,
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
        )

    async def _seed() -> tuple[str, str]:
        engine = create_engine(db_url)
        await init_db(engine)
        sf = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        async with sf() as session:
            rec_a = await upsert_repository(session, name="repo-a", local_path=str(repo_a))
            rec_b = await upsert_repository(session, name="repo-b", local_path=str(repo_b))
            for rec, tag in ((rec_a, "alpha"), (rec_b, "beta")):
                await upsert_pages_from_generated(
                    session, [_gen(rel, tag) for rel in paths], rec.id
                )
            await session.commit()
        for rec, repo_dir, tag in ((rec_a, repo_a, "alpha"), (rec_b, repo_b, "beta")):
            fts = FullTextSearch(engine, repository_id=rec.id)
            await fts.ensure_index()
            await fts.index_pages([_gen(rel, tag) for rel in paths])
            store = NumpyVectorStore(repo_dir / ".repowise" / "vectors", embedder=MockEmbedder())
            for rel in paths:
                pid = f"file_page:{rel}"
                await store.embed_and_upsert(
                    pid, f"## {rel}\n\nReconciles release metadata for {tag}.", {"title": pid}
                )
            await store.close()
        await engine.dispose()
        return rec_a.id, rec_b.id

    rec_a_id, rec_b_id = asyncio.run(_seed())
    monkeypatch.setenv("REPOWISE_DB_URL", db_url)

    checks_a = _rows(repo_a)
    checks_b = _rows(repo_b)
    assert checks_a["SQL ↔ FTS Index"] == (True, "in sync")
    assert checks_a["SQL ↔ Vector Store"] == (True, "in sync")
    assert checks_b["SQL ↔ FTS Index"] == (True, "in sync")
    assert checks_b["SQL ↔ Vector Store"] == (True, "in sync")

    _rows(repo_a, repair=True)

    async def _verify() -> None:
        engine2 = create_engine(db_url)
        sf2 = async_sessionmaker(engine2, expire_on_commit=False, class_=AsyncSession)
        async with sf2() as session:
            assert await session.scalar(select(func.count()).select_from(Page)) == 4
        assert await FullTextSearch(engine2, repository_id=rec_a_id).list_indexed_ids() == {
            f"file_page:{p}" for p in paths
        }
        assert await FullTextSearch(engine2, repository_id=rec_b_id).list_indexed_ids() == {
            f"file_page:{p}" for p in paths
        }
        await engine2.dispose()

    asyncio.run(_verify())
