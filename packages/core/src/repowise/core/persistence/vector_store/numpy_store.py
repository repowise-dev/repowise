"""Local vector store: float32 numpy matrices on disk, exact cosine search.

Layout of ``.repowise/vectors/`` (see :data:`VECTORS_DIRNAME`):

``manifest.json``
    The one file that says what the store holds: format version, width,
    dtype, the embedder that wrote it, the live row count, a generation
    number and the ordered list of segments. It is replaced atomically, and a
    segment exists for readers only once the manifest names it, so ids and
    vectors commit together and a crash mid-write leaves the previous store.
``seg-<generation>-<store id>.npy`` / ``.json`` / ``.snip``
    One immutable segment per write: the vectors, the row metadata (page id,
    title, page type, target path, snippet offsets, and the ids this write
    deleted from earlier segments), and the snippets as one UTF-8 blob.
``.write.lock``
    Writer lock: an operating-system lock on this file, dropped by the kernel
    when its owner exits. Readers never take it.

Why this shape:

- **Exact search.** Repowise never built a LanceDB index, so LanceDB was
  already a flat scan; ``matrix @ query`` returns the same top-10 (measured
  500/500 stored-vector and 50/50 real queries) in under a millisecond at
  7.6k rows and about 30 ms at 200k. No ANN backend: a query reads every
  vector, so past about a million 1,536-wide rows (6 GB) a query is bound by
  memory bandwidth, which is the ceiling and the point to revisit.
- **float32 on disk, memory-mapped.** float16 halves the disk but changes
  near-tied ranks (459/500 identical orders), and the stored order is what
  callers see. Readers map segments read-only, so every process searching
  the store (each MCP server, ``serve``, the CLI) shares one copy in the
  operating system's page cache, and a reload after a write maps only the
  new segment. A segment a reader still maps cannot be deleted on Windows;
  the sweep leaves it and a later write removes it once readers moved on.
- **Metadata in the store, not ``wiki.db``.** Decision rows have no
  ``wiki_pages`` row, and a snippet read from SQL would describe the page as
  it is now rather than the text the vector was built from. Snippets sit in
  one mapped UTF-8 blob per segment, and a hit's snippet is a slice of it.
- **Segments + tombstones.** An upsert or delete writes a segment the size of
  the change, never the whole store (rows stream to disk, so memory stays
  flat); segments merge once there are more than
  :data:`_MAX_SEGMENTS` or a quarter of the stored rows are dead, so the cost
  of rewriting is amortised over the writes that caused it.
- **Readers follow the writer.** Every read stats the manifest and reloads
  when it changed, so a long-lived MCP or ``serve`` process sees an
  ``update``'s vectors on its next search.

A store written by LanceDB (``.repowise/lancedb``, repowise before 0.63) is
not read: 0.63 converted it into this store, and lancedb is no longer installed. An
index that still has only that store opens as unreadable with
:data:`LEGACY_STORE_MESSAGE`, whose fix is ``repowise reindex`` (embedding calls
only). A store the 0.63 converter wrote says so in its manifest's
``converted_from`` field, and ``doctor --repair`` removes the old directory.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any

from repowise.core.procutils import try_lock_file as _try_lock_file
from repowise.core.procutils import unlock_file as _unlock_file
from repowise.core.providers.embedding.base import Embedder, MockEmbedder

from ..search import _SNIPPET_LEN, SearchResult, snippet_around
from ._base import (
    STORED_SNIPPET_CHARS,
    BatchChunkFailure,
    BatchEmbeddingError,
    VectorStore,
    cap_embed_text,
    iter_embed_chunks,
)

if TYPE_CHECKING:
    import numpy as np

__all__ = [
    "KEYLESS_MARKER",
    "LEGACY_LANCEDB_DIRNAME",
    "LEGACY_STORE_MESSAGE",
    "VECTORS_DIRNAME",
    "MockWouldReplaceStoreError",
    "NumpyVectorStore",
    "VectorStoreUnreadableError",
    "clear_keyless_store_mark",
    "embedder_identity",
    "has_pending_decision_rekey",
    "keyless_store_marked",
    "legacy_recorded_dim",
    "legacy_store_needs_reindex",
    "legacy_store_present",
    "mark_keyless_store",
    "read_recorded_vector_dim",
    "read_vector_manifest",
    "store_on_disk",
    "store_open_fix_hint",
    "vectors_dir",
]

logger = logging.getLogger(__name__)

#: The store's directory under ``.repowise``. Deliberately not ``lancedb``:
#: an older repowise opening this one sees no LanceDB table and builds its own
#: beside it, rather than misreading converted state.
VECTORS_DIRNAME = "vectors"

#: Where LanceDB stores lived before 0.63. Never read, only detected.
LEGACY_LANCEDB_DIRNAME = "lancedb"
LEGACY_TABLE_NAME = "wiki_pages"

#: Why an index whose only store is a LanceDB one has no semantic search.
LEGACY_STORE_MESSAGE = (
    "the vector store in .repowise/lancedb is from a repowise version before 0.63, "
    "which this version no longer reads"
)

FORMAT_VERSION = 1
MANIFEST_NAME = "manifest.json"
LOCK_NAME = ".write.lock"
_DTYPE = "float32"

#: The manifest's embedder once rows from two models of one width share the
#: store. No model is current for it; ``reindex`` replaces it.
MIXED_EMBEDDERS = "mixed"

#: Segments past this count are merged on the next write.
_MAX_SEGMENTS = 8
#: Share of stored rows that may be superseded or deleted before a full merge.
_DEAD_FRACTION = 0.25

#: How long a writer waits for another writer before giving up. Writers hold
#: the lock for one commit (a segment and a manifest), not for a whole run.
_LOCK_WAIT_SECONDS = 120.0
_LOCK_POLL_SECONDS = 0.05

#: Windows refuses to replace a file another process has open. Readers open
#: the manifest only to read it, so a short retry always gets through.
_REPLACE_RETRY_SECONDS = 5.0

#: Beside the store directory: this repo's pages were embedded keyless, so no
#: store was written. Keyless runs skip the vector store (8-wide hash vectors
#: carry no signal and nothing searches them), and this file keeps the one fact
#: a mock-filled store told later runs: once a real embedder is pinned, every
#: page needs embedding, not only the changed ones. The name predates this
#: store and is kept so a marker written by an earlier version still counts.
KEYLESS_MARKER = "lancedb.keyless"


class VectorStoreUnreadableError(RuntimeError):
    """The store on disk exists but cannot be read; ``repowise reindex`` rebuilds it."""


class MockWouldReplaceStoreError(RuntimeError):
    """A mock-width write was refused over a store a real embedder filled."""


def vectors_dir(repo_path: str | Path) -> Path:
    """``<repo>/.repowise/vectors``."""
    return Path(repo_path) / ".repowise" / VECTORS_DIRNAME


def _legacy_dir(store_dir: str | Path) -> Path:
    return Path(store_dir).parent / LEGACY_LANCEDB_DIRNAME


def legacy_store_present(store_dir: str | Path) -> bool:
    """Whether a LanceDB table sits beside *store_dir* (converted or not)."""
    return (_legacy_dir(store_dir) / f"{LEGACY_TABLE_NAME}.lance").is_dir()


def legacy_recorded_dim(store_dir: str | Path) -> int | None:
    """The width the LanceDB store beside *store_dir* recorded, or ``None``.

    Read from the plain-text record LanceDB-era versions wrote beside the
    table. A store written before that record existed answers ``None``.
    """
    if not legacy_store_present(store_dir):
        return None
    record = _legacy_dir(store_dir) / f"{LEGACY_TABLE_NAME}.vector_dim"
    try:
        dim = int(record.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None
    return dim if dim > 0 else None


def legacy_store_needs_reindex(store_dir: str | Path) -> bool:
    """Whether *store_dir* has no store of its own, only a LanceDB one to rebuild.

    A LanceDB store of keyless (mock-width) vectors carried no signal, so it
    needs nothing: the index is simply keyless.
    """
    if (Path(store_dir) / MANIFEST_NAME).is_file() or not legacy_store_present(store_dir):
        return False
    return legacy_recorded_dim(store_dir) != MockEmbedder.dimensions


def store_on_disk(store_dir: str | Path) -> bool:
    """Whether *store_dir* has a store, or a LanceDB one that needs a reindex."""
    return (Path(store_dir) / MANIFEST_NAME).is_file() or legacy_store_needs_reindex(store_dir)


def store_open_fix_hint(exc: BaseException) -> str:
    """What to do about a store that would not open, by what actually failed."""
    if isinstance(exc, (VectorStoreUnreadableError, ImportError)):
        return "run repowise reindex (embedding calls only, no LLM)"
    return "retry; if it persists, run repowise doctor"


def read_vector_manifest(store_dir: str | Path) -> dict[str, Any] | None:
    """The store's manifest, or ``None`` when there is none or it cannot be read.

    Plain JSON, so status, upgrade checks and doctor can read the width and
    row count without importing numpy.
    """
    try:
        data = json.loads((Path(store_dir) / MANIFEST_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def holds_real_vectors(store_dir: str | Path) -> bool:
    """Whether the store holds a real embedder's vectors, which a keyless run must not replace."""
    from repowise.core.providers.embedding.base import MockEmbedder

    manifest = read_vector_manifest(store_dir) or {}
    return bool(manifest.get("segments")) and manifest.get("dim") not in (
        None,
        MockEmbedder.dimensions,
    )


