"""Unit tests for Embedder and VectorStore.

Tests use MockEmbedder (8-dim, deterministic, zero deps) and
InMemoryVectorStore (cosine similarity, no external deps), and the local
NumpyVectorStore (``.repowise/vectors``). Its persistence, concurrency and
conversion tests live in ``test_numpy_vector_store.py``.
"""

from __future__ import annotations

import logging
import math

import pytest

from repowise.core.providers.embedding.base import Embedder, MockEmbedder

# ---------------------------------------------------------------------------
# MockEmbedder
# ---------------------------------------------------------------------------


async def test_mock_embedder_returns_unit_vectors():
    emb = MockEmbedder()
    vecs = await emb.embed(["hello world", "goodbye moon"])
    for vec in vecs:
        norm = math.sqrt(sum(x * x for x in vec))
        assert abs(norm - 1.0) < 1e-6, f"Vector is not unit length: norm={norm}"


async def test_mock_embedder_returns_correct_dimension():
    emb = MockEmbedder()
    vecs = await emb.embed(["test"])
    assert len(vecs[0]) == MockEmbedder.dimensions


async def test_mock_embedder_is_deterministic():
    emb = MockEmbedder()
    v1 = (await emb.embed(["hello"]))[0]
    v2 = (await emb.embed(["hello"]))[0]
    assert v1 == v2


async def test_mock_embedder_different_texts_different_vectors():
    emb = MockEmbedder()
    v1 = (await emb.embed(["hello"]))[0]
    v2 = (await emb.embed(["goodbye"]))[0]
    assert v1 != v2


async def test_mock_embedder_batch_equals_individual():
    emb = MockEmbedder()
    texts = ["alpha", "beta", "gamma"]
    batch = await emb.embed(texts)
    for i, text in enumerate(texts):
        individual = (await emb.embed([text]))[0]
        assert batch[i] == individual


async def test_mock_embedder_satisfies_protocol():
    emb = MockEmbedder()
    assert isinstance(emb, Embedder)


# ---------------------------------------------------------------------------
# InMemoryVectorStore
# ---------------------------------------------------------------------------


async def test_in_memory_store_empty_search_returns_empty(in_memory_vector_store):
    results = await in_memory_vector_store.search("anything", limit=5)
    assert results == []


async def test_in_memory_store_upsert_and_search(in_memory_vector_store):
    await in_memory_vector_store.embed_and_upsert(
        "page1",
        "Python decorator pattern for caching",
        {
            "title": "Decorators",
            "page_type": "file_page",
            "target_path": "src/cache.py",
            "content": "Python decorator pattern for caching",
        },
    )
    results = await in_memory_vector_store.search("Python decorator caching")
    assert len(results) == 1
    assert results[0].page_id == "page1"
    assert results[0].title == "Decorators"


async def test_in_memory_store_search_returns_closest(in_memory_vector_store):
    """Store two pages; query text similar to page1 should rank page1 first."""
    await in_memory_vector_store.embed_and_upsert(
        "p1",
        "Python decorator pattern",
        {
            "title": "p1",
            "page_type": "file_page",
            "target_path": "a.py",
            "content": "Python decorator pattern",
        },
    )
    await in_memory_vector_store.embed_and_upsert(
        "p2",
        "Rust ownership and borrowing",
        {
            "title": "p2",
            "page_type": "file_page",
            "target_path": "b.py",
            "content": "Rust ownership and borrowing",
        },
    )
    results = await in_memory_vector_store.search("Python decorator pattern", limit=2)
    assert results[0].page_id == "p1"


async def test_in_memory_store_limit_respected(in_memory_vector_store):
    for i in range(10):
        await in_memory_vector_store.embed_and_upsert(
            f"page{i}",
            f"content number {i}",
            {
                "title": f"Page {i}",
                "page_type": "file_page",
                "target_path": f"f{i}.py",
                "content": f"content number {i}",
            },
        )
    results = await in_memory_vector_store.search("content", limit=3)
    assert len(results) == 3


