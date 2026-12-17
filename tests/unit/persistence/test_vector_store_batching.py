"""Batched vector-store operations: pgvector executemany + IN-filtered
summary lookups (pgvector, the local numpy store)."""

from __future__ import annotations

import pytest

from repowise.core.persistence.vector_store.in_memory import InMemoryVectorStore
from repowise.core.persistence.vector_store.numpy_store import NumpyVectorStore
from repowise.core.persistence.vector_store.pgvector_store import (
    PgVectorStore,
    _summary_payload,
)
from repowise.core.persistence.vector_store._base import (
    EMBED_TEXT_MAX_CHARS,
    consume_truncated_embed_count,
)
from repowise.core.providers.embedding.base import KeylessEmbedder, MockEmbedder

# ---------------------------------------------------------------------------
# Fake async-SQLAlchemy session plumbing
# ---------------------------------------------------------------------------


class _FakeResult:
    def __init__(self, rows: list[tuple]) -> None:
        self._rows = rows

    def fetchall(self) -> list[tuple]:
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _FakeSession:
    """Records every execute() call; serves canned rows."""

    def __init__(self, rows: list[tuple] | None = None) -> None:
        self.executed: list[tuple[str, object]] = []
        self.commits = 0
        self._rows = rows or []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, stmt, params=None):
        self.executed.append((str(stmt), params))
        return _FakeResult(self._rows)

    async def commit(self):
        self.commits += 1


def _factory(session: _FakeSession):
    def make() -> _FakeSession:
        return session

    return make


# ---------------------------------------------------------------------------
# pgvector embed_batch — one executemany, not N round-trips
# ---------------------------------------------------------------------------


async def test_pg_embed_batch_single_executemany() -> None:
    session = _FakeSession()
    store = PgVectorStore(_factory(session), MockEmbedder())

    await store.embed_batch([("p1", "alpha", {}), ("p2", "beta", {}), ("p3", "gamma", {})])

    assert len(session.executed) == 1  # one statement, list-of-params
    stmt, params = session.executed[0]
    assert "UPDATE wiki_pages SET embedding" in stmt
    assert isinstance(params, list) and len(params) == 3
    assert [p["pid"] for p in params] == ["p1", "p2", "p3"]
    assert all(p["emb"].startswith("[") for p in params)
    assert session.commits == 1


async def test_pg_embed_batch_empty_is_noop() -> None:
    session = _FakeSession()
    store = PgVectorStore(_factory(session), MockEmbedder())
    await store.embed_batch([])
    assert session.executed == []


# ---------------------------------------------------------------------------
# pgvector embed_and_upsert — one UPDATE, capped text, keyless tally skip
# ---------------------------------------------------------------------------


async def test_pg_embed_and_upsert_single_update() -> None:
    session = _FakeSession()
    store = PgVectorStore(_factory(session), MockEmbedder())

    await store.embed_and_upsert("p1", "alpha", {"page_type": "file_page"})

    assert len(session.executed) == 1
    stmt, params = session.executed[0]
    assert "UPDATE wiki_pages SET embedding" in stmt
    assert isinstance(params, dict)
    assert params["pid"] == "p1"
    assert params["emb"].startswith("[") and params["emb"].endswith("]")
    assert session.commits == 1


async def test_pg_embed_and_upsert_long_text_caps_for_semantic_embedder() -> None:
    session = _FakeSession()
    store = PgVectorStore(_factory(session), MockEmbedder())
    consume_truncated_embed_count()  # clear the process-wide tally

    long = "x" * (EMBED_TEXT_MAX_CHARS + 10)
    await store.embed_and_upsert("p1", long, {})

    # The capped text still produced a valid vector, and the loss was reported.
    assert session.commits == 1
    assert consume_truncated_embed_count() == 1


async def test_pg_embed_and_upsert_keyless_long_text_skips_the_tally() -> None:
    session = _FakeSession()
    store = PgVectorStore(_factory(session), KeylessEmbedder())
    consume_truncated_embed_count()

    long = "x" * (EMBED_TEXT_MAX_CHARS + 10)
    await store.embed_and_upsert("p1", long, {})

    # A keyless run's hash vectors carry no meaning, so a cut lost nothing to
    # report (issue #7438): the write still happened, the tally did not.
    assert session.commits == 1
    assert consume_truncated_embed_count() == 0


# ---------------------------------------------------------------------------
# pgvector get_page_summaries_by_paths — one IN query
# ---------------------------------------------------------------------------


