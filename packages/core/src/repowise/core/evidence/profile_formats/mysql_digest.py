"""A MySQL ``performance_schema.events_statements_summary_by_digest`` export: statement statistics.

One SELECT, run with ``mysql --batch`` against the production database by whoever
may read it, gives a tab-separated file ``repowise evidence add`` reads with no
connector::

    mysql --batch -e "SELECT NOW() AS captured_at, SCHEMA_NAME, DIGEST, DIGEST_TEXT,
      COUNT_STAR, SUM_TIMER_WAIT, SUM_ROWS_SENT, FIRST_SEEN
      FROM performance_schema.events_statements_summary_by_digest" > statements.tsv

The first line is the tab-separated header; every other line is one statement
digest row. Read by lower-case column name, so any column order and any extra
column works: ``digest``, ``count_star`` and ``sum_timer_wait`` are required;
``digest_text``, ``sum_rows_sent``, ``first_seen`` and ``captured_at`` are read
when present. ``schema_name`` is a MySQL database, not a schema, so it is never
passed into statement text or ``shape.schema``.

``sum_timer_wait`` is in picoseconds and converted to milliseconds. ``digest``
is the statement id (truncated to 32 hex digits when MySQL 8 emits a 64-digit
SHA-256 digest). A ``NULL`` (or empty) digest row is the overflow bucket and is
counted under ``skipped["null_digest"]`` instead of stored.
"""

from __future__ import annotations

import csv
import io
import math
import re
from datetime import datetime
from typing import Any

from ..format_v1 import EVIDENCE_FORMAT, EvidenceFormatError

_PICO_PER_MS = 1_000_000_000.0
_DIGEST_HEX_RE = re.compile(r"[0-9a-f]{8,64}")
_HINT = (
    'export it with mysql --batch -e "SELECT NOW() AS captured_at, SCHEMA_NAME, '
    "DIGEST, DIGEST_TEXT, COUNT_STAR, SUM_TIMER_WAIT, SUM_ROWS_SENT, FIRST_SEEN "
    'FROM performance_schema.events_statements_summary_by_digest"'
)


def _header(head: bytes) -> list[str] | None:
    line = head.lstrip(b"\xef\xbb\xbf").split(b"\n", 1)[0].rstrip(b"\r")
    if b"\t" not in line:
        return None
    try:
        text = line.decode("ascii")
    except UnicodeDecodeError:
        return None
    return [name.strip().lower() for name in text.split("\t")]


def _claims(columns: list[str]) -> bool:
    names = set(columns)
    return "digest" in names and "count_star" in names and "sum_timer_wait" in names


def sniff(head: bytes) -> bool:
    columns = _header(head)
    return columns is not None and _claims(columns)


def _is_null(value: str | None) -> bool:
    return value is None or not value.strip() or value.strip().upper() == "NULL"


def _number(value: str | None) -> float | None:
    if _is_null(value):
        return None
    assert value is not None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _fingerprint(row: dict[str, str]) -> str | None:
    raw = row.get("digest")
    if _is_null(raw):
        return None
    assert raw is not None
    digest = raw.strip().lower()
    if not _DIGEST_HEX_RE.fullmatch(digest):
        return None
    return digest[:32]


def _instant(value: str | None) -> str | None:
    """An ISO 8601 timestamp with an explicit timezone offset; None otherwise."""
    if _is_null(value):
        return None
    assert value is not None
    text = value.strip().replace(" ", "T", 1)
    if len(text) > 3 and text[-3] in "+-" and text[-2:].isdigit():
        text += ":00"
    try:
        at = datetime.fromisoformat(text)
    except ValueError:
        return None
    return at.isoformat() if at.tzinfo is not None else None


