"""Turn cumulative ``pg_stat_statements`` counters into one window of statements.

``pg_stat_statements`` counts since its last reset, so two reads a day apart
say what ran in that day only as their difference. Each sync keeps the
counters it read in the source's cursor and stores the difference from the
previous sync's counters, so every run after the first covers a real window
(the previous read to this one). The first sync has nothing to subtract: it
stores the counters as they are, a baseline over the time since their last
reset, and says so.

The cursor holds statement ids and numbers only (never statement text, the
host name or a credential), compressed, so a host can keep it as it keeps any
cursor.
"""

from __future__ import annotations

import base64
import json
import zlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from repowise.core.evidence.format_v1 import masked_statement

#: Marks a cursor this module wrote; another prefix reads as no cursor.
_PREFIX = "pgss1:"
#: Far above any real cursor (5,000 statements is about 300 KB): a corrupt one
#: past it reads as no cursor instead of filling memory.
_MAX_CURSOR_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class Statement:
    """One ``pg_stat_statements`` row, counters as read (cumulative)."""

    #: ``userid:queryid``: unique once the read is narrowed to one database
    #: and top-level statements.
    key: str
    queryid: int
    calls: int
    total_ms: float
    rows: int | None
    query: str | None
    #: When this row's counters started (PostgreSQL 17); None before that.
    since: datetime | None = None


@dataclass(frozen=True)
class Snapshot:
    """One read of the counters."""

    #: The database server's clock when it was read.
    at: datetime
    #: A digest naming the database read; a cursor from another one is not subtracted.
    database: str
    #: When the counters were last reset as a whole (PostgreSQL 14); None before that.
    reset: datetime | None
    statements: tuple[Statement, ...]
    #: Times statements were dropped to make room since the reset (PostgreSQL 14).
    dealloc: int | None = None


@dataclass(frozen=True)
class Previous:
    """What the last stored sync read, from its cursor."""

    at: datetime
    database: str
    counters: Mapping[str, tuple[int, float, int | None]]
    dealloc: int | None = None


@dataclass(frozen=True)
class Window:
    """The statements to store, the window they cover and what to tell the user."""

    entries: list[dict[str, Any]]
    start: datetime | None
    end: datetime
    note: str | None


class NotDueError(Exception):
    """The window since the last sync is shorter than the minimum; its message says when."""

    def __init__(self, message: str, due: datetime) -> None:
        super().__init__(message)
        #: When the window reaches the minimum.
        self.due = due


def fingerprint(queryid: int) -> str:
    """``queryid`` as 16 hex digits (two's complement), as ``evidence add`` names it."""
    return f"{queryid & 0xFFFFFFFFFFFFFFFF:016x}"