def read_recorded_vector_dim(store_dir: str | Path) -> int | None:
    """The width the store's vectors have, or ``None`` when it holds none."""
    manifest = read_vector_manifest(store_dir)
    if not manifest or not manifest.get("segments"):
        return None
    dim = manifest.get("dim")
    return dim if isinstance(dim, int) and dim > 0 else None


def mark_keyless_store(store_dir: str | Path) -> None:
    """Record that *store_dir*'s pages were embedded keyless. Best-effort.

    Read only while the store holds no vectors: the first real-embedder write
    fills it, and from then on the store's own width is the answer.
    """
    with contextlib.suppress(OSError):
        (Path(store_dir).parent / KEYLESS_MARKER).touch()


def clear_keyless_store_mark(store_dir: str | Path) -> None:
    """Forget the marker once a real embedder has re-embedded the wiki. Best-effort."""
    with contextlib.suppress(OSError):
        (Path(store_dir).parent / KEYLESS_MARKER).unlink(missing_ok=True)


def keyless_store_marked(store_dir: str | Path) -> bool:
    """Whether a keyless run stood in for a store at *store_dir* it never wrote."""
    return (Path(store_dir).parent / KEYLESS_MARKER).is_file()


#: Undo journals of an interrupted decision-vector rekey, one per repository
#: (see :mod:`repowise.core.persistence.decision_id_migration`). They sit in
#: the store directory, which the sweep leaves alone apart from ``seg-`` files.
DECISION_REKEY_JOURNAL_GLOB = "decision-vectors-*.undo"


def has_pending_decision_rekey(store_dir: str | Path) -> bool:
    """Whether an interrupted decision-vector rekey left an undo journal here."""
    return any(Path(store_dir).glob(DECISION_REKEY_JOURNAL_GLOB))


def embedder_identity(embedder: object) -> str | None:
    """``"<EmbedderClass>:<model>"`` for a real embedder, else ``None``.

    Recorded in the manifest so two models of the same width are told apart;
    the width alone cannot do that. ``None`` (a mock, or an embedder that
    names no model) never counts as a mismatch.
    """
    inner = embedder
    for _ in range(4):  # unwrap CachingEmbedder and the like
        nested = getattr(inner, "_inner", None)
        if nested is None:
            break
        inner = nested
    if inner is None or isinstance(inner, MockEmbedder):
        return None
    model = getattr(inner, "_model_name", None) or getattr(inner, "_model", None)
    if not isinstance(model, str) or not model:
        return None
    return f"{type(inner).__name__}:{model}"


def _evidence(stored: str, query: str | None) -> str:
    """The served snippet, cut from the wider text a row keeps.

    With a query, a window centred on what it matched. Without one (the raw
    vector path, which carries no question) the opener, at the width a
    snippet always had: returning the stored text whole would push ten times
    the text into a prompt.
    """
    if not stored:
        return ""
    if query:
        return snippet_around(stored, query)
    return stored[:_SNIPPET_LEN].rstrip()


# ---------------------------------------------------------------------------
# Segments
# ---------------------------------------------------------------------------

#: Rows per chunk when a segment's norms are computed or its rows are copied,
#: so neither ever holds a second copy of a whole segment in memory.
_CHUNK_ROWS = 32_768


@dataclass
class _SegmentMeta:
    """A segment's rows without its vectors: what a writer needs to plan."""

    name: str
    page_ids: list[str]
    titles: list[str]
    page_types: list[str]
    target_paths: list[str]
    snippet_offsets: list[int]
    deleted: list[str]


@dataclass
class _Segment:
    """A loaded segment. Vectors and snippets are read-only memory maps.

    Mapped, not read: every process searching the store shares the operating
    system's page cache instead of holding its own copy, and a reload after a
    write maps only the new segment.
    """

    meta: _SegmentMeta
    vectors: np.ndarray  # float32 (rows, dim), memory-mapped
    inv_norms: np.ndarray  # float32 (rows,), 1/|v| or 0
    snippets: Any  # uint8 memory map, or b"" for an empty segment

    def snippet(self, row: int) -> str:
        offsets = self.meta.snippet_offsets
        return bytes(self.snippets[offsets[row] : offsets[row + 1]]).decode("utf-8", "replace")


@dataclass
class _Row:
    page_id: str
    vector: Any  # 1-D float32 array or list of floats
    title: str
    page_type: str
    target_path: str
    snippet: str


def _segment_paths(store_dir: Path, name: str) -> tuple[Path, Path, Path]:
    return store_dir / f"{name}.npy", store_dir / f"{name}.json", store_dir / f"{name}.snip"


def _tmp_path(path: Path) -> Path:
    return path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")


def _write_file_atomic(path: Path, writer) -> None:
    """Write *path* through a temp file, fsynced, then move it into place."""
    tmp = _tmp_path(path)
    try:
        with open(tmp, "wb") as fh:
            writer(fh)
            fh.flush()
            os.fsync(fh.fileno())
        _replace_with_retry(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def _fsync_dir(path: Path) -> None:
    """Make renames inside *path* durable. Best-effort; a no-op on Windows.

    NTFS journals a rename with the file system's metadata, and Windows cannot
    open a directory for fsync; POSIX file systems need it so that a power cut
    cannot keep a new manifest while losing the segment rename it names.
    """
    if os.name == "nt":
        return
    with contextlib.suppress(OSError):
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _replace_with_retry(src: Path, dst: Path) -> None:
    deadline = time.monotonic() + _REPLACE_RETRY_SECONDS
    while True:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            # Windows: a reader has *dst* open for the moment it takes to read.
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.01)


def _fsync_file(path: Path) -> None:
    with open(path, "rb+") as fh:
        os.fsync(fh.fileno())


