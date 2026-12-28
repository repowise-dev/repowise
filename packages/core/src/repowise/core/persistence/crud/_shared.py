"""Shared internals for the ``crud`` package.

Holds the datetime parser, batch-size constant, the job-status whitelist, and
the generic keyed SELECT-once-then-INSERT/UPDATE loop
(:func:`_batch_upsert_keyed`) that the per-domain batch upserts delegate to.
Private to the package.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Coroutine, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cache
from typing import Any, TypeVar

from sqlalchemy import bindparam, delete, insert, inspect, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from repowise.core.persistence.batches import chunked
from repowise.core.persistence.models import _new_uuid, _now_utc

_T = TypeVar("_T")


def run_sync(read: Callable[[], Coroutine[Any, Any, _T]]) -> _T:
    """The result of *read*, for sync code that may itself run inside a loop.

    ``asyncio.run`` refuses to nest, so such a caller gets a loop on a worker thread.
    """
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(read())
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(read())).result()


_VALID_JOB_STATUSES = frozenset(
    {"pending", "running", "completed", "failed", "cancelled", "paused"}
)

_BATCH_SIZE = 500  # max rows per INSERT to stay under SQLite's parameter limit


def _finding_file_path(finding: Any) -> str | None:
    """Read ``file_path`` from a dataclass-like finding or a plain dict."""
    if isinstance(finding, dict):
        return finding.get("file_path")
    return getattr(finding, "file_path", None)


def _parse_dt(ts: str) -> datetime:
    """Parse an ISO-8601 UTC string to a timezone-aware datetime."""
    ts = ts.replace("Z", "+00:00")
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


_GATE_LOAD_CHUNK = 400  # keys per IN (...) reload — under SQLite's parameter limit

# Above this share of the table, reload the rows in one unfiltered SELECT rather
# than as chunked IN (...) lookups. Measured on a 21,696-row membership snapshot
# where 91% of the rows moved: 54 chunked lookups cost 1.64s against 1.10s for
# the single scan they replaced, so a gate that skips almost nothing was paying
# for the privilege.
_GATE_FULL_LOAD_FRACTION = 0.5


@dataclass(frozen=True)
class UpsertGate:
    """Declares how to tell "this item is already what the row says".

    Opt-in for the callers whose payload is a full recomputation of a wide
    table: the graph node / metric / membership snapshots rewrite every row
    every update, and on a steady-state update almost none of them moved.
    With a gate, :func:`_batch_upsert_keyed` reads the comparison columns as
    plain tuples first (no ORM hydration), and writes only the rows that
    actually differ, as plain UPDATE statements of the moved columns where
    enough rows share them (see :func:`_rewrite_gated_rows`).

    - *columns* are the comparison columns, keyed positionally; the key column
      is not one of them.
    - *item_values_fn* returns exactly the fields ``update_fn`` would write for
      that item, with the values it would write: a changed column is written from
      it, without ``update_fn``. A field it returns that is not in *columns*
      makes the item unconditionally "changed" and sends it through
      ``update_fn``: the gate can never suppress a write it cannot prove is
      redundant, so a payload that grows a field degrades to the ungated
      behaviour instead of silently dropping it.
    - *float_columns* are compared with ``float_atol`` absolute tolerance. See
      :func:`_moved_columns` for why that is not the same thing as sloppiness.
    - *prefetched* lets a caller that already scans the table for its own
      reasons hand the comparison data over, so the gate costs no extra read.
      Keys are the row keys; values are tuples ordered like *columns*. It must
      describe the table as the upsert will find it: supplying it is the one way
      to reach the gate without issuing a statement, so nothing autoflushes, and
      a map read before a pending change to the same table would skip exactly
      the rows that change was about. Build it from a SELECT in the same call,
      after any write the caller makes to that table, and exclude any key the
      caller then deletes.
    - *stamp* is written on every changed row and never compared, such as an
      ``updated_at`` that ``update_fn`` sets: an unchanged row keeps its own.
    """

    key_column: Any
    columns: tuple[str, ...]
    item_values_fn: Callable[[Any], dict[str, Any]]
    float_columns: frozenset[str] = field(default_factory=frozenset)
    float_atol: float = 0.0
    prefetched: dict[Any, tuple] | None = None
    stamp: dict[str, Any] = field(default_factory=dict)


def _moved_columns(
    gate: UpsertGate, index: dict[str, int], values: dict[str, Any], stored: tuple
) -> tuple[str, ...] | None:
    """The names in *values* that differ from *stored*, ``None`` when one is not compared.

    Float columns compare with an absolute tolerance because the centrality
    kernels are not bit-stable across processes: PageRank sums in graph
    iteration order, which the resolvers do not fix, so an unchanged repo
    re-persists every file node with a value that moved in the 17th decimal.
    Exact equality therefore skips almost nothing on the table where the
    skipping is worth the most.

    The tolerance does not accumulate. The comparison is always against the
    *stored* value, never against the previous run's fresh value, so a real drift
    that creeps by less than the tolerance per run still crosses it once the
    total distance from the stored number exceeds ``float_atol`` — at which
    point the column is written and the anchor resets. The stored value is
    therefore never further than ``float_atol`` from the truth.
    """
    moved: list[str] = []
    for name, new in values.items():
        pos = index.get(name)
        if pos is None:
            return None
        old = stored[pos]
        if old != new and not (name in gate.float_columns and _within(old, new, gate.float_atol)):
            moved.append(name)
    return tuple(sorted(moved))


def _within(old: Any, new: Any, atol: float) -> bool:
    try:
        return abs(float(old) - float(new)) <= atol
    except (TypeError, ValueError):
        return False


async def _batch_upsert_keyed(
    session: AsyncSession,
    model: type[Any],
    items: Iterable[Any],
    *,
    prefilter: tuple[Any, ...],
    item_key_fn: Callable[[Any], Any],
    row_key_fn: Callable[[Any], Any],
    update_fn: Callable[[Any, Any], None],
    insert_fn: Callable[[Any], dict[str, Any]],
    batch_size: int | None = None,
    gate: UpsertGate | None = None,
) -> None:
    """Generic batch upsert with ONE existence query for the whole batch.

    The previous generic loop issued a SELECT round-trip per item; on bulk writes
    (graph nodes/edges, symbols, git metadata) that is 10k-30k SELECTs per
    persist and dominated the whole persist step (measured: 9.3s for a
    13k-node ``persist_graph_nodes``). Here all candidate rows matching
    *prefilter* (typically ``repository_id == X``) are fetched once and
    matched in memory: ``item_key_fn(item)`` must equal ``row_key_fn(row)``
    exactly when the legacy ``key_fn`` filter would have found that row.

    Within-batch duplicate keys keep the legacy outcome: the first item
    inserts, later ones update the not-yet-inserted row (the per-item SELECT
    used to see the autoflushed insert), or the reloaded row once that insert
    has been written.

    *insert_fn* returns the new row's column values by attribute name,
    primary key included, exactly as they would be passed to ``model(...)``.

    *gate*, when given, skips items whose stored row already matches (see
    :class:`UpsertGate`) and writes the changed ones without hydrating them.
    It is disabled for a batch with duplicate keys, where "already matches"
    would have to reason about the whole run of items sharing that key.
    """
    materialized = list(items)
    if not materialized:
        await session.flush()
        return

    gated_keys: list[Any] | None = None
    stored_count = 0
    if gate is not None:
        keys = [item_key_fn(item) for item in materialized]
        if len(set(keys)) == len(keys):
            index = {name: pos for pos, name in enumerate(gate.columns)}
            if gate.prefetched is not None:
                stored = gate.prefetched
            else:
                stored_rows = (
                    await session.execute(
                        select(gate.key_column, *[getattr(model, c) for c in gate.columns]).where(
                            *prefilter
                        )
                    )
                ).all()
                stored = {row[0]: row[1:] for row in stored_rows}
            stored_count = len(stored)
            materialized, gated_keys, rewrites = _sort_gated_items(
                gate, index, materialized, keys, stored
            )
            if rewrites:
                await _rewrite_gated_rows(session, model, prefilter, gate, rewrites)
            if not materialized:
                await session.flush()
                return

    existing_rows: list[Any] = []
    if gated_keys is None or len(gated_keys) >= stored_count * _GATE_FULL_LOAD_FRACTION:
        existing_rows = list(
            (await session.execute(select(model).where(*prefilter))).scalars().all()
        )
    else:
        # Only the rows this batch will actually write. Hydrating the whole
        # table as ORM objects is the other half of the cost the gate removes.
        for i in range(0, len(gated_keys), _GATE_LOAD_CHUNK):
            chunk_keys = gated_keys[i : i + _GATE_LOAD_CHUNK]
            existing_rows.extend(
                (
                    await session.execute(
                        select(model).where(*prefilter, gate.key_column.in_(chunk_keys))  # type: ignore[union-attr]
                    )
                )
                .scalars()
                .all()
            )
    by_key: dict[Any, Any] = {row_key_fn(row): row for row in existing_rows}
    mapper = inspect(model)

    # Rows this call inserted, by key -> primary key. Only the key is kept:
    # holding every inserted row until the end pinned the whole table in memory
    # at once (1.8M graph edges took ~5 GiB). A later duplicate key reloads its
    # row through session.get instead.
    flushed: dict[Any, tuple] = {}
    pk_keys = [prop.key for prop in mapper.column_attrs if prop.columns[0].primary_key]
    size = batch_size or _BATCH_SIZE
    for start in range(0, len(materialized), size):
        # New rows go out as one executemany INSERT of plain column values, never
        # as ORM objects: building them and the unit of work's per-object state,
        # identity map and flush bookkeeping cost more than the SQL itself.
        pending: dict[Any, dict[str, Any]] = {}
        for item in materialized[start : start + size]:
            key = item_key_fn(item)
            existing = by_key.get(key)
            if existing is None and key in flushed:
                existing = await session.get(model, flushed[key])
            if existing is not None:
                update_fn(existing, item)
            elif key in pending:
                # Same key twice in one chunk: replay the update on a transient
                # copy, as it used to land on the still-pending insert.
                obj = model(**pending[key])
                update_fn(obj, item)
                pending[key] = _column_values(
                    model, {k: v for k, v in vars(obj).items() if not k.startswith("_sa_")}
                )
            else:
                pending[key] = _column_values(model, insert_fn(item))
        if pending:
            await session.execute(
                insert(model).execution_options(render_nulls=True), list(pending.values())
            )
            for key, values in pending.items():
                flushed[key] = tuple(values[k] for k in pk_keys)
        await session.flush()


# A changed row: its key, the columns that moved, every value it then holds.
_Rewrite = tuple[Any, tuple[str, ...], dict[str, Any]]

# Rows that must share a set of moved columns before it gets its own statement.
_SHARED_SET_ROWS = 50


def _sort_gated_items(
    gate: UpsertGate,
    index: dict[str, int],
    items: list[Any],
    keys: list[Any],
    stored: dict[Any, tuple],
) -> tuple[list[Any], list[Any], list[_Rewrite]]:
    """Split items into those for the ORM path, their stored keys, and rewrites.

    Unchanged items are dropped. A changed item whose fields the gate fully
    compares is a rewrite; a new or partly comparable one stays.
    """
    surviving: list[Any] = []
    gated_keys: list[Any] = []
    rewrites: list[_Rewrite] = []
    for item, key in zip(items, keys, strict=True):
        current = stored.get(key)
        if current is None:
            surviving.append(item)  # new row — nothing to compare against
            continue
        values = gate.item_values_fn(item)
        moved = _moved_columns(gate, index, values, current)
        if moved is None:
            surviving.append(item)
            gated_keys.append(key)
        elif moved:
            # An unmoved float keeps its stored value, whichever statement writes the row.
            kept = {name: current[index[name]] for name in values if name not in moved}
            rewrites.append((key, moved, {**values, **kept, **gate.stamp}))
    return surviving, gated_keys, rewrites


async def _rewrite_gated_rows(
    session: AsyncSession,
    model: type[Any],
    prefilter: tuple[Any, ...],
    gate: UpsertGate,
    rewrites: list[_Rewrite],
) -> None:
    """Write the rows the gate found changed as executemany UPDATEs.

    A gate's ``item_values_fn`` is exactly what ``update_fn`` would set, so
    these rows need no ORM object. Hydrating and flushing them one by one
    issued an UPDATE per row with its own column set (the unit of work cannot
    batch rows whose changed columns differ): ~0.4 ms each, 5-10 s on a
    structural change that renumbers or renormalises most of a large graph.
    Rows that moved the same columns set only those: SQLite rewrites every
    index that holds a column the statement names, moved or not. A set of
    columns few rows share is not worth its own statement, so those rows set
    every field together.
    """
    # Pending ORM changes land first, so the statements below have the last word.
    await session.flush()
    table = model.__table__
    mapper = inspect(model)
    key_column = gate.key_column.property.columns[0]
    groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    shared = Counter(moved for _, moved, _ in rewrites)
    for key, moved, values in rewrites:
        if shared[moved] >= _SHARED_SET_ROWS:
            values = {name: values[name] for name in (*moved, *gate.stamp)}
        params = {"_gate_key": key}
        params.update({f"_gate_{name}": value for name, value in values.items()})
        groups.setdefault(tuple(sorted(values)), []).append(params)
    for names, params in groups.items():
        stmt = (
            update(table)
            .where(*prefilter, key_column == bindparam("_gate_key"))
            .values({mapper.attrs[name].columns[0]: bindparam(f"_gate_{name}") for name in names})
        )
        for start in range(0, len(params), _BATCH_SIZE):
            await session.execute(stmt, params[start : start + _BATCH_SIZE])
    now_stored = {key: values for key, _, values in rewrites}
    await _refresh_held_rows(session, model, prefilter, gate, now_stored)


async def _refresh_held_rows(
    session: AsyncSession,
    model: type[Any],
    prefilter: tuple[Any, ...],
    gate: UpsertGate,
    written: dict[Any, dict[str, Any]],
) -> None:
    """Put the written values on rows the session already holds.

    The statements bypass the identity map, and the ORM path this replaces
    left held rows carrying the new values. Expiring them instead would make
    the next attribute read a lazy load, which an async session cannot do.
    Only rows the prefilter selects are touched: another repository may hold
    the same key.
    """
    key_attr = gate.key_column.key
    held: dict[tuple, Any] = {}
    for obj in list(session.sync_session.identity_map.values()):
        if not isinstance(obj, model):
            continue
        state = inspect(obj)
        if state.dict.get(key_attr) in written and state.identity is not None:
            held[state.identity] = obj
    if not held:
        return
    mapper = inspect(model)
    keys = list({inspect(obj).dict[key_attr] for obj in held.values()})
    for start in range(0, len(keys), _GATE_LOAD_CHUNK):
        rows = await session.execute(
            select(*mapper.primary_key).where(
                *prefilter, gate.key_column.in_(keys[start : start + _GATE_LOAD_CHUNK])
            )
        )
        for row in rows:
            obj = held.get(tuple(row))
            if obj is None:
                continue
            for name, value in written[inspect(obj).dict[key_attr]].items():
                set_committed_value(obj, name, value)


@cache
def _insert_columns(model: type[Any]) -> tuple[tuple[str, Any, bool], ...]:
    """Per mapped column: attribute key, Python default, and whether only the
    database can fill it (a server default, or the key it counts up)."""
    counted = model.__table__.autoincrement_column
    return tuple(
        (
            prop.key,
            column.default,
            column.default is None and (column.server_default is not None or column is counted),
        )
        for prop in inspect(model).column_attrs
        for column in prop.columns[:1]
    )


def _column_values(model: type[Any], values: dict[str, Any]) -> dict[str, Any]:
    """The INSERT parameters a flush of ``model(**values)`` would send.

    A flush gives a column left unset or None its default, so that is resolved
    here too. Every row of a model then carries the same keys, which is what
    lets the bulk INSERT go out as one executemany (rows with differing keys
    are split into separate statements). The INSERT renders the remaining
    Nones as NULL, the value a flush writes for a column without a default.
    """
    row: dict[str, Any] = {}
    used = 0
    for key, default, server_only in _insert_columns(model):
        if key in values:
            used += 1
        value = values.get(key)
        if value is None:
            if server_only:
                continue  # left to the database, as a flush would
            if default is not None:
                value = default.arg if default.is_scalar else default.arg(None)
        row[key] = value
    if used != len(values):
        unknown = sorted(set(values) - {c[0] for c in _insert_columns(model)})
        raise TypeError(f"{unknown!r} are not columns of {model.__name__}")
    return row


async def _bulk_insert(session: AsyncSession, model: type[Any], rows: list[dict[str, Any]]) -> None:
    """INSERT *rows*, one statement per batch, as a flush of the same values would store them.

    Left to itself the ORM drops every None from its row, and the batch splits
    into another statement wherever the next row has other Nones. A column only
    the database has a default for still splits it, so a caller names its value.
    """
    stmt = insert(model).execution_options(render_nulls=True)
    for start in range(0, len(rows), _BATCH_SIZE):
        batch = [_column_values(model, row) for row in rows[start : start + _BATCH_SIZE]]
        await session.execute(stmt, batch)


async def _batch_delete_in(
    session: AsyncSession,
    model: Any,
    column: Any,
    values: Iterable[str],
    *,
    prefilter: tuple = (),
) -> int:
    """Delete rows whose *column* is in *values*, chunked past SQLite's limit.

    Returns how many were removed.
    """
    removed = 0
    for chunk in chunked(list(dict.fromkeys(values))):
        result = await session.execute(delete(model).where(*prefilter, column.in_(chunk)))
        removed += int(result.rowcount or 0)
    await session.flush()
    return removed


def _row_updater(*natural_key: str) -> Callable[[Any, dict], None]:
    """Build the ``update_fn`` for a table whose rows come in as plain dicts.

    Copies every column the model actually has, never the surrogate id, the
    repository, or *natural_key* — reassigning the key an upsert matched on
    would silently retarget the row.
    """
    held = {"id", "repository_id", *natural_key}

    def update(existing: Any, row: dict) -> None:
        for key, val in row.items():
            if key not in held and hasattr(existing, key):
                setattr(existing, key, val)
        existing.updated_at = _now_utc()

    return update


def _row_inserter(model: type[Any], repository_id: str) -> Callable[[dict], dict]:
    """Build the matching ``insert_fn``: the same columns, on a fresh row."""

    def insert(row: dict) -> dict:
        return {
            "id": _new_uuid(),
            "repository_id": repository_id,
            **{
                k: v
                for k, v in row.items()
                if k not in ("id", "repository_id") and hasattr(model, k)
            },
        }

    return insert
