"""NumpyVectorStore: persistence, readers following writers, locking, old stores.

The search contract shared with the other stores is in ``test_vector_store.py``.
"""

from __future__ import annotations

import asyncio
import json
import random
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from repowise.core.persistence.vector_store import numpy_store
from repowise.core.persistence.vector_store.numpy_store import (
    LOCK_NAME,
    MANIFEST_NAME,
    NumpyVectorStore,
    VectorStoreUnreadableError,
    read_vector_manifest,
    store_open_fix_hint,
)
from repowise.core.providers.embedding.base import MockEmbedder


class _VecEmbedder:
    """Returns a vector chosen by the test for each text (``"v:<i>"``)."""

    def __init__(self, table: dict[str, list[float]], model: str = "test-model") -> None:
        self._table = table
        self.dimensions = len(next(iter(table.values())))
        self._model = model

    async def embed(self, texts: list[str], *, kind: str = "document") -> list[list[float]]:
        del kind
        return [self._table[t] for t in texts]


def _rows(n: int, dim: int, seed: int = 0, prefix: str = "p") -> list[tuple[str, list[float], dict]]:
    rng = np.random.default_rng(seed)
    out = []
    for i in range(n):
        vec = rng.normal(size=dim).astype(np.float32)
        out.append(
            (
                f"{prefix}{i}",
                vec.tolist(),
                {
                    "title": f"T{i}",
                    "page_type": "file_page",
                    "target_path": f"src/{prefix}{i}.py",
                    "content": f"content of {prefix}{i}",
                },
            )
        )
    return out


def _store(path: Path, dim: int = 16) -> NumpyVectorStore:
    return NumpyVectorStore(path, _VecEmbedder({"q": [1.0] + [0.0] * (dim - 1)}))


def _brute_top(rows: dict[str, list[float]], q: list[float], k: int) -> list[tuple[str, float]]:
    ids = list(rows)
    mat = np.asarray([rows[i] for i in ids], dtype=np.float64)
    qv = np.asarray(q, dtype=np.float64)
    scores = mat @ qv / (np.linalg.norm(mat, axis=1) * np.linalg.norm(qv))
    order = np.argsort(-scores, kind="stable")[:k]
    return [(ids[i], float(scores[i])) for i in order]


# ---------------------------------------------------------------------------
# Layout and manifest
# ---------------------------------------------------------------------------


async def test_nothing_is_created_until_the_first_write(tmp_path):
    store = _store(tmp_path / "vectors")
    assert await store.search_by_vector([1.0] * 16) == []
    assert await store.list_page_ids() == set()
    await store.delete_many(["p1"])
    assert not (tmp_path / "vectors").exists()


async def test_manifest_records_what_the_store_holds(tmp_path):
    store = _store(tmp_path / "vectors")
    await store.upsert_vectors(_rows(5, 16))
    manifest = read_vector_manifest(tmp_path / "vectors")
    assert manifest["format"] == numpy_store.FORMAT_VERSION
    assert manifest["dim"] == 16
    assert manifest["dtype"] == "float32"
    assert manifest["embedder"] == "_VecEmbedder:test-model"
    assert manifest["rows"] == 5
    assert manifest["generation"] == 1
    assert manifest["store_id"]
    seg = manifest["segments"][0]["name"]
    stored = np.load(tmp_path / "vectors" / f"{seg}.npy")
    assert stored.dtype == np.float32 and stored.shape == (5, 16)


async def test_a_newer_format_is_refused_with_a_reindex_hint(tmp_path):
    store = _store(tmp_path / "vectors")
    await store.upsert_vectors(_rows(2, 16))
    path = tmp_path / "vectors" / MANIFEST_NAME
    manifest = json.loads(path.read_text())
    manifest["format"] = numpy_store.FORMAT_VERSION + 1
    path.write_text(json.dumps(manifest))
    with pytest.raises(VectorStoreUnreadableError) as caught:
        await _store(tmp_path / "vectors").open()
    assert "reindex" in store_open_fix_hint(caught.value)