async def test_in_memory_store_delete_removes_entry(in_memory_vector_store):
    await in_memory_vector_store.embed_and_upsert(
        "to-delete",
        "transient content",
        {
            "title": "tmp",
            "page_type": "file_page",
            "target_path": "t.py",
            "content": "transient content",
        },
    )
    assert len(in_memory_vector_store) == 1

    await in_memory_vector_store.delete("to-delete")
    assert len(in_memory_vector_store) == 0

    results = await in_memory_vector_store.search("transient")
    assert results == []


async def test_in_memory_store_delete_nonexistent_is_safe(in_memory_vector_store):
    """Deleting a page that doesn't exist should not raise."""
    await in_memory_vector_store.delete("ghost-page")


async def test_in_memory_store_upsert_overwrites(in_memory_vector_store):
    meta = {
        "title": "v1",
        "page_type": "file_page",
        "target_path": "a.py",
        "content": "version one",
    }
    await in_memory_vector_store.embed_and_upsert("p", "version one", meta)
    assert len(in_memory_vector_store) == 1

    meta2 = {
        "title": "v2",
        "page_type": "file_page",
        "target_path": "a.py",
        "content": "version two",
    }
    await in_memory_vector_store.embed_and_upsert("p", "version two", meta2)
    assert len(in_memory_vector_store) == 1  # still one entry

    results = await in_memory_vector_store.search("version two")
    assert results[0].title == "v2"


async def test_in_memory_store_score_between_zero_and_one(in_memory_vector_store):
    """Cosine similarity is in [-1, 1]; for unit vectors all positive texts give ≥ 0."""
    await in_memory_vector_store.embed_and_upsert(
        "p1",
        "machine learning algorithms",
        {
            "title": "ML",
            "page_type": "file_page",
            "target_path": "ml.py",
            "content": "machine learning algorithms",
        },
    )
    results = await in_memory_vector_store.search("machine learning")
    assert 0.0 <= results[0].score <= 1.0


async def test_in_memory_store_snippet_truncated(in_memory_vector_store):
    long_content = "x" * 500
    await in_memory_vector_store.embed_and_upsert(
        "p",
        long_content,
        {"title": "t", "page_type": "file_page", "target_path": "f.py", "content": long_content},
    )
    results = await in_memory_vector_store.search(long_content[:10])
    assert len(results[0].snippet) <= 200


async def test_in_memory_store_search_type_is_vector(in_memory_vector_store):
    await in_memory_vector_store.embed_and_upsert(
        "p",
        "text",
        {"title": "t", "page_type": "file_page", "target_path": "f.py", "content": "text"},
    )
    results = await in_memory_vector_store.search("text")
    assert results[0].search_type == "vector"


async def test_in_memory_store_close_clears(in_memory_vector_store):
    await in_memory_vector_store.embed_and_upsert(
        "p",
        "text",
        {"title": "t", "page_type": "file_page", "target_path": "f.py", "content": "text"},
    )
    await in_memory_vector_store.close()
    assert len(in_memory_vector_store) == 0


# ---------------------------------------------------------------------------
# embed_batch
# ---------------------------------------------------------------------------


async def test_in_memory_embed_batch_empty_is_noop(in_memory_vector_store):
    await in_memory_vector_store.embed_batch([])
    assert len(in_memory_vector_store) == 0


async def test_in_memory_embed_batch_matches_single_path(mock_embedder):
    """embed_batch must produce the same stored vectors as N embed_and_upsert calls."""
    from repowise.core.persistence.vector_store import InMemoryVectorStore

    items = [
        (
            f"p{i}",
            f"content number {i}",
            {
                "title": f"Page {i}",
                "page_type": "file_page",
                "target_path": f"f{i}.py",
                "content": f"content number {i}",
            },
        )
        for i in range(5)
    ]

    batched = InMemoryVectorStore(mock_embedder)
    await batched.embed_batch(items)

    single = InMemoryVectorStore(mock_embedder)
    for page_id, text, meta in items:
        await single.embed_and_upsert(page_id, text, meta)

    assert len(batched) == len(single) == 5
    # Identical query results prove vectors + metadata landed identically.
    bq = await batched.search("content number 2", limit=5)
    sq = await single.search("content number 2", limit=5)
    assert [(r.page_id, r.title) for r in bq] == [(r.page_id, r.title) for r in sq]