class _SegmentWriter:
    """Writes one segment row by row, never holding its vectors in memory.

    The vectors go straight into a memory-mapped ``.npy`` temp file and the
    snippets into a temp blob; :meth:`finish` fsyncs both, moves them into
    place and writes the metadata last.
    """

    def __init__(self, store_dir: Path, name: str, rows: int, dim: int) -> None:
        import numpy as np

        self.store_dir, self.name, self.rows, self.dim = store_dir, name, rows, dim
        npy, _meta, snip = _segment_paths(store_dir, name)
        self._npy_tmp, self._snip_tmp = _tmp_path(npy), _tmp_path(snip)
        self._vectors = (
            np.lib.format.open_memmap(self._npy_tmp, mode="w+", dtype=np.float32, shape=(rows, dim))
            if rows
            else None
        )
        self._snip = open(self._snip_tmp, "wb")  # noqa: SIM115 - closed in finish/abort
        self._count = 0
        self.meta = _SegmentMeta(name, [], [], [], [], [0], [])

    def add(self, page_id: str, vector: Any, title: str, page_type: str, path: str, snippet: bytes) -> None:
        self._vectors[self._count] = vector
        self._count += 1
        self._snip.write(snippet)
        m = self.meta
        m.page_ids.append(page_id)
        m.titles.append(title)
        m.page_types.append(page_type)
        m.target_paths.append(path)
        m.snippet_offsets.append(m.snippet_offsets[-1] + len(snippet))

    def add_block(self, vectors: Any, page_ids, titles, page_types, paths, snippets) -> None:
        """Many rows at once; *vectors* is a (n, dim) array."""
        n = len(page_ids)
        self._vectors[self._count : self._count + n] = vectors
        self._count += n
        m = self.meta
        for page_id, title, page_type, path, snippet in zip(
            page_ids, titles, page_types, paths, snippets, strict=True
        ):
            self._snip.write(snippet)
            m.page_ids.append(page_id)
            m.titles.append(title)
            m.page_types.append(page_type)
            m.target_paths.append(path)
            m.snippet_offsets.append(m.snippet_offsets[-1] + len(snippet))

    def finish(self, deleted: list[str]) -> _SegmentMeta:
        import numpy as np

        if self._count != self.rows:
            raise ValueError(f"segment {self.name}: wrote {self._count} of {self.rows} rows")
        npy, meta_path, snip = _segment_paths(self.store_dir, self.name)
        self._snip.flush()
        os.fsync(self._snip.fileno())
        self._snip.close()
        if self._vectors is not None:
            self._vectors.flush()
            self._vectors = None  # unmapped, so Windows lets it be renamed
            _fsync_file(self._npy_tmp)
        else:
            with open(self._npy_tmp, "wb") as fh:
                np.save(fh, np.empty((0, self.dim), dtype=np.float32), allow_pickle=False)
                fh.flush()
                os.fsync(fh.fileno())
        _replace_with_retry(self._npy_tmp, npy)
        _replace_with_retry(self._snip_tmp, snip)
        self.meta.deleted = list(deleted)
        m = self.meta
        payload = {
            "rows": self.rows,
            "dim": self.dim,
            "page_ids": m.page_ids,
            "titles": m.titles,
            "page_types": m.page_types,
            "target_paths": m.target_paths,
            "snippet_offsets": m.snippet_offsets,
            "deleted": m.deleted,
        }
        _write_file_atomic(meta_path, lambda fh: fh.write(json.dumps(payload).encode("utf-8")))
        return m

    def abort(self) -> None:
        self._vectors = None
        with contextlib.suppress(OSError):
            self._snip.close()
        for tmp in (self._npy_tmp, self._snip_tmp):
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)


def _write_segment(
    store_dir: Path, name: str, rows: list[_Row], deleted: list[str], dim: int
) -> _SegmentMeta:
    import numpy as np

    writer = _SegmentWriter(store_dir, name, len(rows), dim)
    try:
        for row in rows:
            writer.add(
                row.page_id,
                np.asarray(row.vector, dtype=np.float32),
                row.title,
                row.page_type,
                row.target_path,
                row.snippet.encode("utf-8"),
            )
        return writer.finish(deleted)
    except BaseException:
        writer.abort()
        raise


def _read_segment_meta(store_dir: Path, name: str) -> _SegmentMeta:
    _npy, meta_path, _snip = _segment_paths(store_dir, name)
    data = json.loads(meta_path.read_text(encoding="utf-8"))
    meta = _SegmentMeta(
        name=name,
        page_ids=list(data["page_ids"]),
        titles=list(data["titles"]),
        page_types=list(data["page_types"]),
        target_paths=list(data["target_paths"]),
        snippet_offsets=list(data["snippet_offsets"]),
        deleted=list(data.get("deleted") or []),
    )
    rows = len(meta.page_ids)
    if not (len(meta.titles) == len(meta.page_types) == len(meta.target_paths) == rows) or (
        len(meta.snippet_offsets) != rows + 1
    ):
        raise VectorStoreUnreadableError(f"segment {name} in {store_dir} has mismatched columns")
    return meta


def _map_vectors(store_dir: Path, meta: _SegmentMeta, dim: int) -> np.ndarray:
    """The segment's vectors as a read-only memory map (an empty array for none)."""
    import numpy as np

    npy, _meta_path, _snip = _segment_paths(store_dir, meta.name)
    if not npy.is_file():
        raise FileNotFoundError(npy)
    if not meta.page_ids:
        return np.empty((0, dim), dtype=np.float32)
    vectors = np.load(npy, mmap_mode="r", allow_pickle=False)
    if vectors.dtype != np.float32 or vectors.ndim != 2:
        raise VectorStoreUnreadableError(
            f"segment {meta.name} in {store_dir} is not a float32 matrix"
        )
    if vectors.shape != (len(meta.page_ids), dim):
        raise VectorStoreUnreadableError(
            f"segment {meta.name} in {store_dir} holds {vectors.shape}, expected "
            f"({len(meta.page_ids)}, {dim})"
        )
    return vectors


def _inverse_norms(vectors: np.ndarray) -> np.ndarray:
    """1/|row| per row (0 for a zero row), computed a chunk at a time."""
    import numpy as np

    out = np.zeros(vectors.shape[0], dtype=np.float32)
    for start in range(0, vectors.shape[0], _CHUNK_ROWS):
        chunk = np.asarray(vectors[start : start + _CHUNK_ROWS])
        # float64: a large component would overflow a float32 sum of squares.
        norms = np.sqrt(np.einsum("ij,ij->i", chunk, chunk, dtype=np.float64))
        nonzero = norms > 0
        out[start : start + len(norms)][nonzero] = 1.0 / norms[nonzero]
    return out


def _read_segment(store_dir: Path, meta: _SegmentMeta, dim: int, *, norms: bool = True) -> _Segment:
    """Map a segment. *norms* False skips the pass over its vectors (a merge)."""
    import numpy as np

    _npy, _meta_path, snip = _segment_paths(store_dir, meta.name)
    vectors = _map_vectors(store_dir, meta, dim)
    size = snip.stat().st_size  # FileNotFoundError when it is gone
    if size != meta.snippet_offsets[-1]:
        raise VectorStoreUnreadableError(
            f"segment {meta.name} in {store_dir} has a short snippet file"
        )
    snippets: Any = np.memmap(snip, dtype=np.uint8, mode="r") if size else b""
    inv = _inverse_norms(vectors) if norms else np.empty(0, dtype=np.float32)
    return _Segment(meta, vectors, inv, snippets)


def _manifest_for(
    names: list[str], metas: list[_SegmentMeta], *, dim: int | None, generation: int
) -> dict[str, Any]:
    """The manifest fields that describe *names* (store id and embedder aside)."""
    return {
        "format": FORMAT_VERSION,
        "dim": dim,
        "dtype": _DTYPE,
        "generation": generation,
        "rows": len(_live_rows(metas)),
        "segments": [
            {"name": n, "rows": len(m.page_ids)} for n, m in zip(names, metas, strict=True)
        ],
    }


