"""One-time conversion of a LanceDB store into :class:`NumpyVectorStore` segments.

Runs the first time a :class:`~.numpy_store.NumpyVectorStore` opens beside a
``.repowise/lancedb`` table and finds no store of its own, under the store's
writer lock. No embedding call: the vectors are read as they are.

- A store of mock vectors (8 wide, every component non-negative) is dropped,
  not converted: those vectors carry no signal and nothing searches them.
- Before anything is committed the result is checked against the source: the
  row count (one row per page id, the last one winning as LanceDB's upsert
  did) and the top-10 for a sample of stored vectors, searched both ways.
- A store that cannot be read, or lancedb that cannot be imported, raises
  :class:`~.numpy_store.VectorStoreUnreadableError`, whose fix is
  ``repowise reindex``. Nothing is written, so the next open tries again.
- The LanceDB directory is never modified or removed here.

lancedb is imported only inside this module's function, so a converted repo
never loads it. Deliberate ceiling: the source table is read into memory in
one piece (about 600 MB at 100k rows); converting by fragment is the upgrade
if a store that size turns up.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .numpy_store import _SegmentMeta

logger = logging.getLogger(__name__)

#: The mock and keyless embedders' width.
_MOCK_DIM = 8
#: Stored vectors searched both ways before a conversion is committed.
_PARITY_SAMPLES = 8
_PARITY_K = 10
#: Scores this close to the 10th are ties, and either side may keep them.
_TIE_TOLERANCE = 1e-5


def convert_lancedb_store(
    lance_dir: Path, store_dir: Path
) -> tuple[list[str], list[_SegmentMeta], int | None, str]:
    """Write *lance_dir*'s table as one segment in *store_dir*.

    Returns ``(segment names, segment metas, width, source note)`` for the
    caller to commit in a manifest. An empty name list means nothing worth
    keeping (a mock store, or an empty table).
    """
    from .numpy_store import (
        LEGACY_TABLE_NAME,
        VectorStoreUnreadableError,
        _Row,
        _write_segment,
    )

    try:
        import lancedb  # type: ignore[import]
    except Exception as exc:
        raise VectorStoreUnreadableError(
            f"a LanceDB store at {lance_dir} needs converting, and lancedb could not be "
            f"imported ({type(exc).__name__}: {exc})"
        ) from exc

    try:
        db = lancedb.connect(str(lance_dir))
        table = db.open_table(LEGACY_TABLE_NAME)
        data = table.to_arrow()
    except Exception as exc:
        raise VectorStoreUnreadableError(
            f"the LanceDB store at {lance_dir} could not be read "
            f"({type(exc).__name__}: {exc})"
        ) from exc

    source_rows = data.num_rows
    dim = _vector_width(data)
    if source_rows == 0 or dim is None:
        logger.warning("vector_store_converted path=%s rows=0", lance_dir)
        return [], [], None, "lancedb (empty)"
    try:
        vectors = _vectors(data, dim)
        page_ids = [str(p) for p in data.column("page_id").to_pylist()]
        columns = {
            name: _strings(data, name)
            for name in ("title", "page_type", "target_path", "content_snippet")
        }
    except Exception as exc:
        raise VectorStoreUnreadableError(
            f"the LanceDB store at {lance_dir} has an unexpected shape "
            f"({type(exc).__name__}: {exc})"
        ) from exc

    if dim == _MOCK_DIM and bool((vectors >= 0).all()):
        # The mock and keyless embedders hash text into 8 non-negative
        # components. A real embedder configured to 8 dimensions has negative
        # components somewhere and is converted like any other.
        logger.warning("vector_store_mock_dropped path=%s rows=%d", lance_dir, source_rows)
        return [], [], None, "lancedb (mock vectors dropped)"

    last = {page_id: i for i, page_id in enumerate(page_ids)}
    keep = sorted(last.values())
    rows = [
        _Row(
            page_id=page_ids[i],
            vector=vectors[i],
            title=columns["title"][i],
            page_type=columns["page_type"][i],
            target_path=columns["target_path"][i],
            snippet=columns["content_snippet"][i],
        )
        for i in keep
    ]
    if len(keep) == source_rows:
        _check_parity(table, vectors[keep], [page_ids[i] for i in keep], lance_dir)
    else:
        # A page written twice keeps its stale row in LanceDB's search too, so
        # the two top-10s legitimately differ; the row count still holds.
        logger.warning(
            "vector_store_convert_duplicates path=%s rows=%d pages=%d",
            lance_dir,
            source_rows,
            len(keep),
        )

    name = "seg-00000001"
    meta = _write_segment(store_dir, name, rows, [], dim)
    if len(meta.page_ids) != len(last):
        raise VectorStoreUnreadableError(
            f"converting {lance_dir} wrote {len(meta.page_ids)} rows for {len(last)} pages"
        )
    logger.warning(
        "vector_store_converted path=%s rows=%d pages=%d dim=%d",
        lance_dir,
        source_rows,
        len(last),
        dim,
    )
    return [name], [meta], dim, "lancedb"


def _vector_width(data: Any) -> int | None:
    try:
        field = data.schema.field("vector")
    except KeyError:
        return None
    size = getattr(field.type, "list_size", None)
    return size if isinstance(size, int) and size > 0 else None


def _vectors(data: Any, dim: int) -> Any:
    import numpy as np

    column = data.column("vector").combine_chunks()
    flat = column.flatten().to_numpy(zero_copy_only=False)
    return np.ascontiguousarray(np.asarray(flat, dtype=np.float32).reshape(-1, dim))


def _strings(data: Any, name: str) -> list[str]:
    if name not in data.schema.names:
        return [""] * data.num_rows
    return [str(v) if v is not None else "" for v in data.column(name).to_pylist()]


def _check_parity(table: Any, vectors: Any, page_ids: list[str], lance_dir: Path) -> None:
    """Top-10 from LanceDB and from the converted matrix agree on a sample."""
    import numpy as np

    from .numpy_store import VectorStoreUnreadableError

    n = len(page_ids)
    if n == 0:
        return
    norms = np.linalg.norm(vectors, axis=1)
    inv = np.where(norms > 0, 1.0 / np.where(norms > 0, norms, 1.0), 0.0).astype(np.float32)
    k = min(_PARITY_K, n)
    step = max(1, n // _PARITY_SAMPLES)
    index_of = {page_id: i for i, page_id in enumerate(page_ids)}
    for row in range(0, n, step)[:_PARITY_SAMPLES]:
        q = vectors[row]
        scores = (vectors @ q) * inv / max(float(np.linalg.norm(q)), 1e-30)
        order = np.argsort(-scores, kind="stable")
        ours = {page_ids[i] for i in order[:k]}
        boundary = float(scores[order[k - 1]])
        try:
            theirs_rows = (
                table.search(q.tolist()).distance_type("cosine").limit(k).to_list()
            )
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