async def test_in_memory_embed_batch_searchable(in_memory_vector_store):
    await in_memory_vector_store.embed_batch(
        [
            (
                "p1",
                "Python decorator pattern",
                {"title": "Dec", "page_type": "file_page", "target_path": "a.py", "content": "Python decorator pattern"},
            ),
            (
                "p2",
                "Rust ownership model",
                {"title": "Rust", "page_type": "file_page", "target_path": "b.py", "content": "Rust ownership model"},
            ),
        ]
    )
    assert len(in_memory_vector_store) == 2
    results = await in_memory_vector_store.search("Python decorator pattern", limit=2)
    assert results[0].page_id == "p1"


async def test_base_embed_batch_default_uses_single_path(mock_embedder):
    """A backend that does NOT override embed_batch falls back to the ABC's
    sequential default, which must still upsert every item correctly.
    """
    from repowise.core.persistence.vector_store import VectorStore

    class _CountingStore(VectorStore):
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def embed_and_upsert(self, page_id, text, metadata):
            self.calls.append(page_id)

        async def search(self, query, limit=10):
            return []

        async def delete(self, page_id):
            return None

        async def close(self):
            return None

    store = _CountingStore()
    await store.embed_batch([("a", "x", {}), ("b", "y", {})])
    assert store.calls == ["a", "b"]


# ---------------------------------------------------------------------------
# NumpyVectorStore contract
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["memory", "numpy"])
@pytest.mark.parametrize("mapping", [
    {"source'quoted": "occupied", "occupied": "new"},
    {"source'quoted": "occupied", "occupied": "source'quoted"},
])
async def test_copy_vectors_preserves_source_values_and_metadata(
    backend, mapping, tmp_path, mock_embedder, monkeypatch
):
    from unittest.mock import AsyncMock

    from repowise.core.persistence.vector_store import InMemoryVectorStore, NumpyVectorStore

    if backend == "numpy":
        store = NumpyVectorStore(tmp_path / "copies", mock_embedder)
    else:
        store = InMemoryVectorStore(mock_embedder)
    source = ([0.25] * mock_embedder.dimensions, {"title": "Source", "content": "Retained"})
    occupied = ([0.75] * mock_embedder.dimensions, {"title": "Occupied", "content": "Other"})
    try:
        await store.upsert_vectors([
            ("source'quoted", *source), ("occupied", *occupied),
            ("unrelated", [0.5] * mock_embedder.dimensions, {"title": "Keep"}),
            ("identical", *source),
            ("different-metadata", source[0], {"title": "Different"}),
        ])
        if backend == "numpy":
            before = await store.snapshot_vectors(
                {"source'quoted", "occupied", "unrelated", "identical", "different-metadata"}
            )
        else:
            before = dict(store._store)
        embed = AsyncMock(side_effect=AssertionError("Copy must not embed"))
        monkeypatch.setattr(mock_embedder, "embed", embed)

        assert await store.vectors_match({"source'quoted", "identical"})
        assert not await store.vectors_match({"source'quoted", "occupied"})
        assert not await store.vectors_match({"source'quoted", "different-metadata"})
        assert not await store.vectors_match({"source'quoted", "absent"})
        assert await store.copy_vectors({**mapping, "missing": "absent"}) == set(mapping)
        assert await store.copy_vectors({}) == set()

        if backend == "numpy":
            after = {k: v for k, v in (await store.snapshot_vectors(
                set(before) | set(mapping.values()) | {"absent"}
            )).items() if v is not None}
            for old, new in mapping.items():
                assert after[new] == {**before[old], "page_id": new}
        else:
            after = store._store
            for old, new in mapping.items():
                assert after[new] == before[old]
        assert after["unrelated"] == before["unrelated"]
        assert set(mapping) <= set(after)
        assert "absent" not in after
        embed.assert_not_called()
    finally:
        await store.close()


def _numpy_store(tmp_path, embedder):
    from repowise.core.persistence.vector_store import NumpyVectorStore

    return NumpyVectorStore(tmp_path / "vectors", embedder)