# ---------------------------------------------------------------------------
# Exact search
# ---------------------------------------------------------------------------


async def test_search_matches_brute_force_cosine(tmp_path):
    rows = _rows(500, 32, seed=3)
    # Not unit length on purpose: cosine, not the raw dot product.
    rows = [(pid, [v * (1 + i % 7) for v in vec], meta) for i, (pid, vec, meta) in enumerate(rows)]
    store = _store(tmp_path / "vectors", dim=32)
    await store.upsert_vectors(rows)
    model = {pid: vec for pid, vec, _ in rows}
    rng = np.random.default_rng(9)
    for _ in range(25):
        q = rng.normal(size=32).tolist()
        ours = await store.search_by_vector(q, limit=10)
        expected = _brute_top(model, q, 10)
        assert [r.page_id for r in ours] == [pid for pid, _ in expected]
        for r, (_, score) in zip(ours, expected, strict=True):
            assert abs(r.score - score) < 1e-6


async def test_search_by_vector_of_the_wrong_width_names_reindex(tmp_path):
    store = _store(tmp_path / "vectors")
    await store.upsert_vectors(_rows(3, 16))
    with pytest.raises(ValueError, match="reindex"):
        await store.search_by_vector([1.0] * 8)


# ---------------------------------------------------------------------------
# Segments, tombstones, compaction
# ---------------------------------------------------------------------------


async def test_random_writes_and_deletes_match_a_dict_model(tmp_path):
    """Many small writes and deletes, through tail and full merges."""
    rnd = random.Random(5)
    store = _store(tmp_path / "vectors", dim=8)
    model: dict[str, tuple[list[float], str]] = {}
    for step in range(120):
        if model and rnd.random() < 0.3:
            victims = rnd.sample(sorted(model), k=min(len(model), rnd.randint(1, 20)))
            await store.delete_many([*victims, "never-stored"])
            for v in victims:
                model.pop(v)
        else:
            batch = []
            for _ in range(rnd.randint(1, 25)):
                pid = f"p{rnd.randint(0, 300)}"
                vec = [rnd.uniform(-1, 1) for _ in range(8)]
                path = f"src/{pid}-{step}.py"
                batch.append((pid, vec, {"target_path": path, "content": path}))
                model[pid] = (vec, path)
            await store.upsert_vectors(batch)
        manifest = read_vector_manifest(tmp_path / "vectors")
        assert len(manifest["segments"]) <= numpy_store._MAX_SEGMENTS + 1
        assert manifest["rows"] == len(model)

    fresh = _store(tmp_path / "vectors", dim=8)
    assert await fresh.list_page_ids() == set(model)
    for vec, path in model.values():
        top = await fresh.search_by_vector(vec, limit=1)
        assert top[0].score == pytest.approx(1.0, abs=1e-5)
        assert await fresh.get_page_summary_by_path(path) is not None
    # Only the segments the manifest names are left on disk.
    names = {s["name"] for s in read_vector_manifest(tmp_path / "vectors")["segments"]}
    on_disk = {p.name.split(".", 1)[0] for p in (tmp_path / "vectors").glob("seg-*")}
    assert on_disk == names


# ---------------------------------------------------------------------------
# Readers follow writers
# ---------------------------------------------------------------------------


async def test_an_open_reader_sees_the_next_generation_on_its_next_search(tmp_path):
    reader = _store(tmp_path / "vectors", dim=8)
    writer = _store(tmp_path / "vectors", dim=8)
    first = _rows(10, 8, seed=1)
    await writer.upsert_vectors(first)
    assert len(await reader.list_page_ids()) == 10

    later = _rows(5, 8, seed=2, prefix="n")
    await writer.upsert_vectors(later)
    await writer.delete_many(["p0"])
    hits = await reader.search_by_vector(later[0][1], limit=1)
    assert hits[0].page_id == "n0"
    assert "p0" not in await reader.list_page_ids()


