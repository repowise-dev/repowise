"""Production error groups as every surface shows them, built from stored rows.

``crud.error_groups`` reads the rows (each workload's newest ``error_event``
run, its groups most users first); this module turns them into the one shape
the REST route (``/api/repos/{id}/evidence/errors``) returns and the MCP
tools cut down. Nothing here reads a store.

A group carries two claims, kept apart as the store keeps them: ``count`` and
``users`` are its totals over the run's window; ``sample_commit``, the route
and the frames are the one sample event's. ``raised_in`` is the function the
error was raised in, or null with ``raised_reason`` (the frame did not join,
and the frame above it is never named in its place). No message, user,
request or URL exists in the store, so none is here.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from repowise.core.utc import as_utc

#: ``status`` of an errors payload: at least one error run is stored, or none is.
ERRORS_STORED = "stored"
NO_ERROR_RUNS = "no_error_runs"


def _iso(at: Any) -> str | None:
    at = as_utc(at)
    return at.isoformat() if at is not None else None


def error_run(run: Any, tally: Mapping[str | None, int]) -> dict[str, Any]:
    """One stored error run: its workload, window and how many of its groups
    name the function they were raised in (*tally*: ``crud.error_group_tally``
    for the run, by ``raised_reason``)."""
    return {
        "run_id": run.id,
        "workload": run.workload_name,
        "environment": run.environment,
        "window": {"start": _iso(run.window_start), "end": _iso(run.window_end)},
        "measured_at": _iso(run.measured_at),
        "groups": sum(tally.values()),
        "placed": tally.get(None, 0),
        "unplaced": dict(sorted((k, v) for k, v in tally.items() if k)),
    }


def _on_stack(frames_json: str | None, raised: str | None) -> list[str]:
    """The joined repository functions on the sample's stack other than the
    one it was raised in, in stack order (outermost exception first, leaf
    first), each once. A stored list that does not parse reads as none."""
    try:
        frames = json.loads(frames_json or "[]")
    except ValueError:
        return []
    if not isinstance(frames, list):
        return []
    ids = (f.get("symbol_id") for f in frames if isinstance(f, dict))
    # dict keeps stack order and drops repeats (a recursive frame).
    return list(dict.fromkeys(s for s in ids if isinstance(s, str) and s != raised))


def error_group(row: Any) -> dict[str, Any]:
    """One stored ``evidence_error_groups`` row as the payload names it."""
    return {
        "run_id": row.run_id,
        "group_key": row.group_key,
        "type": row.exc_type,
        "handled": row.handled,
        "level": row.level,
        "status": row.status,
        "count": row.count,
        "users": row.users,
        "first_seen": _iso(row.first_seen),
        "last_seen": _iso(row.last_seen),
        "seen_scope": row.seen_scope,
        "sample_event": row.sample_event,
        "sample_commit": row.sample_commit,
        "method": row.method,
        "route": row.route,
        "handler": row.handler_symbol_id,
        "raised_in": row.raised_symbol_id,
        "raised_line": row.raised_line,
        "raised_reason": row.raised_reason,
        "on_stack": _on_stack(row.frames_json, row.raised_symbol_id),
    }


def most_users(group: Mapping[str, Any]) -> tuple[Any, ...]:
    """Sort key: most users, then most events; groups with unknown users last.
    Across runs this compares totals over different windows: a ranking of what
    to read first, never a sum."""
    users = group["users"]
    return (users is None, -(users or 0), -group["count"], group["group_key"])


def errors_payload(found: Mapping[str, Any] | None, *, limit: int) -> dict[str, Any]:
    """The REST payload from ``crud.error_groups`` (*found*, None when no
    error run is stored): each newest run, then at most *limit* groups, most
    users first, with how many there are in all."""
    if found is None:
        return {"status": NO_ERROR_RUNS, "runs": [], "groups": [], "total": 0}
    groups = sorted(found["groups"], key=most_users)
    return {
        "status": ERRORS_STORED,
        "runs": found["runs"],
        "groups": groups[:limit],
        "total": sum(run["groups"] for run in found["runs"]),
    }


__all__ = [
    "ERRORS_STORED",
    "NO_ERROR_RUNS",
    "error_group",
    "error_run",
    "errors_payload",
    "most_users",
]