@pytest.mark.asyncio
async def test_numpy_vector_store_basic(tmp_path, mock_embedder):
    store = _numpy_store(tmp_path, mock_embedder)
    try:
        await store.embed_and_upsert(
            "p1",
            "Python async generators",
            {"title": "Async", "page_type": "file_page", "target_path": "a.py"},
        )
        results = await store.search("Python async generators", limit=5)
        assert len(results) >= 1
        assert results[0].page_id == "p1"
        assert results[0].title == "Async"
        assert results[0].target_path == "a.py"
        assert results[0].search_type == "vector"
        assert results[0].score == pytest.approx(1.0, abs=1e-6)
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_numpy_embed_batch(tmp_path, mock_embedder):
    store = _numpy_store(tmp_path, mock_embedder)
    try:
        await store.embed_batch(
            [
                ("p1", "Python async generators", {"target_path": "a.py"}),
                ("p2", "Rust ownership model", {"target_path": "b.py"}),
            ]
        )
        ids = await store.list_page_ids()
        assert ids == {"p1", "p2"}
    finally:
        await store.close()


class _FixedDimEmbedder:
    """Deterministic embedder with a configurable output dimension."""

    def __init__(self, dimensions: int, model: str | None = None) -> None:
        self.dimensions = dimensions
        if model is not None:
            self._model = model

    async def embed(self, texts: list[str], *, kind: str = "document") -> list[list[float]]:
        del kind
        out: list[list[float]] = []
        for i, _ in enumerate(texts):
            vec = [0.0] * self.dimensions
            vec[i % self.dimensions] = 1.0  # unit-length
            out.append(vec)
        return out


@pytest.mark.asyncio
async def test_numpy_reindex_recreates_store_on_dimension_change(tmp_path, mock_embedder):
    """Switching embedders (mock dim 8 -> dim 1536) rebuilds the store.

    Regression test for #234: a store keeping the old width failed every
    write instead of being rebuilt for the new embedder.
    """
    store = _numpy_store(tmp_path, mock_embedder)
    try:
        await store.embed_and_upsert(
            "p1", "old content", {"target_path": "a.py", "content": "old content"}
        )
    finally:
        await store.close()

    store = _numpy_store(tmp_path, _FixedDimEmbedder(1536))
    try:
        await store.embed_and_upsert(
            "p2", "new content", {"target_path": "b.py", "content": "new content"}
        )
        # The old 8-dim row is gone; the store now holds only the new write.
        assert await store.list_page_ids() == {"p2"}
        results = await store.search("new content", limit=5)
        assert {r.page_id for r in results} == {"p2"}
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_numpy_tells_same_width_models_apart_without_dropping_rows(tmp_path):
    """Two models of one width are told apart by the recorded embedder.

    The other model's rows are kept (one scoped write must not take every other
    page out of search) and the store is marked mixed, so neither model reuses
    a vector the other wrote. A reset (what reindex does) starts it clean.
    """
    from repowise.core.persistence.vector_store.numpy_store import read_vector_manifest

    store = _numpy_store(tmp_path, _FixedDimEmbedder(16, model="model-a"))
    await store.embed_and_upsert("p1", "a", {"target_path": "a.py"})
    assert read_vector_manifest(tmp_path / "vectors")["embedder"] == "_FixedDimEmbedder:model-a"
    assert await store.holds_current_vectors() is True

    other = _numpy_store(tmp_path, _FixedDimEmbedder(16, model="model-b"))
    assert await other.holds_current_vectors() is False
    await other.embed_and_upsert("p2", "b", {"target_path": "b.py"})
    assert await other.list_page_ids() == {"p1", "p2"}
    assert read_vector_manifest(tmp_path / "vectors")["embedder"] == "mixed"
    assert await other.holds_current_vectors() is False
    assert await store.holds_current_vectors() is False
    assert await other.holds_other_model() is True

    await other.reset()
    await other.embed_and_upsert("p2", "b", {"target_path": "b.py"})
    assert read_vector_manifest(tmp_path / "vectors")["embedder"] == "_FixedDimEmbedder:model-b"
    assert await other.holds_current_vectors() is True
    assert await other.holds_other_model() is False


