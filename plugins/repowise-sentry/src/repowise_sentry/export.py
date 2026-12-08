"""The window a sync reads and the ``sentry-issues`` bytes it stores for it.

The bytes are the export repowise's own ``sentry-issues`` reader takes, the
same file ``repowise evidence add`` would read: ``"repowise_sentry_export": 1``
first, then where the issues came from, the window, and each issue with its
window counts and the raw JSON of its latest event. Nothing is joined,
stripped or resolved here; the reader and converter do that.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

#: A first sync reads this far back.
FIRST_WINDOW = timedelta(days=7)
#: Sentry keeps events 90 days at most, so a window never starts earlier than this.
LONGEST_WINDOW = timedelta(days=90)
#: The shortest window a sync stores; sooner, the sync is not due.
MIN_WINDOW = timedelta(hours=1)
EXPORT_VERSION = 1


class NotDueError(Exception):
    def __init__(self, due: datetime) -> None:
        super().__init__(f"the next Sentry window is due after {due:%Y-%m-%d %H:%M} UTC")
        self.due = due


def window(
    cursor: str | None, since: datetime | None, until: datetime | None, now: datetime
) -> tuple[datetime, datetime]:
    """``(start, end)`` to read: from the cursor (or *since*) to the last whole hour (or *until*).

    The end is on the hour, so a sync retried within the hour reads the same
    window and stores the same run.
    """
    end = (
        _utc(until)
        if until is not None
        else now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    )
    start = _utc(since) if since is not None else decode_cursor(cursor)
    if start is None:
        start = end - FIRST_WINDOW
    start = max(start, end - LONGEST_WINDOW)
    if end - start < MIN_WINDOW:
        raise NotDueError(start + MIN_WINDOW)
    return start, end


def encode_cursor(end: datetime) -> str:
    return iso(end)


def decode_cursor(cursor: str | None) -> datetime | None:
    """The previous window's end, or None for a missing or unreadable cursor (read as a first sync)."""
    if not cursor:
        return None
    try:
        at = datetime.fromisoformat(cursor)
    except ValueError:
        return None
    return _utc(at) if at.tzinfo is not None else None


def iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat().replace("+00:00", "Z")


def issue_row(issue: Mapping[str, Any], sample: Any) -> dict[str, Any]:
    """One C2 issue: Sentry's window counts for it, and its sample event as Sentry sent it.

    The list is asked for one environment between explicit ``start`` and
    ``end``, so its ``count``, ``userCount``, ``firstSeen`` and ``lastSeen``
    are the window's. ``filtered`` holds them instead when Sentry gives it.
    """
    stats = issue.get("filtered")
    if not isinstance(stats, Mapping):
        stats = issue
    users = stats.get("userCount")
    return {
        "id": str(issue.get("id")),
        "count": _count(stats.get("count")),
        "users": users if isinstance(users, int) and not isinstance(users, bool) else None,
        "first_seen": stats.get("firstSeen"),
        "last_seen": stats.get("lastSeen"),
        "seen_scope": "window",
        "status": issue.get("status"),
        "level": issue.get("level"),
        # The exception type from the list item, so an issue with no sample keeps it.
        "type": _issue_type(issue),
        "sample": sample if isinstance(sample, Mapping) else None,
    }


def export_bytes(
    *,
    instance: str,
    org: str,
    project: str,
    environment: str,
    start: datetime,
    end: datetime,
    issues: list[dict[str, Any]],
    truncated: int,
) -> bytes:
    """The C2 document. Key order is fixed and the marker comes first, so the reader detects it."""
    doc = {
        "repowise_sentry_export": EXPORT_VERSION,
        "instance": instance,
        "org": org,
        "project": project,
        "environment": environment,
        "window": {"start": iso(start), "end": iso(end)},
        "issues": issues,
        "truncated": truncated,
    }
    return json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _issue_type(issue: Mapping[str, Any]) -> str | None:
    metadata = issue.get("metadata")
    value = metadata.get("type") if isinstance(metadata, Mapping) else None
    return value if isinstance(value, str) and value else None


def _count(value: Any) -> int | None:
    """Sentry writes ``count`` as a string; the export carries an int.

    None for anything else, which the reader counts as a malformed issue
    rather than read as a number Sentry never gave.
    """
    if isinstance(value, bool):
        return None
    try:
        count = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return count if count >= 0 else None


def _utc(at: datetime) -> datetime:
    return at.astimezone(UTC) if at.tzinfo is not None else at.replace(tzinfo=UTC)
