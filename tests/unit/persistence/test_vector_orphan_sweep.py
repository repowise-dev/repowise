"""update deletes vector ids no SQL row backs, as the FTS sweep does for text.

A vector whose page row is gone — left by an older version, or by a delete
that stopped halfway — used to make ``doctor`` fail its SQL ↔ Vector row
until ``doctor --repair`` ran, while the full-text index heals the same
residue on every command (``FullTextSearch.prune_orphans``). The sweep runs
from the update pipeline's cleanup tail (issue #7324).
"""

from __future__ import annotations

import numpy as np
import pytest

from repowise.core.persistence.models import DecisionRecord
from repowise.core.persistence.vector_store.numpy_store import NumpyVectorStore
from repowise.core.pipeline.incremental.persist_index import (
    IncrementalPersist,
    _vector_keep_ids,
    prune_vector_orphans,
)
from repowise.core.providers.embedding.base import MockEmbedder
from tests.unit.persistence.helpers import insert_repo, make_page_kwargs

LIVE = "file_page:src/a.py"
TOMBSTONED = "file_page:src/retired.py"
ORPHAN = "file_page:src/gone.py"
SHARED = "file_page:src/shared.py"
DECISION = "decision:0123456789abcdef0123456789abcdef"


def _row(page_id: str, dim: int = MockEmbedder.dimensions) -> tuple[str, list[float], dict]:
    rng = np.random.default_rng(abs(hash(page_id)) % 2**32)
    return (
        page_id,
        rng.normal(size=dim).astype(np.float32).tolist(),
        {
            "title": page_id,
            "page_type": "file_page",
            "target_path": "src/x.py",
            "content": f"content of {page_id}",
        },
    )


async def _seed_pages(session, repo_id: str, other_repo_id: str) -> None:
    from repowise.core.persistence.crud import upsert_page

    for repo, page_id, status in (
        (repo_id, LIVE, None),
        (repo_id, TOMBSTONED, "tombstone"),
        (other_repo_id, SHARED, None),
    ):
        kwargs = make_page_kwargs(
            repo, page_id=page_id, target_path=page_id.split(":", 1)[1], title=page_id
        )
        if status:
            kwargs["freshness_status"] = status
        await upsert_page(session, **kwargs)
    session.add(
        DecisionRecord(
            id=DECISION.split(":", 1)[1],
            repository_id=repo_id,
            title="One decision",
            decision="because",
            source="adr",
        )
    )
    await session.commit()


def _ctx(tmp_path, vector_store=None) -> IncrementalPersist:
    return IncrementalPersist(
        repo_path=tmp_path,
        graph_builder=None,
        git_meta_map={},
        dead_code_report=None,
        partial_health_report=None,
        changed_paths=[],
        vector_store=vector_store,
    )


async def _seeded_store(tmp_path) -> NumpyVectorStore:
    store = NumpyVectorStore(tmp_path / ".repowise" / "vectors", MockEmbedder())
    await store.upsert_vectors([_row(i) for i in (LIVE, TOMBSTONED, ORPHAN, SHARED, DECISION)])
    await store.close()
    return store


@pytest.mark.asyncio
async def test_the_sweep_deletes_orphans_and_keeps_every_backed_id(
    tmp_path, async_session
):
    """An id with no live page, other repository or decision behind it goes;
    the other four survive, and nothing is embedded."""
    repo = await insert_repo(async_session)
    other = await insert_repo(async_session, name="other", local_path="/other")
    await _seed_pages(async_session, repo.id, other.id)

    await _seeded_store(tmp_path)
    ctx = _ctx(tmp_path)
    ctx.vector_keep_ids = await _vector_keep_ids(async_session, repo.id)

    await prune_vector_orphans(ctx)

    store = NumpyVectorStore(tmp_path / ".repowise" / "vectors", MockEmbedder())
    assert await store.list_page_ids() == {LIVE, SHARED, DECISION}
    await store.close()


@pytest.mark.asyncio
async def test_the_sweep_skips_a_pending_decision_rekey(tmp_path, async_session):
    """A rekey's undo journal names ids to restore; the sweep leaves the store
    for the run that finishes the rekey, orphan included."""
    repo = await insert_repo(async_session)
    await _seed_pages(async_session, repo.id, repo.id)

    await _seeded_store(tmp_path)
    (tmp_path / ".repowise" / "vectors" / "decision-vectors-abc.undo").write_text("{}")
    ctx = _ctx(tmp_path)
    ctx.vector_keep_ids = await _vector_keep_ids(async_session, repo.id)

    await prune_vector_orphans(ctx)

    store = NumpyVectorStore(tmp_path / ".repowise" / "vectors", MockEmbedder())
    assert await store.list_page_ids() == {LIVE, TOMBSTONED, ORPHAN, SHARED, DECISION}
    await store.close()


@pytest.mark.asyncio
async def test_the_sweep_no_ops_without_a_store(tmp_path, async_session):
    """Fast mode with no store on disk has nothing to sweep; the step still
    runs, so a store an earlier run left behind is always checked."""
    repo = await insert_repo(async_session)
    ctx = _ctx(tmp_path)
    ctx.vector_keep_ids = await _vector_keep_ids(async_session, repo.id)

    await prune_vector_orphans(ctx)

    assert not (tmp_path / ".repowise" / "vectors").exists()