@pytest.mark.asyncio
@pytest.mark.parametrize("embedder_cls", ["MockEmbedder", "KeylessEmbedder"])
async def test_numpy_refuses_mock_vectors_over_a_real_store(tmp_path, embedder_cls):
    """Mock-width vectors never replace a store a real embedder filled.

    The width-change rebuild above is the intended one for a real embedder.
    For the mock it traded every real vector for test ones, from whichever
    path opened the store with it, so the writer itself refuses.
    """
    from repowise.core.persistence.vector_store.numpy_store import (
        MockWouldReplaceStoreError,
        read_recorded_vector_dim,
    )
    from repowise.core.providers.embedding import base

    store = _numpy_store(tmp_path, _FixedDimEmbedder(1536))
    try:
        await store.embed_and_upsert("p1", "real", {"target_path": "a.py", "content": "real"})
    finally:
        await store.close()

    store = _numpy_store(tmp_path, getattr(base, embedder_cls)())
    try:
        with pytest.raises(MockWouldReplaceStoreError, match="1536-wide"):
            await store.embed_and_upsert("p2", "mock", {"target_path": "b.py", "content": "mock"})
        assert await store.list_page_ids() == {"p1"}
    finally:
        await store.close()
    assert read_recorded_vector_dim(tmp_path / "vectors") == 1536


# ---------------------------------------------------------------------------
# embed_batch chunking (regression: one giant request lost a whole level)
# ---------------------------------------------------------------------------


class _RecordingEmbedder:
    """Mock-dim embedder that records every embed() call's batch shape."""

    dimensions = 8

    def __init__(self, fail_on_call: int | None = None) -> None:
        self.calls: list[list[str]] = []
        self._fail_on_call = fail_on_call

    async def embed(self, texts: list[str], *, kind: str = "document") -> list[list[float]]:
        del kind
        self.calls.append(list(texts))
        if self._fail_on_call is not None and len(self.calls) == self._fail_on_call:
            raise RuntimeError("simulated 400 max_tokens_per_request")
        return [[1.0] + [0.0] * 7 for _ in texts]


def _items(n: int, text: str = "content") -> list[tuple[str, str, dict]]:
    return [(f"p{i}", text, {"target_path": f"f{i}.py"}) for i in range(n)]


@pytest.mark.asyncio
async def test_in_memory_embed_batch_chunks_requests():
    # Regression: a generation level of 275 full pages went out as ONE
    # embedder request (~560k tokens) and failed OpenAI's 300k cap, silently
    # losing every file-page embedding. Batches must be chunked.
    from repowise.core.persistence.vector_store import InMemoryVectorStore
    from repowise.core.persistence.vector_store._base import EMBED_BATCH_MAX_ITEMS

    emb = _RecordingEmbedder()
    store = InMemoryVectorStore(emb)
    await store.embed_batch(_items(EMBED_BATCH_MAX_ITEMS * 2 + 3))
    assert len(emb.calls) == 3
    assert all(len(c) <= EMBED_BATCH_MAX_ITEMS for c in emb.calls)
    assert len(await store.list_page_ids()) == EMBED_BATCH_MAX_ITEMS * 2 + 3


@pytest.mark.asyncio
async def test_in_memory_embed_batch_caps_text_length():
    from repowise.core.persistence.vector_store import InMemoryVectorStore
    from repowise.core.persistence.vector_store._base import EMBED_TEXT_MAX_CHARS

    emb = _RecordingEmbedder()
    store = InMemoryVectorStore(emb)
    await store.embed_batch(_items(1, text="x" * (EMBED_TEXT_MAX_CHARS + 5_000)))
    assert len(emb.calls[0][0]) == EMBED_TEXT_MAX_CHARS


@pytest.mark.asyncio
async def test_in_memory_single_upsert_caps_text_length():
    from repowise.core.persistence.vector_store import InMemoryVectorStore
    from repowise.core.persistence.vector_store._base import EMBED_TEXT_MAX_CHARS

    emb = _RecordingEmbedder()
    store = InMemoryVectorStore(emb)
    await store.embed_and_upsert(
        "p0", "x" * (EMBED_TEXT_MAX_CHARS + 5_000), {"target_path": "f0.py"}
    )
    assert len(emb.calls[0][0]) == EMBED_TEXT_MAX_CHARS