async def test_a_reader_survives_its_segments_being_merged_away(tmp_path):
    reader = _store(tmp_path / "vectors", dim=8)
    writer = _store(tmp_path / "vectors", dim=8)
    await writer.upsert_vectors(_rows(20, 8))
    await reader.open()
    for i in range(3 * numpy_store._MAX_SEGMENTS):
        await writer.upsert_vectors(_rows(3, 8, seed=100 + i, prefix=f"w{i}-"))
    ids = await reader.list_page_ids()
    assert len(ids) == 20 + 3 * 3 * numpy_store._MAX_SEGMENTS


async def test_a_rebuilt_store_is_not_mistaken_for_the_old_one(tmp_path):
    """Generation numbers restart in a rebuilt store; the store id does not."""
    reader = _store(tmp_path / "vectors", dim=8)
    await _store(tmp_path / "vectors", dim=8).upsert_vectors(_rows(4, 8, prefix="old"))
    assert await reader.list_page_ids() == {f"old{i}" for i in range(4)}

    rebuilt = _store(tmp_path / "vectors", dim=8)
    await rebuilt.reset()
    await rebuilt.upsert_vectors(_rows(4, 8, prefix="new"))
    assert await reader.list_page_ids() == {f"new{i}" for i in range(4)}


async def test_merged_segments_are_swept_once_readers_move_on(tmp_path):
    """A reader maps its segments; Windows keeps a mapped file until it reloads."""
    reader = _store(tmp_path / "vectors", dim=8)
    writer = _store(tmp_path / "vectors", dim=8)
    await writer.upsert_vectors(_rows(30, 8))
    await reader.open()
    old = {p.name for p in (tmp_path / "vectors").glob("seg-*")}
    for i in range(2 * numpy_store._MAX_SEGMENTS):
        await writer.upsert_vectors(_rows(40, 8, seed=50 + i, prefix=f"x{i}-"))
    # The reader's next search maps the new view and lets the old files go,
    # so the next write's sweep removes them on every platform.
    assert len(await reader.list_page_ids()) == 30 + 40 * 2 * numpy_store._MAX_SEGMENTS
    await writer.upsert_vectors(_rows(1, 8, seed=99, prefix="last"))
    assert old.isdisjoint({p.name for p in (tmp_path / "vectors").glob("seg-*")})
    assert len(await reader.list_page_ids()) == 30 + 40 * 2 * numpy_store._MAX_SEGMENTS + 1


async def test_a_reader_reading_the_manifest_does_not_fail_the_write(tmp_path):
    store = _store(tmp_path / "vectors", dim=8)
    await store.upsert_vectors(_rows(3, 8))
    manifest = tmp_path / "vectors" / MANIFEST_NAME
    held = threading.Event()

    def hold() -> None:
        with open(manifest, "rb"):
            held.set()
            time.sleep(0.3)

    t = threading.Thread(target=hold)
    t.start()
    held.wait()
    await store.upsert_vectors(_rows(3, 8, seed=4, prefix="q"))
    t.join()
    assert len(await store.list_page_ids()) == 6


# ---------------------------------------------------------------------------
# Crash consistency
# ---------------------------------------------------------------------------


async def test_a_crash_before_the_manifest_swap_leaves_the_previous_store(tmp_path, monkeypatch):
    store = _store(tmp_path / "vectors", dim=8)
    await store.upsert_vectors(_rows(5, 8))
    before = read_vector_manifest(tmp_path / "vectors")

    def crash(self, manifest):
        raise OSError("power cut")

    monkeypatch.setattr(NumpyVectorStore, "_write_manifest", crash)
    with pytest.raises(OSError):
        await store.upsert_vectors(_rows(5, 8, seed=7, prefix="lost"))
    with pytest.raises(OSError):
        await store.delete_many(["p0"])
    monkeypatch.undo()

    assert read_vector_manifest(tmp_path / "vectors") == before
    fresh = _store(tmp_path / "vectors", dim=8)
    assert await fresh.list_page_ids() == {f"p{i}" for i in range(5)}
    # The next write commits and sweeps the orphaned segment.
    await fresh.upsert_vectors(_rows(1, 8, seed=8, prefix="ok"))
    names = {s["name"] for s in read_vector_manifest(tmp_path / "vectors")["segments"]}
    assert {p.name.split(".", 1)[0] for p in (tmp_path / "vectors").glob("seg-*")} == names
    assert not list((tmp_path / "vectors").glob("*.tmp"))


