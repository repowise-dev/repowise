"""Finding statuses a host supplies in place of the store's own.

A host that serves the tools over a published store can keep triage
(dismissed, resolved, accepted, ...) somewhere else. Inside
:func:`status_overlay` every read of the store sees those statuses: each
connection the block opens gets a TEMP view per overlaid table, named like the
table, whose ``status`` is the host's when the host names the row and the
stored one otherwise. SQLite resolves an unqualified name in ``temp`` before
``main``, so every read (ORM and text) judges the host's status without a
change to the read and without writing the store.

The overlay also counts as a write to those tables wherever a stored triage
write would be seen: a stored read view that reads them is a miss
(``read_snapshots``) and the Fix-first cache keys on it
(:func:`overlay_stamp`). Outside a block nothing changes.

A host's decision log (``crud.host_authority``) lays ``decision_records``
statuses the same way, through :func:`decision_status_overlay`: its own
ContextVar, so a finding overlay set inside or around it keeps both.

Ceilings: a shadowed table reads through a view, so its ``status`` indexes go
unused while the overlay is on; and only SQLite engines (``create_engine``,
which ``open_store`` uses) lay it, so a Postgres store serves its stored
statuses under one. Writes to a shadowed table fail, so the overlay is for
reads only. It assumes a connection per checkout (``NullPool``, what file
stores use): on a ``StaticPool`` engine every task shares one connection, so
concurrent blocks with different overlays would see each other's views.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

__all__ = [
    "STATUS_KEYS",
    "FindingStatusOverlay",
    "current_overlay",
    "decision_status_overlay",
    "overlaid_tables",
    "overlay_stamp",
    "status_overlay",
]

#: The tables a host may overlay, each with the column its keys name: the
#: store row's ``id`` for dead code and health findings, the public ids for
#: refactoring opportunities and plans.
STATUS_KEYS: dict[str, str] = {
    "dead_code_findings": "id",
    "health_findings": "id",
    "refactoring_opportunities": "opportunity_id",
    "refactoring_suggestions": "public_id",
}

#: Every table a view can shadow: the host-facing ones, plus the decision
#: records a host's decision log projects (:func:`decision_status_overlay`).
_VIEW_KEYS: dict[str, str] = {**STATUS_KEYS, "decision_records": "id"}

#: ``{table: {key: status}}``.
FindingStatusOverlay = Mapping[str, Mapping[str, str]]

# The frozen overlay: ``((table, ((key, status), ...)), ...)``, sorted, or None.
_Frozen = tuple[tuple[str, tuple[tuple[str, str], ...]], ...]
_overlay: ContextVar[_Frozen | None] = ContextVar("repowise_finding_status", default=None)
_decision_rows: ContextVar[tuple[tuple[str, str], ...] | None] = ContextVar(
    "repowise_decision_status", default=None
)

# ``ConnectionRecord.info`` entry: the frozen overlay this connection's views hold.
_INSTALLED = "repowise_finding_status"


def _freeze(overlay: FindingStatusOverlay | None) -> _Frozen | None:
    if not overlay:
        return None
    frozen = []
    for table, statuses in overlay.items():
        if table not in STATUS_KEYS:
            raise ValueError(
                f"no finding status overlay for {table!r}; tables: {', '.join(sorted(STATUS_KEYS))}"
            )
        # Through a dict, so keys equal as text (``1`` and ``"1"``) keep one row.
        rows = tuple(sorted({str(key): str(status) for key, status in statuses.items()}.items()))
        if rows:
            frozen.append((table, rows))
    return tuple(sorted(frozen)) or None


@contextmanager
def status_overlay(overlay: FindingStatusOverlay | None) -> Iterator[None]:
    """Read *overlay*'s statuses in place of the stored ones inside the block.

    Keys are the column :data:`STATUS_KEYS` names per table. A table or row the
    overlay leaves out reads its stored status; ``None`` or an empty overlay
    reads every stored status. Raises ``ValueError`` for a table not in
    :data:`STATUS_KEYS`. Takes effect on connections opened inside the block.
    """
    token = _overlay.set(_freeze(overlay))
    try:
        yield
    finally:
        _overlay.reset(token)


@contextmanager
def decision_status_overlay(statuses: Mapping[str, str] | None) -> Iterator[None]:
    """Read *statuses* (``{decision id: status}``) as ``decision_records.status``
    inside the block, beside any finding overlay; ``None`` or empty reads the
    stored ones."""
    rows = tuple(sorted((str(k), str(v)) for k, v in (statuses or {}).items())) or None
    token = _decision_rows.set(rows)
    try:
        yield
    finally:
        _decision_rows.reset(token)


def _effective() -> _Frozen | None:
    """The finding overlay with the decision statuses laid beside it."""
    frozen, rows = _overlay.get(), _decision_rows.get()
    if rows is None:
        return frozen
    return tuple(sorted([*(frozen or ()), ("decision_records", rows)]))


def current_overlay() -> _Frozen | None:
    """The overlay in force, frozen, or ``None``."""
    return _effective()


def overlaid_tables() -> frozenset[str]:
    """The tables the overlay in force names; empty outside one."""
    frozen = _effective()
    return frozenset(table for table, _rows in frozen) if frozen else frozenset()


def overlay_stamp() -> tuple[Any, ...]:
    """A cache-key part that tells overlays apart; ``()`` outside one."""
    frozen = _effective()
    return () if frozen is None else (frozen,)


def _shadow(table: str) -> str:
    return f"repowise_status_{table}"


def _drop(cursor: Any, frozen: _Frozen) -> None:
    for table, _rows in frozen:
        cursor.execute(f"DROP VIEW IF EXISTS temp.{table}")
        cursor.execute(f"DROP TABLE IF EXISTS temp.{_shadow(table)}")


def _create(cursor: Any, frozen: _Frozen) -> None:
    for table, rows in frozen:
        cursor.execute(f"PRAGMA main.table_info({table})")
        columns = [row[1] for row in cursor.fetchall()]
        if "status" not in columns:
            continue  # a store without the table holds no rows to judge
        shadow = _shadow(table)
        cursor.execute(f"CREATE TEMP TABLE {shadow} (key TEXT PRIMARY KEY, status TEXT NOT NULL)")
        cursor.executemany(f"INSERT INTO temp.{shadow} VALUES (?, ?)", list(rows))
        select = ", ".join(
            "COALESCE(o.status, t.status) AS status" if c == "status" else f't."{c}"'
            for c in columns
        )
        cursor.execute(
            f"CREATE TEMP VIEW {table} AS SELECT {select} FROM main.{table} AS t "
            f"LEFT JOIN temp.{shadow} AS o ON o.key = t.{_VIEW_KEYS[table]}"
        )


def apply_on_checkout(dbapi_connection: Any, record: Any, _proxy: Any) -> None:
    """Pool ``checkout`` listener for a SQLite engine: lay the overlay in force
    over this connection, or lift one an earlier checkout laid."""
    want = _effective()
    have = record.info.get(_INSTALLED)
    if want == have:
        return
    cursor = dbapi_connection.cursor()
    try:
        if have is not None:
            _drop(cursor, have)
        if want is not None:
            _create(cursor, want)
        # The inserts opened a transaction; the reads that follow must not
        # share it, or the pool's rollback on checkin takes the rows away.
        dbapi_connection.commit()
    finally:
        cursor.close()
    record.info[_INSTALLED] = want