def encode_cursor(snapshot: Snapshot) -> str:
    """*snapshot*'s counters as a cursor: ids and numbers only."""
    counters = {s.key: [s.calls, round(s.total_ms, 3), s.rows] for s in snapshot.statements}
    raw = json.dumps(
        {
            "at": snapshot.at.isoformat(),
            "db": snapshot.database,
            "c": counters,
            "d": snapshot.dealloc,
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return _PREFIX + base64.urlsafe_b64encode(zlib.compress(raw, 9)).decode("ascii")


def decode_cursor(cursor: str | None) -> Previous | None:
    """The previous read from *cursor*; None for no cursor or one this module cannot read."""
    if not cursor or not cursor.startswith(_PREFIX):
        return None
    try:
        packed = base64.urlsafe_b64decode(cursor[len(_PREFIX) :])
        inflate = zlib.decompressobj()
        raw = inflate.decompress(packed, _MAX_CURSOR_BYTES)
        if inflate.unconsumed_tail:
            return None
        doc = json.loads(raw)
        at = datetime.fromisoformat(doc["at"])
        if at.tzinfo is None:
            return None
        counters = {
            str(k): (int(v[0]), float(v[1]), None if v[2] is None else int(v[2]))
            for k, v in doc["c"].items()
        }
        dealloc = doc.get("d")
        return Previous(
            at=at,
            database=str(doc["db"]),
            counters=counters,
            dealloc=None if dealloc is None else int(dealloc),
        )
    except Exception:
        # Any cursor this module cannot read is a first sync: a fresh baseline,
        # never a wrong difference, and never a sync that fails every time.
        return None


def _when(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def build_window(snapshot: Snapshot, previous: Previous | None, min_hours: float) -> Window:
    """The statements that ran since *previous* (or since the reset, on a first sync).

    Raises :class:`NotDueError` when *previous* is younger than *min_hours*, so the
    cursor stays put and the next sync stores the longer window.
    """
    if previous is None or previous.database != snapshot.database:
        start = snapshot.reset or _earliest(s.since for s in snapshot.statements)
        since = f"their last reset at {_when(start)}" if start else "their last reset"
        note = (
            f"First sync, so this run is the baseline: the counters since {since}. "
            "Each later sync stores the window since the one before."
        )
        return Window(_entries(snapshot.statements, None), start, snapshot.at, note)
    if snapshot.reset is not None and snapshot.reset > previous.at:
        # Reset between the two reads: nothing to subtract, the counters start there.
        _check_due(snapshot.at, snapshot.reset, min_hours, "the counters' reset")
        note = f"The counters were reset at {_when(snapshot.reset)}, so this window starts there."
        return Window(_entries(snapshot.statements, None), snapshot.reset, snapshot.at, note)
    _check_due(snapshot.at, previous.at, min_hours, "the last sync")
    return Window(
        _entries(snapshot.statements, previous),
        previous.at,
        snapshot.at,
        _dropped(snapshot, previous),
    )


def _check_due(at: datetime, start: datetime, min_hours: float, what: str) -> None:
    """Raise :class:`NotDueError` when the window from *start* to *at* is too short."""
    if at - start < timedelta(hours=min_hours):
        due = start + timedelta(hours=min_hours)
        raise NotDueError(
            f"the window since {what} ({_when(start)}) is shorter than "
            f"{min_hours:g} hours; the next sync after {_when(due)} stores it",
            due,
        )


def _dropped(snapshot: Snapshot, previous: Previous) -> str | None:
    """A note when statements were dropped to make room inside the window."""
    if snapshot.dealloc is None or previous.dealloc is None:
        return None
    dropped = snapshot.dealloc - previous.dealloc
    if dropped <= 0:
        return None
    return (
        f"pg_stat_statements dropped statements {dropped} times in this window to make room, "
        "so some counts are low; raise pg_stat_statements.max."
    )


def _earliest(values: Iterable[datetime | None]) -> datetime | None:
    known = [v for v in values if v is not None]
    return min(known) if known else None


def _delta(s: Statement, previous: Previous | None) -> tuple[int, float, int | None]:
    """*s*'s counters since *previous*: all of them when it is new there or was reset."""
    before = previous.counters.get(s.key) if previous is not None else None
    restarted = s.since is not None and previous is not None and s.since > previous.at
    if before is None or restarted or s.calls < before[0]:
        # New since the last read, or evicted and counted again: every count is in the window.
        return s.calls, s.total_ms, s.rows
    calls0, total0, rows0 = before
    rows = None if s.rows is None or rows0 is None else max(s.rows - rows0, 0)
    return s.calls - calls0, max(s.total_ms - total0, 0.0), rows


def _entries(statements: Iterable[Statement], previous: Previous | None) -> list[dict[str, Any]]:
    """One ``statement_stats`` entry per statement id that ran, roles added together."""
    totals: dict[str, dict[str, Any]] = {}
    for s in statements:
        calls, total_ms, rows = _delta(s, previous)
        if calls <= 0:
            continue
        fp = fingerprint(s.queryid)
        entry = totals.setdefault(
            fp, {"statement_fp": fp, "calls": 0, "total_ms": 0.0, "rows": None, "query": None}
        )
        entry["calls"] += calls
        entry["total_ms"] += total_ms
        if rows is not None:
            entry["rows"] = (entry["rows"] or 0) + rows
        if entry["query"] is None and s.query:
            # The core reader's own masking, on the whole text: the statement
            # join reads past the stored cut, and no value leaves this process.
            entry["query"] = masked_statement(s.query)
    for entry in totals.values():
        entry["total_ms"] = round(entry["total_ms"], 3)
        entry["mean_ms"] = round(entry["total_ms"] / entry["calls"], 3)
    return [
        {k: v for k, v in e.items() if v is not None}
        for e in sorted(totals.values(), key=lambda e: e["statement_fp"])
    ]
