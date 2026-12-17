"""Statement summaries written by `mysql --batch` to a tab-separated file."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from ..format_v1 import EVIDENCE_FORMAT, EvidenceFormatError
from .pg_stat_statements import _instant, _window

_REQUIRED = frozenset({"digest", "digest_text", "count_star", "sum_timer_wait"})
_DIGEST = re.compile(r"[0-9a-f]{64}", re.IGNORECASE)
_IDENTIFIER = re.compile(r"`((?:[^`]|\x60\x60)+)`")
_HINT = (
    "Export DIGEST, DIGEST_TEXT, COUNT_STAR and SUM_TIMER_WAIT from "
    "performance_schema.events_statements_summary_by_digest with mysql in batch mode."
)
_PS_PER_MS = 1_000_000_000


def _columns(head: bytes) -> list[str]:
    first_line = head.removeprefix(b"\xef\xbb\xbf").partition(b"\n")[0].rstrip(b"\r")
    return first_line.decode("ascii", errors="replace").lower().split("\t")


def sniff(head: bytes) -> bool:
    return _REQUIRED.issubset(_columns(head))


def _counter(value: str | None) -> int | None:
    if value is not None and value.isascii() and value.isdecimal() and len(value) <= 20:
        return int(value)
    return None


def _query(text: str) -> str | None:
    if not text or text == "NULL":
        return None
    # DIGEST_TEXT already holds placeholders. The v1 masker reads SQL
    # double-quoted identifiers, so keep MySQL identifiers through that pass.
    # Escaped batch output and unbalanced quotes are unsafe to join.
    if "\\" in text:
        return None
    query = _IDENTIFIER.sub(
        lambda match: '"' + match[1].replace("``", "`").replace('"', '""') + '"', text
    )
    return query if "`" not in query else None


def _add_row(totals: dict[str, dict[str, Any]], row: dict[str, str]) -> str | None:
    digest = row["digest"].lower()
    calls = _counter(row["count_star"])
    picoseconds = _counter(row["sum_timer_wait"])
    if not _DIGEST.fullmatch(digest) or calls is None or picoseconds is None:
        return "unreadable_row"
    query = _query(row["digest_text"])
    entry = totals.setdefault(
        digest,
        {
            "statement_fp": digest,
            "query": query,
            "calls": 0,
            "rows": None,
            "_picoseconds": 0,
        },
    )
    entry["calls"] += calls
    entry["_picoseconds"] += picoseconds
    if entry["query"] != query:
        entry["query"] = None
    if "sum_rows_sent" not in row:
        return None
    rows = _counter(row["sum_rows_sent"])
    if rows is None:
        entry["_unknown_rows"] = True
        entry["rows"] = None
        return "unreadable_rows_sent"
    if not entry.get("_unknown_rows"):
        entry["rows"] = (entry["rows"] or 0) + rows
    return None


def _finish(entry: dict[str, Any]) -> dict[str, Any]:
    entry.pop("_unknown_rows", None)
    total_ms = entry.pop("_picoseconds") / _PS_PER_MS
    entry["total_ms"] = total_ms
    entry["mean_ms"] = total_ms / entry["calls"] if entry["calls"] else None
    return entry


def _read_rows(data: bytes) -> Iterator[dict[str, str] | None]:
    columns = _columns(data)
    if not _REQUIRED.issubset(columns) or len(columns) != len(set(columns)):
        raise EvidenceFormatError("The file has no MySQL statement digest header.", _HINT)
    try:
        lines = data.decode("utf-8-sig").split("\n")[1:]
    except UnicodeDecodeError:
        raise EvidenceFormatError(
            "The MySQL statement digest export is not UTF-8.", _HINT
        ) from None
    for line in lines:
        if line.strip():
            cells = line.removesuffix("\r").split("\t")
            yield dict(zip(columns, cells, strict=True)) if len(cells) == len(columns) else None


def to_v1(data: bytes) -> dict[str, Any]:
    """Fold valid digest rows into one statement each."""
    totals: dict[str, dict[str, Any]] = {}
    skipped: dict[str, int] = {}
    starts: list[str] = []
    ends: list[str] = []
    for row in _read_rows(data):
        reason = "unreadable_row" if row is None else _add_row(totals, row)
        if reason:
            skipped[reason] = skipped.get(reason, 0) + 1
        if row is None or reason == "unreadable_row":
            continue
        if seen := _instant(row.get("first_seen")):
            starts.append(seen)
        if captured := _instant(row.get("captured_at")):
            ends.append(captured)
    result: dict[str, Any] = {
        "format": EVIDENCE_FORMAT,
        "kind": "statement_stats",
        "tool": {"name": "mysql_digest"},
        "statements": [_finish(entry) for entry in totals.values()],
    }
    if skipped:
        result["skipped"] = skipped
    if (window := _window(starts, ends)) is not None:
        result["window"] = window
    return result