async def test_a_crash_mid_segment_leaves_the_previous_store(tmp_path, monkeypatch):
    store = _store(tmp_path / "vectors", dim=8)
    await store.upsert_vectors(_rows(5, 8))
    real = numpy_store._replace_with_retry

    def flaky(src, dst):
        if dst.suffix == ".snip":
            raise OSError("disk full")
        real(src, dst)

    monkeypatch.setattr(numpy_store, "_replace_with_retry", flaky)
    with pytest.raises(OSError):
        await store.upsert_vectors(_rows(5, 8, seed=7, prefix="lost"))
    monkeypatch.undo()
    assert await _store(tmp_path / "vectors", dim=8).list_page_ids() == {
        f"p{i}" for i in range(5)
    }


# ---------------------------------------------------------------------------
# Writer lock
# ---------------------------------------------------------------------------


async def test_concurrent_writers_in_threads_lose_nothing(tmp_path):
    def write(prefix: str) -> None:
        store = _store(tmp_path / "vectors", dim=8)
        for i in range(10):
            asyncio.run(store.upsert_vectors(_rows(3, 8, seed=i, prefix=f"{prefix}{i}-")))

    threads = [threading.Thread(target=write, args=(f"t{n}",)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(await _store(tmp_path / "vectors", dim=8).list_page_ids()) == 4 * 10 * 3


def test_concurrent_writer_processes_lose_nothing(tmp_path):
    script = textwrap.dedent(
        """
        import asyncio, sys
        from pathlib import Path
        from repowise.core.persistence.vector_store.numpy_store import NumpyVectorStore

        class E:
            dimensions = 4
            async def embed(self, texts, kind="document"):
                return [[1.0, 0, 0, 0] for _ in texts]

        async def main():
            store = NumpyVectorStore(Path(sys.argv[1]), E())
            for i in range(15):
                await store.upsert_vectors(
                    [(f"{sys.argv[2]}-{i}", [1.0, float(i), 0.0, 1.0], {})]
                )
        asyncio.run(main())
        """
    )
    procs = [
        subprocess.Popen([sys.executable, "-c", script, str(tmp_path / "vectors"), f"proc{n}"])
        for n in range(3)
    ]
    assert [p.wait(timeout=120) for p in procs] == [0, 0, 0]
    ids = asyncio.run(_store(tmp_path / "vectors", dim=4).list_page_ids())
    assert len(ids) == 45


def test_a_killed_writer_leaves_no_lock_behind(tmp_path):
    """The lock is the OS's lock on the file, which dies with its process."""
    script = textwrap.dedent(
        """
        import os, sys
        from pathlib import Path
        from repowise.core.persistence.vector_store import numpy_store

        with numpy_store._writer_lock(Path(sys.argv[1])):
            print("locked", flush=True)
            os._exit(1)  # killed while holding it
        """
    )
    out = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path / "vectors")],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert "locked" in out.stdout, out.stderr
    assert (tmp_path / "vectors" / LOCK_NAME).exists()
    store = _store(tmp_path / "vectors", dim=8)
    start = time.monotonic()
    asyncio.run(store.upsert_vectors(_rows(2, 8)))
    assert time.monotonic() - start < 5
    assert len(asyncio.run(store.list_page_ids())) == 2