def _empty_manifest(*, generation: int) -> dict[str, Any]:
    """A manifest for a new, empty store with its own store id."""
    return {
        "format": FORMAT_VERSION,
        "store_id": uuid.uuid4().hex,
        "dim": None,
        "dtype": _DTYPE,
        "embedder": None,
        "generation": generation,
        "rows": 0,
        "segments": [],
    }


def _segment_name(store_id: str, generation: int, suffix: str = "") -> str:
    """``seg-<generation>-<store id>-<random>``: never the name of an earlier file.

    A process may still map a segment of a store that was since replaced, or
    one a failed commit wrote and a retry of the same generation would name
    again, and Windows will not overwrite a mapped file.
    """
    return f"seg-{generation:08d}-{store_id[:8]}-{uuid.uuid4().hex[:6]}{suffix}"


def _version(manifest: dict[str, Any]) -> tuple[str, int]:
    """What a reader compares to know whether its loaded view is current."""
    return (str(manifest.get("store_id") or ""), int(manifest.get("generation") or 0))


def _live_rows(metas: list[_SegmentMeta]) -> dict[str, tuple[int, int]]:
    """``page_id -> (segment index, row)`` for every live row.

    A segment first removes the ids it deleted from what came before it, then
    its own rows replace any earlier row for the same id.
    """
    live: dict[str, tuple[int, int]] = {}
    for si, meta in enumerate(metas):
        for page_id in meta.deleted:
            live.pop(page_id, None)
        for row, page_id in enumerate(meta.page_ids):
            live[page_id] = (si, row)
    return live


@dataclass
class _Part:
    """The live rows of one segment, in a reader's view."""

    seg: _Segment
    rows: np.ndarray | None  # live row numbers, or None when every row is live
    inv: np.ndarray  # inverse norms of the live rows
    # Each live row's place in the order pages were first written, which
    # breaks ties the same way before and after a merge.
    order: np.ndarray

    def __len__(self) -> int:
        return len(self.inv)

    def row(self, local: int) -> int:
        return local if self.rows is None else int(self.rows[local])


def _build_parts(ordered: list[_Segment], live: dict[str, tuple[int, int]]) -> list[_Part]:
    import numpy as np

    by_segment: list[list[tuple[int, int]]] = [[] for _ in ordered]
    for position, (si, row) in enumerate(live.values()):
        by_segment[si].append((row, position))
    parts: list[_Part] = []
    for seg, entries in zip(ordered, by_segment, strict=True):
        if not entries:
            continue
        entries.sort()
        order = np.asarray([p for _, p in entries], dtype=np.int64)
        if len(entries) == len(seg.meta.page_ids):
            parts.append(_Part(seg, None, seg.inv_norms, order))
        else:
            idx = np.asarray([r for r, _ in entries], dtype=np.int64)
            parts.append(_Part(seg, idx, seg.inv_norms[idx], order))
    return parts


# ---------------------------------------------------------------------------
# Writer lock
# ---------------------------------------------------------------------------

_PROCESS_LOCKS: dict[str, threading.Lock] = {}
_PROCESS_LOCKS_GUARD = threading.Lock()


def _process_lock(store_dir: Path) -> threading.Lock:
    key = os.path.normcase(str(store_dir.resolve()))
    with _PROCESS_LOCKS_GUARD:
        return _PROCESS_LOCKS.setdefault(key, threading.Lock())


@contextlib.contextmanager
def _writer_lock(store_dir: Path) -> Iterator[None]:
    """One writer per store across threads and processes; readers never wait.

    The in-process lock serialises writers inside one process (two store
    instances on one directory, or worker threads). Across processes the lock
    is the operating system's lock on ``.write.lock`` (``msvcrt.locking`` /
    ``flock``), which the kernel drops when its owner exits, so a crashed
    writer never leaves a lock behind and there is no staleness to judge. The
    file itself stays; only the lock on it matters.
    """
    plock = _process_lock(store_dir)
    if not plock.acquire(timeout=_LOCK_WAIT_SECONDS):
        raise TimeoutError(f"another writer in this process holds {store_dir}")
    try:
        store_dir.mkdir(parents=True, exist_ok=True)
        with open(store_dir / LOCK_NAME, "a+b") as fh:
            deadline = time.monotonic() + _LOCK_WAIT_SECONDS
            while not _try_lock_file(fh):
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"another process is writing the vector store at {store_dir}"
                    )
                time.sleep(_LOCK_POLL_SECONDS)
            try:
                yield
            finally:
                _unlock_file(fh)
    finally:
        plock.release()


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


