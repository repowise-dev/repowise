"""One-time conversion of a LanceDB store into a :class:`NumpyVectorStore` segment.

Runs the first time a :class:`~.numpy_store.NumpyVectorStore` opens beside a
``.repowise/lancedb`` table and finds no store of its own, under the store's
writer lock. No embedding call: the vectors are read as they are.

- The table is read in batches and each batch is written straight into the
  new segment's memory-mapped file, so memory stays near one batch whatever
  the table's size (the segment's pages are file-backed and the OS can drop
  them).
- A store of mock vectors (8 wide, every component non-negative) is dropped,
  not converted: those vectors carry no signal and nothing searches them.
- A page written twice keeps its last row, as LanceDB's upsert did.
- Before anything is committed the result is checked against the source: the
  row count (one row per page id) and the top-10 for a sample of stored
  vectors, searched both ways.
- A store that cannot be read, or lancedb that cannot be imported, raises
  :class:`~.numpy_store.VectorStoreUnreadableError`, whose fix is
  ``repowise reindex``. Nothing is committed, so the next open tries again.
- The LanceDB directory is never modified or removed here.

lancedb is imported only inside this module's function, so a converted repo
never loads it.
"""

from __future__ import annotations

import contextlib
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .numpy_store import _SegmentMeta

logger = logging.getLogger(__name__)

#: The mock and keyless embedders' width.
_MOCK_DIM = 8
#: Rows read from LanceDB per batch.
_BATCH_ROWS = 4096
#: Stored vectors searched both ways before a conversion is committed.
_PARITY_SAMPLES = 8
_PARITY_K = 10
#: Scores this close to the 10th are ties, and either side may keep them.
_TIE_TOLERANCE = 1e-5
_COLUMNS = ["page_id", "vector", "title", "page_type", "target_path", "content_snippet"]


def convert_lancedb_store(
    lance_dir: Path, store_dir: Path, name: str
) -> tuple[list[str], list[_SegmentMeta], int | None, str]:
    """Write *lance_dir*'s table as segment *name* in *store_dir*.

    Returns ``(segment names, segment metas, width, source note)`` for the
    caller to commit in a manifest. An empty name list means nothing worth
    keeping (a mock store, or an empty table).
    """
    from .numpy_store import LEGACY_TABLE_NAME, VectorStoreUnreadableError

    try:
        import lancedb  # type: ignore[import]
    except Exception as exc:
        raise VectorStoreUnreadableError(
            f"a LanceDB store at {lance_dir} needs converting, and lancedb could not be "
            f"imported ({type(exc).__name__}: {exc})"
        ) from exc

    try:
        table = lancedb.connect(str(lance_dir)).open_table(LEGACY_TABLE_NAME)
        source_rows = int(table.count_rows())
        dim = _vector_width(table.schema)
    except Exception as exc:
        raise VectorStoreUnreadableError(
            f"the LanceDB store at {lance_dir} could not be read ({type(exc).__name__}: {exc})"
        ) from exc
    if source_rows == 0 or dim is None:
        logger.warning("vector_store_converted path=%s rows=0", lance_dir)
        return [], [], None, "lancedb (empty)"

    try:
        if dim == _MOCK_DIM and _all_non_negative(table):
            logger.warning("vector_store_mock_dropped path=%s rows=%d", lance_dir, source_rows)
            return [], [], None, "lancedb (mock vectors dropped)"
        store_dir.mkdir(parents=True, exist_ok=True)
        meta = _copy_table(table, store_dir, name, source_rows, dim, lance_dir)
    except (VectorStoreUnreadableError, OSError):
        _remove_segment(store_dir, name)  # a failed parity check leaves no copy behind
        raise
    except MemoryError as exc:
        _remove_segment(store_dir, name)
        # reindex builds the store without converting, so it is the way out.
        raise VectorStoreUnreadableError(
            f"converting the LanceDB store at {lance_dir} ran out of memory"
        ) from exc
    except Exception as exc:
        _remove_segment(store_dir, name)
        raise VectorStoreUnreadableError(
            f"the LanceDB store at {lance_dir} could not be read ({type(exc).__name__}: {exc})"
        ) from exc
    logger.warning(
        "vector_store_converted path=%s rows=%d pages=%d dim=%d",
        lance_dir,
        source_rows,
        len(meta.page_ids),
        dim,
    )
    return [name], [meta], dim, "lancedb"


def _vector_width(schema: Any) -> int | None:
    try:
        field = schema.field("vector")
    except KeyError:
        return None
    size = getattr(field.type, "list_size", None)
    return size if isinstance(size, int) and size > 0 else None


def _all_non_negative(table: Any) -> bool:
    """Whether every component of every 8-wide vector is >= 0 (the mock's hash)."""
    import numpy as np

    for batch in _batches(table, ["vector"]):
        if batch.column("vector").null_count:
            return False  # not a mock store; the copy reports the missing vector
        flat = batch.column("vector").flatten().to_numpy(zero_copy_only=False)
        if not bool((np.asarray(flat) >= 0).all()):
            return False
    return True


def _batches(table: Any, wanted: list[str] | None = None):
    """The table's rows in batches, without materialising it where lancedb allows.

    Only the columns the table has: a store from an older version may lack
    the metadata ones, which then read as empty.
    """
    present = set(table.schema.names)
    columns = [c for c in (wanted or _COLUMNS) if c in present]
    try:
        return table.search().select(columns).limit(None).to_batches(_BATCH_ROWS)
    except (AttributeError, TypeError, ValueError):
        # An older lancedb without a streaming scan: the table in memory once.
        return table.to_arrow().select(columns).to_batches(_BATCH_ROWS)