def test_a_second_process_waits_for_the_writer_lock(tmp_path):
    script = textwrap.dedent(
        """
        import sys, time
        from pathlib import Path
        from repowise.core.persistence.vector_store import numpy_store

        with numpy_store._writer_lock(Path(sys.argv[1])):
            print("locked", flush=True)
            time.sleep(1.5)
        """
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", script, str(tmp_path / "vectors")],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert holder.stdout.readline().strip() == "locked"
    start = time.monotonic()
    asyncio.run(_store(tmp_path / "vectors", dim=8).upsert_vectors(_rows(1, 8)))
    waited = time.monotonic() - start
    holder.wait(timeout=30)
    assert waited > 0.5


# ---------------------------------------------------------------------------
# A LanceDB store from before 0.63
# ---------------------------------------------------------------------------


def _make_legacy(repowise_dir: Path, dim: int | None = 16) -> Path:
    """A LanceDB table directory as repowise before 0.63 left it (never read)."""
    lance_dir = repowise_dir / "lancedb"
    (lance_dir / "wiki_pages.lance").mkdir(parents=True)
    (lance_dir / "wiki_pages.lance" / "data.lance").write_bytes(b"old rows")
    if dim is not None:
        (lance_dir / "wiki_pages.vector_dim").write_text(str(dim))
    return lance_dir


def _tree(path: Path) -> dict[str, int]:
    return {str(p.relative_to(path)): p.stat().st_size for p in path.rglob("*") if p.is_file()}


@pytest.mark.parametrize("dim", [1536, None])
async def test_a_legacy_store_alone_asks_for_reindex_and_writes_nothing(tmp_path, dim):
    repowise_dir = tmp_path / ".repowise"
    lance_dir = _make_legacy(repowise_dir, dim)
    before = _tree(lance_dir)
    store_dir = repowise_dir / "vectors"
    assert numpy_store.legacy_store_needs_reindex(store_dir)
    assert numpy_store.store_on_disk(store_dir)

    store = _store(store_dir)
    with pytest.raises(VectorStoreUnreadableError, match=r"before 0.63") as caught:
        await store.open()
    assert "reindex" in store_open_fix_hint(caught.value)
    with pytest.raises(VectorStoreUnreadableError, match=r"before 0.63"):
        await store.upsert_vectors(_rows(2, 16))
    assert not (store_dir / MANIFEST_NAME).exists()
    assert _tree(lance_dir) == before


async def test_a_delete_on_a_legacy_store_is_a_no_op(tmp_path):
    """Nothing in the new store to delete, and no store is created for it."""
    repowise_dir = tmp_path / ".repowise"
    _make_legacy(repowise_dir)
    await _store(repowise_dir / "vectors").delete_many(["page0"])
    assert not (repowise_dir / "vectors").exists()


async def test_a_keyless_legacy_store_needs_nothing(tmp_path):
    """Mock-width vectors carried no signal: the index is simply keyless."""
    repowise_dir = tmp_path / ".repowise"
    _make_legacy(repowise_dir, MockEmbedder.dimensions)
    store_dir = repowise_dir / "vectors"
    assert not numpy_store.legacy_store_needs_reindex(store_dir)
    assert not numpy_store.store_on_disk(store_dir)
    store = NumpyVectorStore(store_dir, MockEmbedder())
    assert await store.list_page_ids() == set()
    await store.upsert_vectors(_rows(2, 8))
    assert len(await store.list_page_ids()) == 2


async def test_reindex_builds_a_fresh_store_beside_a_legacy_one(tmp_path):
    repowise_dir = tmp_path / ".repowise"
    _make_legacy(repowise_dir)
    store = NumpyVectorStore(
        repowise_dir / "vectors",
        _VecEmbedder({"q": [1.0] + [0.0] * 15}),
        refuse_legacy=False,
    )
    assert await store.list_page_ids() == set()
    await store.upsert_vectors(_rows(3, 16, prefix="fresh"))
    # Once a store exists, the old one no longer matters to any reader.
    assert not numpy_store.legacy_store_needs_reindex(repowise_dir / "vectors")
    assert await _store(repowise_dir / "vectors").list_page_ids() == {
        "fresh0",
        "fresh1",
        "fresh2",
    }


async def test_reset_replaces_an_unreadable_store(tmp_path):
    store = _store(tmp_path / "vectors", dim=8)
    await store.upsert_vectors(_rows(4, 8))
    (tmp_path / "vectors" / MANIFEST_NAME).write_text("{broken", encoding="utf-8")
    with pytest.raises(VectorStoreUnreadableError):
        await store.upsert_vectors(_rows(1, 8, prefix="x"))
    await store.reset()
    await store.upsert_vectors(_rows(2, 8, prefix="y"))
    assert await store.list_page_ids() == {"y0", "y1"}
    assert len(list((tmp_path / "vectors").glob("seg-*.npy"))) == 1


async def test_a_long_lived_writer_follows_a_rebuilt_directory(tmp_path):
    """Writer metadata is cached per store id, like the reader's."""
    import shutil

    writer = _store(tmp_path / "vectors", dim=8)
    await writer.upsert_vectors(_rows(3, 8, prefix="old"))
    shutil.rmtree(tmp_path / "vectors")
    await _store(tmp_path / "vectors", dim=8).upsert_vectors(_rows(3, 8, prefix="new"))
    await writer.delete_many(["new0"])
    assert await _store(tmp_path / "vectors", dim=8).list_page_ids() == {"new1", "new2"}


async def test_a_search_never_waits_for_a_reload(tmp_path, monkeypatch):
    """The view lock is not held while files are read."""
    store = _store(tmp_path / "vectors", dim=8)
    await store.upsert_vectors(_rows(5, 8))
    await store.open()
    await _store(tmp_path / "vectors", dim=8).upsert_vectors(_rows(5, 8, seed=3, prefix="n"))
    real = numpy_store._read_segment
    entered = threading.Event()
    release = threading.Event()

    def slow(*args, **kwargs):
        entered.set()
        release.wait(5)
        return real(*args, **kwargs)

    monkeypatch.setattr(numpy_store, "_read_segment", slow)
    t = threading.Thread(target=store._refresh)
    t.start()
    assert entered.wait(5)
    start = time.monotonic()
    hits = store._top([1.0] * 8, 3, None)  # the old view, without waiting
    assert time.monotonic() - start < 1 and len(hits) == 3
    release.set()
    t.join()
    assert len(await store.list_page_ids()) == 10


# ---------------------------------------------------------------------------
# A failed commit, and a segment file that went missing
# ---------------------------------------------------------------------------


def _fail_manifest_once(monkeypatch):
    real = NumpyVectorStore._write_manifest
    calls = {"n": 0}

    def boom(self, manifest):
        if calls["n"] == 0:
            calls["n"] += 1
            raise PermissionError("simulated: manifest replace refused")
        return real(self, manifest)

    monkeypatch.setattr(NumpyVectorStore, "_write_manifest", boom)


async def test_a_failed_commit_does_not_drop_a_later_delete(tmp_path, monkeypatch):
    """B's failed commit left metadata for a segment name A then reused."""
    a = _store(tmp_path / "vectors", dim=8)
    b = _store(tmp_path / "vectors", dim=8)
    await a.upsert_vectors(_rows(4, 8))
    _fail_manifest_once(monkeypatch)
    with pytest.raises(PermissionError):
        await b.upsert_vectors(_rows(1, 8, seed=5, prefix="b-only"))
    await a.upsert_vectors(_rows(1, 8, seed=6, prefix="a-new"))
    await b.delete_many(["a-new0"])
    ids = await _store(tmp_path / "vectors", dim=8).list_page_ids()
    assert "a-new0" not in ids and "b-only0" not in ids


async def test_a_failed_commit_never_serves_rows_it_did_not_commit(tmp_path, monkeypatch):
    """After a failed swap, a later merge must not pair stale ids with new vectors."""
    a = _store(tmp_path / "vectors", dim=8)
    b = _store(tmp_path / "vectors", dim=8)
    await a.upsert_vectors(_rows(40, 8))
    _fail_manifest_once(monkeypatch)
    with pytest.raises(PermissionError):
        await b.upsert_vectors(_rows(1, 8, seed=5, prefix="b-only"))
    a_new = _rows(1, 8, seed=6, prefix="a-new")
    await a.upsert_vectors(a_new)
    for i in range(numpy_store._MAX_SEGMENTS + 1):  # through a tail merge
        await b.upsert_vectors(_rows(1, 8, seed=100 + i, prefix=f"b{i}-"))
    fresh = _store(tmp_path / "vectors", dim=8)
    ids = await fresh.list_page_ids()
    assert "a-new0" in ids and "b-only0" not in ids
    hit = (await fresh.search_by_vector(a_new[0][1], limit=1))[0]
    assert hit.page_id == "a-new0" and hit.score == pytest.approx(1.0, abs=1e-5)


async def test_a_missing_segment_file_asks_for_reindex(tmp_path):
    store = _store(tmp_path / "vectors", dim=8)
    await store.upsert_vectors(_rows(3, 8))
    next((tmp_path / "vectors").glob("seg-*.snip")).unlink()
    with pytest.raises(VectorStoreUnreadableError, match="repowise reindex") as caught:
        await _store(tmp_path / "vectors", dim=8).open()
    assert "reindex" in store_open_fix_hint(caught.value)
    # reindex's recovery: reset, then write.
    fresh = _store(tmp_path / "vectors", dim=8)
    await fresh.reset()
    await fresh.upsert_vectors(_rows(2, 8, prefix="r"))
    assert await fresh.list_page_ids() == {"r0", "r1"}


async def test_ties_across_segments_go_to_the_earliest_row(tmp_path):
    """Every row tied at a segment's cut-off reaches the global position sort."""
    store = _store(tmp_path / "vectors", dim=4)
    e = [1.0, 0.0, 0.0, 0.0]
    await store.upsert_vectors([("first", [0.0, 1.0, 0.0, 0.0], {})])
    await store.upsert_vectors(
        [("a", [0.0, 0.0, 1.0, 0.0], {}), ("b", [0.0, 0.0, 0.0, 1.0], {}), ("c", e, {}), ("d", e, {})]
    )
    hits = await store.search_by_vector(e, limit=1)
    assert [h.page_id for h in hits] == ["c"]


async def test_a_path_summary_follows_the_page_first_written_there(tmp_path):
    store = _store(tmp_path / "vectors", dim=4)
    await store.upsert_vectors(
        [
            ("A", [1.0, 0, 0, 0], {"target_path": "x.py", "content": "from A"}),
            ("B", [0, 1.0, 0, 0], {"target_path": "x.py", "content": "from B"}),
        ]
    )
    await store.upsert_vectors([("A", [1.0, 0, 0, 0], {"target_path": "x.py", "content": "A again"})])
    assert (await store.get_page_summary_by_path("x.py"))["summary"] == "A again"


async def test_a_width_change_rebuilds_without_reading_the_old_segments(tmp_path):
    store = _store(tmp_path / "vectors", dim=8)
    await store.upsert_vectors(_rows(3, 8))
    for meta in (tmp_path / "vectors").glob("seg-*.json"):
        meta.unlink()
    wide = _store(tmp_path / "vectors", dim=16)
    await wide.upsert_vectors(_rows(2, 16, prefix="w"))
    assert await _store(tmp_path / "vectors", dim=16).list_page_ids() == {"w0", "w1"}


async def test_a_merge_keeps_the_path_summary_and_tie_order(tmp_path):
    store = _store(tmp_path / "vectors", dim=4)
    await store.upsert_vectors(
        [
            ("A", [1.0, 0, 0, 0], {"target_path": "x.py", "content": "from A"}),
            ("B", [1.0, 0, 0, 0], {"target_path": "x.py", "content": "from B"}),
        ]
    )
    await store.upsert_vectors([("A", [1.0, 0, 0, 0], {"target_path": "x.py", "content": "A again"})])
    for i in range(numpy_store._MAX_SEGMENTS + 2):  # through merges
        await store.upsert_vectors([(f"n{i}", [0, 0, 1.0, 0], {})])
    assert (await store.get_page_summary_by_path("x.py"))["summary"] == "A again"
    assert (await store.search_by_vector([1.0, 0, 0, 0], limit=1))[0].page_id == "A"


async def test_a_non_finite_vector_does_not_hide_other_hits(tmp_path):
    store = _store(tmp_path / "vectors", dim=4)
    nan = float("nan")
    await store.upsert_vectors(
        [
            ("ok1", [1.0, 0, 0, 0], {}),
            ("ok2", [0.5, 0.5, 0, 0], {}),
            ("bad1", [nan, 0, 0, 0], {}),
            ("bad2", [nan, nan, 0, 0], {}),
        ]
    )
    hits = await store.search_by_vector([1.0, 0, 0, 0], limit=3)
    assert [h.page_id for h in hits][:2] == ["ok1", "ok2"]


async def test_ties_break_the_same_way_before_and_after_a_merge(tmp_path):
    store = _store(tmp_path / "vectors", dim=4)
    e = [1.0, 0, 0, 0]
    await store.upsert_vectors([("A", e, {}), ("B", e, {})])
    await store.upsert_vectors([("A", e, {})])
    before = (await store.search_by_vector(e, limit=1))[0].page_id
    for i in range(numpy_store._MAX_SEGMENTS + 2):
        await store.upsert_vectors([(f"n{i}", [0, 0, 1.0, 0], {})])
    after = (await store.search_by_vector(e, limit=1))[0].page_id
    assert before == after == "A"


async def test_identical_vectors_tie_the_same_way_in_any_segment_layout(tmp_path):
    """A matrix product rounds by segment shape; the tie-break must not see it."""
    for seed in range(8):
        rng = np.random.default_rng(seed)
        v = rng.normal(size=384).astype(np.float32).tolist()
        q = rng.normal(size=384).astype(np.float32).tolist()
        store = NumpyVectorStore(tmp_path / f"v{seed}", _VecEmbedder({"q": q}))
        await store.upsert_vectors([("first", v, {})])
        await store.upsert_vectors([(f"p{i}", v, {}) for i in range(9)])
        before = [h.page_id for h in await store.search_by_vector(q, limit=2)]
        for i in range(numpy_store._MAX_SEGMENTS + 2):  # through a merge
            await store.upsert_vectors([(f"n{i}", [-x for x in q], {})])
        after = [h.page_id for h in await store.search_by_vector(q, limit=2)]
        assert before == after == ["first", "p0"], seed


async def test_a_failed_publication_leaves_no_segment_behind(tmp_path, monkeypatch):
    store_dir = tmp_path / "vectors"
    store = _store(store_dir, dim=8)
    await store.upsert_vectors(_rows(4, 8))
    # A killed writer's segment: reclaimed before the next write needs the space.
    for path in list(store_dir.glob("seg-*")):
        stem, ext = path.name.split(".", 1)
        (store_dir / f"seg-00000099-{stem[13:21]}-dead00.{ext}").write_bytes(path.read_bytes())
    published = {p.name for p in store_dir.glob("seg-*") if "dead00" not in p.name}

    def refused(self, manifest):
        raise PermissionError("simulated: manifest replace refused")

    monkeypatch.setattr(NumpyVectorStore, "_write_manifest", refused)
    for i in range(3):
        with pytest.raises(PermissionError):
            await store.upsert_vectors(_rows(1, 8, seed=10 + i, prefix=f"r{i}-"))
    assert {p.name for p in store_dir.glob("seg-*")} == published
    monkeypatch.undo()
    assert len(await _store(store_dir, dim=8).list_page_ids()) == 4


async def test_huge_identical_vectors_still_tie_by_first_write(tmp_path):
    """A float32 sum of squares overflows on a huge component; the norm must not."""
    store = _store(tmp_path / "vectors", dim=2)
    await store.upsert_vectors([("first", [1e20, 0.0], {}), ("decoy", [1.0, 1.0], {})])
    await store.upsert_vectors([("second", [1e20, 0.0], {})])
    hits = await store.search_by_vector([1.0, 0.0], limit=1)
    assert hits[0].page_id == "first" and hits[0].score == pytest.approx(1.0)


async def test_a_query_with_no_direction_returns_nothing(tmp_path):
    store = _store(tmp_path / "vectors", dim=4)
    await store.upsert_vectors(_rows(5, 4))
    assert await store.search_by_vector([0.0] * 4, limit=3) == []
    assert await store.search_by_vector([float("nan")] * 4, limit=3) == []