@pytest.mark.asyncio
async def test_numpy_embed_batch_isolates_failed_chunk(tmp_path):
    # One failing chunk must not sink the rest of the level, but the loss
    # must surface as an error (the old code swallowed it entirely).
    from repowise.core.persistence.vector_store import BatchEmbeddingError
    from repowise.core.persistence.vector_store._base import EMBED_BATCH_MAX_ITEMS

    emb = _RecordingEmbedder(fail_on_call=2)
    store = _numpy_store(tmp_path, emb)
    try:
        with pytest.raises(BatchEmbeddingError, match="failed during embedding") as caught:
            await store.embed_batch(_items(EMBED_BATCH_MAX_ITEMS * 3))
        assert caught.value.successful_count == EMBED_BATCH_MAX_ITEMS * 2
        assert [item[0] for item in caught.value.failed_items] == [
            f"p{i}" for i in range(EMBED_BATCH_MAX_ITEMS, EMBED_BATCH_MAX_ITEMS * 2)
        ]
        assert len(caught.value.failures) == 1
        assert caught.value.failures[0].stage == "embedding"
        ids = await store.list_page_ids()
        # Chunks 1 and 3 persisted; only chunk 2 was lost.
        assert len(ids) == EMBED_BATCH_MAX_ITEMS * 2
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_numpy_list_page_ids_handles_corrupt_store(tmp_path, mock_embedder, caplog):
    """A damaged store must not crash resume generation."""
    caplog.set_level(logging.WARNING, logger="repowise.core.persistence.vector_store.numpy_store")
    store = _numpy_store(tmp_path, mock_embedder)
    try:
        await store.embed_and_upsert("p1", "test content", {"target_path": "a.py"})
        assert await store.list_page_ids() == {"p1"}

        (tmp_path / "vectors" / "manifest.json").write_text("{not json", encoding="utf-8")
        assert await store.list_page_ids() == set()
        assert "store may be damaged" in caplog.text.lower()
        assert "repowise reindex" in caplog.text.lower()
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_numpy_embed_batch_writes_once_per_batch(tmp_path):
    # Every write is a segment; one write per embedder chunk would leave a
    # large level hundreds of segments behind.
    from repowise.core.persistence.vector_store._base import EMBED_BATCH_MAX_ITEMS
    from repowise.core.persistence.vector_store.numpy_store import read_vector_manifest

    emb = _RecordingEmbedder()
    store = _numpy_store(tmp_path, emb)
    try:
        await store.embed_batch(_items(EMBED_BATCH_MAX_ITEMS * 20))
        assert len(emb.calls) == 20  # embedder requests stay request-sized
        assert len(await store.list_page_ids()) == EMBED_BATCH_MAX_ITEMS * 20
        manifest = read_vector_manifest(tmp_path / "vectors")
        assert manifest["generation"] == 1
        assert len(manifest["segments"]) == 1
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_numpy_embed_batch_repeated_page_keeps_last_row(tmp_path):
    from repowise.core.persistence.vector_store._base import EMBED_BATCH_MAX_ITEMS

    items = _items(EMBED_BATCH_MAX_ITEMS)
    items.append(("p0", "later", {"target_path": "moved.py"}))
    store = _numpy_store(tmp_path, _RecordingEmbedder())
    try:
        await store.embed_batch(items)
        await store.embed_batch(items)
        assert len(await store.list_page_ids()) == EMBED_BATCH_MAX_ITEMS
        assert await store.get_page_summary_by_path("moved.py") is not None
        assert await store.get_page_summary_by_path("f0.py") is None
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_numpy_embed_batch_failed_write_reports_every_chunk(tmp_path, monkeypatch):
    from repowise.core.persistence.vector_store import BatchEmbeddingError
    from repowise.core.persistence.vector_store._base import EMBED_BATCH_MAX_ITEMS

    store = _numpy_store(tmp_path, _RecordingEmbedder())

    def broken_commit(rows, deletes):
        raise OSError("disk full")

    monkeypatch.setattr(store, "_commit", broken_commit)
    try:
        with pytest.raises(BatchEmbeddingError) as caught:
            await store.embed_batch(_items(EMBED_BATCH_MAX_ITEMS * 3))
        assert [f.stage for f in caught.value.failures] == ["persistence"] * 3
        assert caught.value.successful_count == 0
    finally:
        await store.close()