def _reader(data: bytes) -> csv.DictReader[str]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = None
    first = text.split("\n", 1)[0].rstrip("\r") if text is not None else ""
    if text is None or "\t" not in first:
        raise EvidenceFormatError(
            "the file is not a mysql performance_schema digest TSV: its header needs "
            "DIGEST, COUNT_STAR and SUM_TIMER_WAIT",
            _HINT,
        )
    reader = csv.DictReader(io.StringIO(text), delimiter="\t", quoting=csv.QUOTE_NONE)
    columns = [name.strip().lower() for name in (reader.fieldnames or [])]
    if not _claims(columns):
        raise EvidenceFormatError(
            "the file is not a mysql performance_schema digest TSV: its header needs "
            "DIGEST, COUNT_STAR and SUM_TIMER_WAIT",
            _HINT,
        )
    reader.fieldnames = columns
    return reader


def _readable_query(row: dict[str, str]) -> str | None:
    query = row.get("digest_text")
    return None if _is_null(query) else query


def _add_row(totals: dict[str, dict[str, Any]], row: dict[str, str]) -> str | None:
    """Fold *row* into its digest entry; return a skip reason when skipped."""
    if _is_null(row.get("digest")):
        return "null_digest"
    fp = _fingerprint(row)
    calls = _number(row.get("count_star"))
    if fp is None or calls is None or calls != int(calls) or calls < 0:
        return "unreadable_row"
    entry = totals.setdefault(
        fp,
        {
            "statement_fp": fp,
            "query": None,
            "calls": 0,
            "total_ms": None,
            "rows": None,
            "_rows_complete": True,
            "_timed_calls": 0,
        },
    )
    entry["calls"] += int(calls)
    if entry["query"] is None:
        entry["query"] = _readable_query(row)
    timer_wait = _number(row.get("sum_timer_wait"))
    if timer_wait is not None and timer_wait >= 0:
        entry["total_ms"] = (entry["total_ms"] or 0.0) + (timer_wait / _PICO_PER_MS)
        entry["_timed_calls"] += int(calls)
    rows = _number(row.get("sum_rows_sent"))
    if rows is not None and rows == int(rows) and rows >= 0:
        entry["rows"] = (entry["rows"] or 0) + int(rows)
    else:
        entry["_rows_complete"] = False
    return None


def _finished(entry: dict[str, Any], *, force_incomplete_rows: bool = False) -> dict[str, Any]:
    timed = entry.pop("_timed_calls")
    if not entry.pop("_rows_complete") or force_incomplete_rows:
        entry["rows"] = None
    total = entry["total_ms"]
    entry["mean_ms"] = total / timed if total is not None and timed else None
    return entry


def _window(starts: list[str], ends: list[str]) -> dict[str, Any] | None:
    start = min(starts, key=datetime.fromisoformat) if starts else None
    end = max(ends, key=datetime.fromisoformat) if ends else None
    if start and end and datetime.fromisoformat(start) > datetime.fromisoformat(end):
        return None
    return {"start": start, "end": end} if start or end else None


def to_v1(data: bytes) -> dict[str, Any]:
    """The whole export as a v1 ``statement_stats`` document."""
    totals: dict[str, dict[str, Any]] = {}
    incomplete_fps: set[str] = set()
    skipped: dict[str, int] = {}
    starts: list[str] = []
    ends: list[str] = []
    try:
        for row in _reader(data):
            reason = _add_row(totals, row)
            if reason is not None:
                skipped[reason] = skipped.get(reason, 0) + 1
                if reason == "unreadable_row" and (fp := _fingerprint(row)) is not None:
                    incomplete_fps.add(fp)
                continue
            if since := _instant(row.get("first_seen")):
                starts.append(since)
            if captured := _instant(row.get("captured_at")):
                ends.append(captured)
    except csv.Error as exc:
        raise EvidenceFormatError(
            f"the mysql digest TSV cannot be read: {exc}",
            _HINT,
        ) from None
    document: dict[str, Any] = {
        "format": EVIDENCE_FORMAT,
        "kind": "statement_stats",
        "tool": {"name": "mysql_digest"},
        "statements": [
            _finished(entry, force_incomplete_rows=entry["statement_fp"] in incomplete_fps)
            for entry in totals.values()
        ],
    }
    if skipped:
        document["skipped"] = skipped
    if (window := _window(starts, ends)) is not None:
        document["window"] = window
    return document


__all__ = ["sniff", "to_v1"]