def _strings(batch: Any, name: str) -> list[str]:
    if name not in batch.schema.names:
        return [""] * batch.num_rows
    return [str(v) if v is not None else "" for v in batch.column(name).to_pylist()]


def _copy_table(
    table: Any, store_dir: Path, name: str, source_rows: int, dim: int, lance_dir: Path
) -> _SegmentMeta:
    """Stream the table into segment *name*.

    Rows land in arrival order. When a page appears twice, a second pass
    copies only each page's last row into the final segment.
    """
    import numpy as np

    from .numpy_store import VectorStoreUnreadableError, _SegmentWriter

    writer = _SegmentWriter(store_dir, name, source_rows, dim)
    try:
        for batch in _batches(table):
            if batch.num_rows == 0:
                continue
            column = batch.column("vector")
            if column.null_count:
                # A row with no vector cannot be searched or converted; the
                # pages are embedded again instead.
                raise VectorStoreUnreadableError(
                    f"the LanceDB store at {lance_dir} holds rows with no vector"
                )
            flat = column.flatten().to_numpy(zero_copy_only=False)
            vectors = np.asarray(flat, dtype=np.float32).reshape(-1, dim)
            writer.add_block(
                vectors,
                [str(p) for p in batch.column("page_id").to_pylist()],
                _strings(batch, "title"),
                _strings(batch, "page_type"),
                _strings(batch, "target_path"),
                [s.encode("utf-8") for s in _strings(batch, "content_snippet")],
            )
        meta = writer.finish([])
    except ValueError as exc:  # fewer or more rows arrived than counted
        writer.abort()
        raise VectorStoreUnreadableError(f"converting {lance_dir}: {exc}") from exc
    except BaseException:
        writer.abort()
        raise

    last = {page_id: i for i, page_id in enumerate(meta.page_ids)}
    if len(last) != len(meta.page_ids):
        logger.warning(
            "vector_store_convert_duplicates path=%s rows=%d pages=%d",
            lance_dir,
            len(meta.page_ids),
            len(last),
        )
        # A page written twice keeps its stale row in LanceDB's search too, so
        # the two top-10s legitimately differ; the row count still holds.
        return _keep_last_rows(store_dir, name, meta, sorted(last.values()), dim)
    _check_parity(table, store_dir, meta, dim, lance_dir)
    return meta


def _keep_last_rows(
    store_dir: Path, name: str, meta: _SegmentMeta, keep: list[int], dim: int
) -> _SegmentMeta:
    """Rewrite segment *name* with only the rows in *keep*, a chunk at a time."""
    import numpy as np

    from .numpy_store import _CHUNK_ROWS, _read_segment, _segment_paths, _SegmentWriter

    staged = f"{name}-dup"
    for old, new in zip(
        _segment_paths(store_dir, name), _segment_paths(store_dir, staged), strict=True
    ):
        old.replace(new)
    meta.name = staged
    source = _read_segment(store_dir, meta, dim, norms=False)
    writer = _SegmentWriter(store_dir, name, len(keep), dim)
    try:
        for start in range(0, len(keep), _CHUNK_ROWS):
            chunk = keep[start : start + _CHUNK_ROWS]
            writer.add_block(
                np.asarray(source.vectors[np.asarray(chunk, dtype=np.int64)]),
                [meta.page_ids[r] for r in chunk],
                [meta.titles[r] for r in chunk],
                [meta.page_types[r] for r in chunk],
                [meta.target_paths[r] for r in chunk],
                [source.snippet(r).encode("utf-8") for r in chunk],
            )
        kept = writer.finish([])
    except BaseException:
        writer.abort()
        raise
    finally:
        del source  # unmapped before its files are removed
    _remove_segment(store_dir, staged)
    return kept


def _remove_segment(store_dir: Path, name: str) -> None:
    from .numpy_store import _segment_paths

    for path in _segment_paths(store_dir, name):
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)


def _check_parity(
    table: Any, store_dir: Path, meta: _SegmentMeta, dim: int, lance_dir: Path
) -> None:
    """Top-10 from LanceDB and from the converted segment agree on a sample."""
    import numpy as np

    from .numpy_store import VectorStoreUnreadableError, _read_segment

    seg = _read_segment(store_dir, meta, dim)
    q = None
    page_ids = meta.page_ids
    n = len(page_ids)
    k = min(_PARITY_K, n)
    step = max(1, n // _PARITY_SAMPLES)
    index_of = {page_id: i for i, page_id in enumerate(page_ids)}
    try:
        for row in range(0, n, step)[:_PARITY_SAMPLES]:
            q = np.asarray(seg.vectors[row])
            scores = (seg.vectors @ q) * seg.inv_norms / max(float(np.linalg.norm(q)), 1e-30)
            top = np.argpartition(-scores, k - 1)[:k] if k < n else np.arange(n)
            ours = {page_ids[i] for i in top}
            boundary = float(scores[top].min())
            try:
                theirs_rows = table.search(q.tolist()).distance_type("cosine").limit(k).to_list()
            except Exception as exc:
                raise VectorStoreUnreadableError(
                    f"the LanceDB store at {lance_dir} could not be searched to check the "
                    f"conversion ({type(exc).__name__}: {exc})"
                ) from exc
            theirs = {str(r["page_id"]) for r in theirs_rows}
            for page_id in ours ^ theirs:
                i = index_of.get(page_id)
                if i is None or abs(float(scores[i]) - boundary) > _TIE_TOLERANCE:
                    raise VectorStoreUnreadableError(
                        f"converting {lance_dir}: top-{k} for page {page_ids[row]!r} differs "
                        f"from LanceDB's ({sorted(ours ^ theirs)[:4]})"
                    )
    finally:
        # A traceback keeps this frame; neither name may keep the file mapped.
        seg = q = None