class NumpyVectorStore(VectorStore):
    """Vector store kept in ``.repowise/vectors`` (see the module docstring).

    Nothing is created on disk until the first write. Reads of a store that
    does not exist yet return nothing.
    """

    persists_across_runs = True

    def __init__(
        self,
        db_path: str | Path,
        embedder: Embedder,
        *,
        refuse_legacy: bool = True,
    ) -> None:
        self._dir = Path(db_path)
        self._embedder = embedder
        # With only a LanceDB store beside it, opening or writing raises
        # VectorStoreUnreadableError rather than starting a store that would
        # hide the old one's vectors. ``reindex`` rebuilds every row, so it
        # passes False: it is the fix.
        self._refuse_legacy = refuse_legacy
        self._replace_other_model = False
        # ``_state_lock`` guards the loaded view and is held only to search it
        # or swap in a new one, never while reading files, so a search on the
        # event loop never waits behind a reload. ``_refresh_lock`` keeps one
        # reload at a time.
        self._state_lock = threading.Lock()
        self._refresh_lock = threading.Lock()
        self._manifest_key: tuple[int, int, int] | None = None
        self._generation: tuple[str, int] | None = None
        self._segments: dict[str, _Segment] = {}
        self._metas: dict[str, _SegmentMeta] = {}
        self._metas_store_id: str | None = None
        self._clear_view()

    # -- reader state -------------------------------------------------------

    def _clear_view(self) -> None:
        self._dim: int | None = None
        self._parts: list[_Part] = []
        self._count = 0
        self._ids: list[str] | None = None
        self._ordered: list[_Segment] = []
        self._by_path: dict[str, tuple[_Segment, int]] | None = None

    @property
    def path(self) -> Path:
        return self._dir

    def _manifest_stat(self) -> tuple[int, int, int] | None:
        try:
            st = os.stat(self._dir / MANIFEST_NAME)
        except FileNotFoundError:
            return None
        return (st.st_ino, st.st_mtime_ns, st.st_size)

    def _read_manifest_strict(self) -> dict[str, Any] | None:
        path = self._dir / MANIFEST_NAME
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise VectorStoreUnreadableError(f"{path} is not valid JSON: {exc}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("segments"), list):
            raise VectorStoreUnreadableError(f"{path} is not a vector store manifest")
        version = data.get("format")
        if not isinstance(version, int) or version > FORMAT_VERSION:
            raise VectorStoreUnreadableError(
                f"{path} has format {version!r}; this repowise reads up to {FORMAT_VERSION}. "
                "Upgrade repowise, or run repowise reindex to rebuild it."
            )
        return data

    def _forget_view(self) -> None:
        self._manifest_key = None
        self._generation = None
        self._segments = {}
        with self._state_lock:
            self._clear_view()

    def _refresh(self) -> None:
        """Bring the in-memory view up to the manifest on disk (sync)."""
        with self._refresh_lock:
            key = self._manifest_stat()
            if key is None:
                self._check_legacy()
                self._forget_view()
                return
            if key == self._manifest_key:
                return
            # A segment named by the manifest can be merged away and swept
            # between reading the manifest and loading it; read again. One
            # still missing after that is gone for good (a partial copy, a
            # sync tool), and only a rebuild brings it back.
            for attempt in range(5):
                manifest = self._read_manifest_strict()
                if manifest is None:
                    self._forget_view()
                    return
                if _version(manifest) == self._generation:
                    self._manifest_key = key
                    return
                try:
                    self._load_view(manifest)
                except FileNotFoundError as exc:
                    if attempt == 4:
                        raise VectorStoreUnreadableError(
                            f"a segment file of the vector store at {self._dir} is missing "
                            f"({exc}); run repowise reindex to rebuild the store"
                        ) from exc
                    time.sleep(0.02)
                    key = self._manifest_stat()
                    continue
                self._manifest_key = key
                return

    def _load_segment(self, name: str, dim: int) -> _Segment:
        try:
            return _read_segment(self._dir, _read_segment_meta(self._dir, name), dim)
        except (FileNotFoundError, VectorStoreUnreadableError):
            raise
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise VectorStoreUnreadableError(
                f"segment {name} in {self._dir} could not be read: {exc}"
            ) from exc

    def _cached_segment(self, seg: _Segment | None) -> _Segment | None:
        """*seg* when its files are still there; a mapping outlives an unlink on POSIX."""
        if seg is None:
            return None
        for path in _segment_paths(self._dir, seg.meta.name):
            if not path.is_file():
                raise FileNotFoundError(path)
        return seg

    def _load_view(self, manifest: dict[str, Any]) -> None:
        dim = manifest.get("dim")
        names = [str(s["name"]) for s in manifest["segments"]]
        if names and not (isinstance(dim, int) and dim > 0):
            raise VectorStoreUnreadableError(f"{self._dir} manifest records no vector width")
        # Segments are immutable, so one already mapped is reused and a
        # reload after a write maps only what the write added. The store id
        # keeps a rebuilt directory from matching an old store's segment.
        same_store = _version(manifest)[0] == (self._generation or ("",))[0]
        cache = self._segments if same_store else {}
        segments = {n: self._cached_segment(cache.get(n)) or self._load_segment(n, dim) for n in names}
        ordered = [segments[n] for n in names]
        live = _live_rows([s.meta for s in ordered])
        parts = _build_parts(ordered, live)
        self._segments = segments
        self._generation = _version(manifest)
        with self._state_lock:
            self._clear_view()
            self._dim = dim
            self._parts = parts
            self._count = sum(len(p) for p in parts)
            self._ordered = ordered

    async def open(self) -> None:
        """Load the store now, off the loop."""
        await asyncio.to_thread(self._refresh)

    # -- search -------------------------------------------------------------

    def _result(self, part: _Part, local: int, score: float, query: str | None) -> SearchResult:
        seg, row = part.seg, part.row(local)
        meta = seg.meta
        return SearchResult(
            page_id=meta.page_ids[row],
            title=meta.titles[row],
            page_type=meta.page_types[row],
            target_path=meta.target_paths[row],
            score=score,
            snippet=_evidence(seg.snippet(row), query),
            search_type="vector",
        )

    def _top(self, vector: Any, limit: int, query: str | None) -> list[SearchResult]:
        import numpy as np

        with self._state_lock:
            parts, n = self._parts, self._count
            if n == 0 or limit <= 0:
                return []
            q = np.asarray(vector, dtype=np.float32).reshape(-1)
            if q.shape[0] != self._dim:
                raise ValueError(
                    f"query vector has {q.shape[0]} dimensions; the store at {self._dir} "
                    f"holds {self._dim}-wide vectors (run repowise reindex after "
                    "switching embedders)"
                )
            k = min(limit, n)
            q_norm = float(np.linalg.norm(q.astype(np.float64)))
            if not np.isfinite(q_norm) or q_norm == 0:
                return []  # no direction to rank by
            # The matrix product rounds a row's score differently depending on
            # how many rows share its segment, so two identical vectors can
            # score 1 ulp apart and a merge would change which one wins a tie.
            # The product only picks candidates, with a margin far wider than
            # that error; the candidates are then scored row by row in float64,
            # which depends on the row alone, before the tie-break.
            margin = 1e-4 * q_norm
            q64 = q.astype(np.float64)
            scores, owners, locals_ = [], [], []
            for pi, part in enumerate(parts):
                s = part.seg.vectors @ q
                if part.rows is not None:
                    s = s[part.rows]
                s = s * part.inv
                # A non-finite vector scores NaN; it ranks last instead of
                # poisoning the cut-off below.
                s[~np.isfinite(s)] = -np.inf
                take = min(k, len(s))
                if take < len(s):
                    # Every row near the part's k-th score goes on, so the
                    # position order below decides ties as one global sort would.
                    kth = s[np.argpartition(-s, take - 1)[take - 1]]
                    idx = np.flatnonzero(s >= kth - margin)
                else:
                    idx = np.arange(len(s))
                rows = idx if part.rows is None else part.rows[idx]
                exact = np.empty(len(rows), dtype=np.float64)
                # In chunks: when most rows tie (a store of one repeated
                # vector), the candidates are most of the segment.
                for start in range(0, len(rows), _CHUNK_ROWS):
                    v = np.asarray(
                        part.seg.vectors[rows[start : start + _CHUNK_ROWS]], dtype=np.float64
                    )
                    norms = np.sqrt((v * v).sum(axis=1))
                    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
                        chunk = (v * q64).sum(axis=1) / (norms * q_norm)
                    chunk[norms == 0] = 0.0
                    exact[start : start + len(chunk)] = chunk
                exact[~np.isfinite(exact)] = -np.inf
                scores.append(exact)
                owners.append(np.full(len(idx), pi))
                locals_.append(idx)
            all_scores = np.concatenate(scores)
            all_owners = np.concatenate(owners)
            all_locals = np.concatenate(locals_)
            position = np.asarray(
                [parts[o].order[i] for o, i in zip(all_owners, all_locals, strict=True)]
            )
            order = np.lexsort((position, -all_scores))[:k]
            return [
                self._result(
                    parts[int(all_owners[i])],
                    int(all_locals[i]),
                    float(all_scores[i]),
                    query,
                )
                for i in order
            ]

    async def search(
        self, query: str, limit: int = 10, *, kind: str = "query"
    ) -> list[SearchResult]:
        await self.open()
        if not self._count:
            return []
        q_vecs = await self._embedder.embed([query], kind=kind)
        return self._top(q_vecs[0], limit, query)

    async def search_by_vector(self, vector: list[float], limit: int = 10) -> list[SearchResult]:
        await self.open()
        return self._top(vector, limit, None)

    async def search_many(
        self, queries: list[str], limit: int = 10, *, kind: str = "query"
    ) -> list[list[SearchResult]]:
        """One embedder call for all queries; the lookups are local."""
        if not queries:
            return []
        await self.open()
        if not self._count:
            return [[] for _ in queries]
        q_vecs = await self._embedder.embed(list(queries), kind=kind)
        out: list[list[SearchResult]] = []
        for query, q_vec in zip(queries, q_vecs, strict=True):
            try:
                out.append(self._top(q_vec, limit, query))
            except Exception:
                out.append([])
        return out

    def _view_ids(self) -> list[str]:
        if self._ids is None:
            self._ids = [
                part.seg.meta.page_ids[part.row(i)] for part in self._parts for i in range(len(part))
            ]
        return self._ids

    async def list_page_ids(self) -> set[str]:
        try:
            await self.open()
        except Exception as exc:
            logger.warning(
                "Failed to read page IDs from the vector store at %s. The store may "
                "be damaged; repowise will regenerate pages instead. Run 'repowise "
                "reindex' to rebuild it. Error: %s",
                self._dir,
                exc,
            )
            return set()
        with self._state_lock:
            return set(self._view_ids())

    def __len__(self) -> int:
        return self._count

    async def holds_current_vectors(self) -> bool:
        width = getattr(self._embedder, "dimensions", None)
        try:
            await self.open()
        except Exception:
            return False
        manifest = read_vector_manifest(self._dir)
        if width is None or not manifest or not manifest.get("segments"):
            return False
        if manifest.get("dim") != width:
            return False
        recorded = manifest.get("embedder")
        current = embedder_identity(self._embedder)
        return recorded is None or current is None or recorded == current

    def enable_reindex_replacement(self) -> None:
        """Replace another model's segments on the first committed reindex write."""
        self._replace_other_model = True

    async def holds_other_model(self) -> bool:
        """Whether the store holds vectors from a model other than this embedder's.

        True for a store marked mixed, or one recorded for another model.
        False when either side names no model (a converted store, a mock).
        """
        manifest = read_vector_manifest(self._dir)
        current = embedder_identity(self._embedder)
        if not manifest or not manifest.get("segments") or current is None:
            return False
        recorded = manifest.get("embedder")
        return recorded is not None and recorded != current

    def _path_index(self) -> dict[str, tuple[_Segment, int]]:
        """First live row per target path, in the order pages were first written."""
        if self._by_path is None:
            ordered = self._ordered
            by_path: dict[str, tuple[_Segment, int]] = {}
            for si, row in _live_rows([s.meta for s in ordered]).values():
                path = ordered[si].meta.target_paths[row]
                if path and path not in by_path:
                    by_path[path] = (ordered[si], row)
            self._by_path = by_path
        return self._by_path

    @staticmethod
    def _summary_at(where: tuple[_Segment, int]) -> str:
        seg, row = where
        return seg.snippet(row)[:_SNIPPET_LEN]

    async def get_page_summary_by_path(self, path: str) -> dict | None:
        """``{'summary', 'key_exports'}`` from the first row on *path*, or None.

        The summary is the opening of the stored snippet, at the width it
        always had: this text goes into a prompt. ``key_exports`` is not
        stored, so it comes back empty; the caller only uses the summary.
        """
        try:
            await self.open()
        except Exception:
            return None
        with self._state_lock:
            where = self._path_index().get(path)
            if where is None:
                return None
            return {"summary": self._summary_at(where), "key_exports": []}

    async def get_page_summaries_by_paths(self, paths: list[str]) -> dict[str, dict]:
        if not paths:
            return {}
        try:
            await self.open()
        except Exception:
            return {}
        out: dict[str, dict] = {}
        with self._state_lock:
            index_of = self._path_index()
            for path in dict.fromkeys(paths):
                where = index_of.get(path)
                if where is None:
                    continue
                summary = self._summary_at(where)
                if summary:
                    out[path] = {"summary": summary, "key_exports": []}
        return out

    async def close(self) -> None:
        """Drop the loaded view and unmap its segments."""
        with self._refresh_lock:
            self._forget_view()
            self._metas.clear()

    # -- stored rows (decision-vector rekeys) --------------------------------

    def _stored_rows(self, page_ids: set[str]) -> dict[str, dict]:
        """Each live row of *page_ids* as plain data: its vector and metadata."""
        self._refresh()
        with self._state_lock:
            ordered = list(self._ordered)
        live = _live_rows([seg.meta for seg in ordered])
        rows: dict[str, dict] = {}
        for page_id in sorted(page_ids):
            where = live.get(page_id)
            if where is None:
                continue
            seg, row = ordered[where[0]], where[1]
            meta = seg.meta
            rows[page_id] = {
                "page_id": page_id,
                "vector": [float(v) for v in seg.vectors[row]],
                "title": meta.titles[row],
                "page_type": meta.page_types[row],
                "target_path": meta.target_paths[row],
                "snippet": seg.snippet(row),
            }
        return rows

    @staticmethod
    def _row_from_stored(page_id: str, stored: dict) -> _Row:
        return _Row(
            page_id=page_id,
            vector=stored["vector"],
            title=stored["title"],
            page_type=stored["page_type"],
            target_path=stored["target_path"],
            snippet=stored["snippet"],
        )

    async def existing_page_ids(self, page_ids: set[str]) -> set[str]:
        if not page_ids:
            return set()
        await self.open()
        with self._state_lock:
            ordered = list(self._ordered)
        live = _live_rows([seg.meta for seg in ordered])
        return {page_id for page_id in page_ids if page_id in live}

    async def stored_texts(self, page_ids: set[str]) -> dict[str, tuple[str, str]]:
        """The ``(title, snippet)`` each stored id was embedded with; no vector is read."""
        await self.open()
        with self._state_lock:
            ordered = list(self._ordered)

        def read() -> dict[str, tuple[str, str]]:
            return {
                page_id: (ordered[si].meta.titles[row], ordered[si].snippet(row))
                for page_id, (si, row) in _live_rows([seg.meta for seg in ordered]).items()
                if page_id in page_ids
            }

        return await asyncio.to_thread(read)

    async def copy_vectors(self, mapping: dict[str, str]) -> set[str]:
        """Copy stored rows to new ids in one commit, without embedding.

        Every source is read before anything is written, so a chain through an
        occupied id (``a -> b``, ``b -> c``) copies the values each source held.
        """
        if not mapping:
            return set()
        before = await asyncio.to_thread(self._stored_rows, set(mapping))
        if not before:
            return set()
        rows = [self._row_from_stored(mapping[old], stored) for old, stored in before.items()]
        await asyncio.to_thread(self._commit, rows, [])
        return set(before)

    async def vectors_match(self, page_ids: set[str]) -> bool:
        """Whether every id holds the same vector and the same stored metadata."""
        if not page_ids:
            return False
        rows = await asyncio.to_thread(self._stored_rows, set(page_ids))
        if rows.keys() != page_ids:
            return False
        values = [{k: v for k, v in row.items() if k != "page_id"} for row in rows.values()]
        return all(values[0] == value for value in values[1:])

    def decision_vector_journal(self, repository_id: str) -> Path:
        # One store can hold several repositories (a workspace), so one journal each.
        identity = sha256(repository_id.encode()).hexdigest()
        return self._dir / f"decision-vectors-{identity}.undo"

    def decision_rekey_pending(self) -> bool:
        return has_pending_decision_rekey(self._dir)

    async def refresh_vector_snapshot(self) -> None:
        """Read the manifest again, so rows another process committed are seen."""
        await self.open()

    async def snapshot_vectors(self, page_ids: set[str]) -> dict[str, dict | None]:
        """Each id's stored row as plain JSON data, or ``None`` when it has none."""
        before: dict[str, dict | None] = dict.fromkeys(page_ids)
        if page_ids:
            before.update(await asyncio.to_thread(self._stored_rows, set(page_ids)))
        return before

    async def restore_vectors(self, before: dict[str, dict | None]) -> None:
        """Put back exactly *before*: its rows written, its ``None`` ids deleted."""
        rows = [self._row_from_stored(key, row) for key, row in before.items() if row is not None]
        deletes = sorted(key for key, row in before.items() if row is None)
        if rows or deletes:
            self._dir.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(self._commit, rows, deletes)

    async def preserve_vectors(self, page_ids: set[str]) -> Callable[[], Awaitable[None]]:
        before = await self.snapshot_vectors(page_ids)

        async def restore() -> None:
            await self.restore_vectors(before)

        return restore

    # -- writes -------------------------------------------------------------

    @staticmethod
    def _row(page_id: str, vector: Any, metadata: dict) -> _Row:
        content = str(metadata.get("content", ""))
        return _Row(
            page_id=page_id,
            vector=vector,
            title=str(metadata.get("title", "")),
            page_type=str(metadata.get("page_type", "")),
            target_path=str(metadata.get("target_path", "")),
            snippet=content[:STORED_SNIPPET_CHARS],
        )

    async def embed_and_upsert(self, page_id: str, text: str, metadata: dict) -> None:
        vectors = await self._embedder.embed(
            [cap_embed_text(page_id, text, embedder=self._embedder)]
        )
        meta = {"content": text, **metadata}
        await asyncio.to_thread(self._commit, [self._row(page_id, vectors[0], meta)], [])

    async def embed_batch(self, items: list[tuple[str, str, dict]]) -> None:
        """Embed in request-sized chunks and write once per batch.

        One embedder call per :data:`EMBED_BATCH_MAX_ITEMS` items: a whole
        generation level in one request blew OpenAI's 300k-token cap. A failed
        chunk does not sink the rest; the summary error is raised at the end so
        callers still see the loss. Embedded chunks are written together, so a
        failed write reports every chunk it carried, at the ``persistence``
        stage, and leaves the store as it was.
        """
        if not items:
            return
        failures: list[BatchChunkFailure] = []
        rows: list[_Row] = []
        chunks: list[list[tuple[str, str, dict]]] = []
        for chunk, texts in iter_embed_chunks(items, embedder=self._embedder):
            try:
                vectors = await self._embedder.embed(texts)
            except Exception as exc:  # isolate per provider request
                failures.append(BatchChunkFailure(tuple(chunk), "embedding", exc))
                continue
            try:
                chunk_rows = [
                    self._row(page_id, vector, {"content": text, **metadata})
                    for (page_id, text, metadata), vector in zip(chunk, vectors, strict=True)
                ]
            except Exception as exc:
                failures.append(BatchChunkFailure(tuple(chunk), "persistence", exc))
                continue
            rows.extend(chunk_rows)
            chunks.append(chunk)
        if rows:
            try:
                await asyncio.to_thread(self._commit, rows, [])
            except Exception as exc:  # preserve vectors' failure stage for callers
                failures.extend(BatchChunkFailure(tuple(c), "persistence", exc) for c in chunks)
        if failures:
            raise BatchEmbeddingError(failures=failures, total_items=len(items))

    async def upsert_vectors(self, items: list[tuple[str, list[float], dict]]) -> bool:
        if not items:
            return True
        rows = [self._row(page_id, vector, metadata) for page_id, vector, metadata in items]
        await asyncio.to_thread(self._commit, rows, [])
        return True

    async def delete(self, page_id: str) -> None:
        await self.delete_many([page_id])

    async def delete_many(self, page_ids: list[str]) -> None:
        if not page_ids:
            return
        await asyncio.to_thread(self._commit, [], list(page_ids))

    # -- commit (runs on a worker thread, under the writer lock) -------------

    def _meta(self, name: str, rows: int | None) -> _SegmentMeta:
        meta = self._metas.get(name)
        if meta is None or (rows is not None and len(meta.page_ids) != rows):
            meta = self._metas[name] = _read_segment_meta(self._dir, name)
        return meta

    def _commit(self, rows: list[_Row], deletes: list[str]) -> None:
        if not rows and (not deletes or not self._holds_anything()):
            return  # nothing stored, so nothing to delete: create no store for it
        with _writer_lock(self._dir):
            try:
                self._commit_locked(rows, deletes)
            except BaseException:
                # A failed commit can leave metadata cached for a segment the
                # manifest never named; the next writer may reuse that name.
                self._metas.clear()
                raise

    def _commit_locked(self, rows: list[_Row], deletes: list[str]) -> None:
        manifest = self._manifest_for_write()
        entries = manifest["segments"]
        names = [str(s["name"]) for s in entries]
        if self._manifest_stat() is not None:
            # Files no manifest names (a killed writer's) are reclaimed before
            # this write needs the space, not only after it succeeds.
            self._sweep_after_commit(set(names))
        dim = manifest.get("dim") if names else None
        identity = manifest.get("embedder") if names else None
        if rows:
            names, dim, identity = self._plan_upsert(rows, names, dim, identity)
        rows_of = {str(s["name"]): s.get("rows") for s in entries}
        metas = [self._meta(n, rows_of.get(n)) for n in names]
        live = _live_rows(metas)
        effective_deletes = [p for p in dict.fromkeys(deletes) if p in live]
        if not rows and not effective_deletes:
            return
        # Last write of a page wins inside one batch, as it did chunk by chunk.
        unique_rows = list({r.page_id: r for r in rows}.values())
        store_id = manifest.get("store_id") or uuid.uuid4().hex
        generation = int(manifest.get("generation") or 0) + 1
        name = _segment_name(store_id, generation)
        try:
            new_meta = _write_segment(self._dir, name, unique_rows, effective_deletes, dim)
            self._metas[name] = new_meta
            names.append(name)
            metas.append(new_meta)
            names, metas = self._maybe_compact(names, metas, dim, store_id, generation)
            self._write_manifest(
                {
                    **_manifest_for(names, metas, dim=dim, generation=generation),
                    "store_id": store_id,
                    "embedder": identity,
                    **{k: manifest[k] for k in ("converted_from",) if k in manifest},
                }
            )
        except BaseException:
            # Every segment this generation wrote (a merge's too) shares the
            # name up to its random part; unpublished, each retry would add more.
            self._remove_unpublished(name[: name.rindex("-") + 1])
            raise
        _fsync_dir(self._dir)
        self._sweep_after_commit(set(names))

    def _remove_unpublished(self, prefix: str) -> None:
        """Delete segment files named *prefix*... that no manifest names. Under the lock."""
        manifest = read_vector_manifest(self._dir)
        segments = manifest.get("segments") if manifest else []
        if not isinstance(segments, list) or (manifest is None and self._manifest_stat()):
            return  # an unreadable manifest might name them: leave everything
        named = {str(s.get("name")) for s in segments if isinstance(s, dict)}
        for path in self._dir.glob(f"{prefix}*"):
            if path.name.split(".", 1)[0] not in named:
                self._metas.pop(path.name.split(".", 1)[0], None)
                with contextlib.suppress(OSError):
                    path.unlink()

    def _holds_anything(self) -> bool:
        """Whether a store exists here. A LanceDB one has nothing to delete."""
        return self._manifest_stat() is not None

    def _check_legacy(self) -> None:
        """Refuse a missing store whose only vectors are in a LanceDB one."""
        if self._refuse_legacy and legacy_store_needs_reindex(self._dir):
            raise VectorStoreUnreadableError(LEGACY_STORE_MESSAGE)

    def _manifest_for_write(self) -> dict[str, Any]:
        """The current manifest. Under the lock."""
        if self._manifest_stat() is None:
            self._check_legacy()
        manifest = self._read_manifest_strict() or _empty_manifest(generation=0)
        if manifest.get("store_id") != self._metas_store_id:
            self._metas.clear()
            self._metas_store_id = manifest.get("store_id")
        return manifest

    def _plan_upsert(
        self, rows: list[_Row], names: list[str], dim: int | None, identity: str | None
    ) -> tuple[list[str], int, str | None]:
        """``(segments to keep, width, embedder)`` for writing *rows*."""
        current = embedder_identity(self._embedder)
        width = self._write_width(rows, dim)
        # Compare against the locked manifest each time. Once the switch is
        # published, subsequent batches keep the new model's segments.
        switching_model = (
            self._replace_other_model
            and current is not None
            and identity is not None
            and identity != current
        )
        if (dim is not None and dim != width) or switching_model:
            if self.decision_rekey_pending():
                raise RuntimeError(
                    "Cannot replace the vector store while a decision rekey is pending"
                )
            logger.warning(
                "vector_store_rebuilt path=%s old=%s/%s new=%s/%s",
                self._dir,
                dim,
                identity,
                width,
                current,
            )
            names, identity = [], None
        # Outside reindex, another model's same-width vectors are kept, not
        # dropped: one scoped write (a serve job, a doctor repair) must not take
        # every other page out of search. It is marked mixed instead, so
        # holds_current_vectors is false for both models and neither reuses a
        # vector the other wrote; reindex replaces it.
        if not names or identity is None:
            return names, width, current
        if current is None or identity == current:
            return names, width, identity
        return names, width, MIXED_EMBEDDERS

    def _write_width(self, rows: list[_Row], dim: int | None) -> int:
        """The width *rows* write, refusing mock vectors over a real store."""
        width = len(rows[0].vector)
        if any(len(r.vector) != width for r in rows):
            raise ValueError("vectors in one write have different widths")
        if dim is not None and dim > width and isinstance(self._embedder, MockEmbedder):
            # Rebuilding on a width change is right when a real embedder
            # changes model, never for test or keyless vectors: it would trade
            # every real page and decision vector for ones no query can rank on.
            raise MockWouldReplaceStoreError(
                f"The vector store at {self._dir} holds {dim}-wide vectors from a real "
                f"embedder; {width}-wide mock vectors would replace every one of them, so "
                "the write was refused. Delete that folder to replace it on purpose."
            )
        return width

    def _sweep_after_commit(self, keep: set[str]) -> list[Path]:
        """The write is published; a cleanup error must not report it as failed."""
        try:
            return self._sweep(keep)
        except OSError as exc:
            logger.warning("vector_store_sweep_failed path=%s error=%s", self._dir, exc)
            return []

    def _maybe_compact(
        self,
        names: list[str],
        metas: list[_SegmentMeta],
        dim: int,
        store_id: str,
        generation: int,
    ) -> tuple[list[str], list[_SegmentMeta]]:
        stored = sum(len(m.page_ids) for m in metas)
        live = _live_rows(metas)
        dead = stored - len(live)
        full = dead > max(_DEAD_FRACTION * stored, 256)
        if not full and len(names) <= _MAX_SEGMENTS:
            return names, metas
        base_rows = len(metas[0].page_ids)
        tail_rows = stored - base_rows
        if not full and tail_rows < base_rows:
            # Merge the small tail only: its cost is the size of the recent
            # writes, not of the whole store.
            name = _segment_name(store_id, generation, "-t")
            merged = self._merge(metas[1:], dim, name, keep_deletes=True)
            return [names[0], merged.name], [metas[0], merged]
        name = _segment_name(store_id, generation, "-m")
        merged = self._merge(metas, dim, name, keep_deletes=False)
        return [merged.name], [merged]

    def _merge(
        self, metas: list[_SegmentMeta], dim: int, name: str, *, keep_deletes: bool
    ) -> _SegmentMeta:
        """Write the live rows of *metas* as one segment, a chunk at a time."""
        import numpy as np

        live = list(_live_rows(metas).values())
        # A merged tail still has to delete, from the base before it, every
        # id any of its segments deleted (a re-added id is in the rows too and
        # wins, because rows apply after deletes).
        deleted = list(dict.fromkeys(p for m in metas for p in m.deleted)) if keep_deletes else []
        writer = _SegmentWriter(self._dir, name, len(live), dim)
        segs: dict[int, _Segment] = {}
        try:
            # Rows keep the order pages were first written, so a merge changes
            # neither which page a path summary comes from nor how ties break.
            for start in range(0, len(live), _CHUNK_ROWS):
                chunk = live[start : start + _CHUNK_ROWS]
                vectors = np.empty((len(chunk), dim), dtype=np.float32)
                by_segment: dict[int, tuple[list[int], list[int]]] = {}
                for pos, (si, row) in enumerate(chunk):
                    dst, src = by_segment.setdefault(si, ([], []))
                    dst.append(pos)
                    src.append(row)
                for si, (dst, src) in by_segment.items():
                    if si not in segs:
                        segs[si] = _read_segment(self._dir, metas[si], dim, norms=False)
                    vectors[dst] = segs[si].vectors[np.asarray(src, dtype=np.int64)]
                writer.add_block(
                    vectors,
                    [metas[si].page_ids[r] for si, r in chunk],
                    [metas[si].titles[r] for si, r in chunk],
                    [metas[si].page_types[r] for si, r in chunk],
                    [metas[si].target_paths[r] for si, r in chunk],
                    [segs[si].snippet(r).encode("utf-8") for si, r in chunk],
                )
            segs.clear()  # unmapped before the sweep tries to delete their files
            merged = writer.finish(deleted)
        except BaseException:
            segs.clear()  # the traceback keeps this frame; it must not keep the maps
            writer.abort()
            raise
        self._metas[name] = merged
        return merged

    def _write_manifest(self, manifest: dict[str, Any]) -> None:
        # The segments it names must be durable before the manifest is.
        _fsync_dir(self._dir)
        data = json.dumps(manifest, indent=1).encode("utf-8")
        _write_file_atomic(self._dir / MANIFEST_NAME, lambda fh: fh.write(data))

    def _sweep(self, keep: set[str]) -> list[Path]:
        """Delete segment files the manifest no longer names. Best-effort.

        A reader may still map one of them until its next search reloads the
        view; Windows then refuses the delete and a later write sweeps it. A
        reader that finds its segment gone rereads the manifest.
        """
        left: list[Path] = []
        for path in self._dir.iterdir():
            name = path.name
            if name.endswith(".tmp"):
                # A crashed writer's temp file. Only this store's own: the lock
                # file's temp belongs to a writer waiting for the lock now.
                if name.startswith(("seg-", MANIFEST_NAME)):
                    with contextlib.suppress(OSError):
                        path.unlink()
                continue
            if not name.startswith("seg-"):
                continue
            stem = name.split(".", 1)[0]
            if stem in keep:
                continue
            self._metas.pop(stem, None)
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                left.append(path)
        return left

    async def reset(self) -> list[Path]:
        """Replace the store with an empty one, whatever state it is in.

        For ``reindex`` when the store cannot be read: every row is about to
        be written again, and an unreadable manifest would otherwise fail each
        of those writes. A LanceDB store beside it is left alone.

        Returns the old segment files another running process still maps
        (Windows will not delete them); the next write removes them once that
        process has moved on.
        """
        return await asyncio.to_thread(self._reset_sync)

    async def reclaim(self) -> None:
        """Delete segment files no manifest names, under the writer lock.

        For ``reindex`` before it writes: a write killed before its first commit
        leaves segments with no manifest, which only a later successful write
        would sweep. Checked under the lock, so a manifest another writer
        publishes meanwhile keeps its segments.
        """
        if self._dir.is_dir():
            await asyncio.to_thread(self._reclaim_sync)

    def _reclaim_sync(self) -> None:
        with _writer_lock(self._dir):
            manifest = self._read_manifest_strict() or _empty_manifest(generation=0)
            self._sweep_after_commit({str(s["name"]) for s in manifest["segments"]})

    def _reset_sync(self) -> list[Path]:
        # The refresh lock is held throughout (taken before the writer lock,
        # the order a refresh would take them), so this instance cannot map the
        # old view again before the sweep.
        with self._refresh_lock:
            self._forget_view()
            with _writer_lock(self._dir):
                self._metas.clear()
                self._write_manifest(_empty_manifest(generation=1))
                _fsync_dir(self._dir)
                return self._sweep_after_commit(set())