async def test_pg_batch_summaries_single_query_first_row_wins() -> None:
    rows = [
        ("a.py", "Summary of a", {"exports": ["A"]}),
        ("a.py", "duplicate row ignored", {}),
        ("b.py", "Summary of b", '{"exports": ["B1", "B2"]}'),
        ("c.py", "", {}),  # empty summary dropped
    ]
    session = _FakeSession(rows=rows)
    store = PgVectorStore(_factory(session), MockEmbedder())

    out = await store.get_page_summaries_by_paths(["a.py", "b.py", "c.py"])

    assert len(session.executed) == 1
    stmt, params = session.executed[0]
    assert "target_path IN" in stmt
    assert params == {"paths": ["a.py", "b.py", "c.py"]}
    assert out == {
        "a.py": {"summary": "Summary of a", "key_exports": ["A"]},
        "b.py": {"summary": "Summary of b", "key_exports": ["B1", "B2"]},
    }


async def test_pg_batch_summaries_empty_paths() -> None:
    session = _FakeSession()
    store = PgVectorStore(_factory(session), MockEmbedder())
    assert await store.get_page_summaries_by_paths([]) == {}
    assert session.executed == []


def test_summary_payload_matches_single_path_parsing() -> None:
    assert _summary_payload("x" * 600, {"exports": ["E"]}) == {
        "summary": "x" * 500,
        "key_exports": ["E"],
    }
    assert _summary_payload(None, "not json") == {"summary": "", "key_exports": []}


# ---------------------------------------------------------------------------
# Numpy store summaries by path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_numpy_batch_summaries_roundtrip(tmp_path) -> None:
    store = NumpyVectorStore(tmp_path / "vectors", MockEmbedder())
    try:
        await store.embed_batch(
            [
                ("p1", "Summary text for module a", {"target_path": "a.py"}),
                ("p2", "Summary text for module b", {"target_path": "b.py"}),
                ("p3", "Summary text for module c", {"target_path": "c.py"}),
                ("p4", "", {"target_path": "empty.py", "content": ""}),
            ]
        )
        batch = await store.get_page_summaries_by_paths(
            ["a.py", "c.py", "missing.py", "weird'name.py", "empty.py"]
        )
        singles = {p: await store.get_page_summary_by_path(p) for p in ("a.py", "c.py")}
        assert set(batch) == {"a.py", "c.py"}
        for p in ("a.py", "c.py"):
            assert batch[p]["summary"] == singles[p]["summary"]
        assert await store.get_page_summary_by_path("missing.py") is None
    finally:
        await store.close()


# ---------------------------------------------------------------------------
# delete_many — bulk removal of swept page embeddings
# ---------------------------------------------------------------------------


async def test_in_memory_delete_many_removes_only_listed_ids() -> None:
    store = InMemoryVectorStore(MockEmbedder())
    await store.embed_batch([("p1", "a", {}), ("p2", "b", {}), ("p3", "c", {})])

    await store.delete_many(["p1", "p3"])

    assert await store.list_page_ids() == {"p2"}


async def test_in_memory_delete_many_empty_is_noop() -> None:
    store = InMemoryVectorStore(MockEmbedder())
    await store.embed_batch([("p1", "a", {})])
    await store.delete_many([])
    assert await store.list_page_ids() == {"p1"}


async def test_pg_delete_many_single_update_with_in_params() -> None:
    session = _FakeSession()
    store = PgVectorStore(_factory(session), MockEmbedder())

    await store.delete_many(["p1", "p2", "p3"])

    assert len(session.executed) == 1
    stmt, params = session.executed[0]
    assert "UPDATE wiki_pages SET embedding = NULL" in stmt
    assert "id IN" in stmt
    assert params == {"ids": ["p1", "p2", "p3"]}
    assert session.commits == 1


async def test_pg_delete_many_empty_is_noop() -> None:
    session = _FakeSession()
    store = PgVectorStore(_factory(session), MockEmbedder())
    await store.delete_many([])
    assert session.executed == []
    assert session.commits == 0


@pytest.mark.asyncio
async def test_numpy_delete_many_roundtrip(tmp_path) -> None:
    store = NumpyVectorStore(tmp_path / "vectors", MockEmbedder())
    try:
        await store.embed_batch(
            [
                ("p1", "module a", {"target_path": "a.py"}),
                ("p2", "module b", {"target_path": "b.py"}),
                ("weird'id", "module c", {"target_path": "c.py"}),
            ]
        )
        await store.delete_many(["p1", "weird'id", "never-stored"])
        assert await store.list_page_ids() == {"p2"}
        # empty list is a no-op
        await store.delete_many([])
        assert await store.list_page_ids() == {"p2"}
    finally:
        await store.close()
