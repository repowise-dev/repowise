"""Production error groups as the MCP tools show them: one compact shape.

``get_answer``'s ``errors`` block, ``get_context``'s ``errors`` line and
``error_groups`` list, and ``get_health(include=["errors"])`` all read
``crud.error_groups`` (each error workload's newest run) and cut its groups
down here, so the three never word a group differently.

A group's ``events`` and ``users`` are its totals over the run's window; the
release, route and frames are one sample event's. ``raised_in`` is null with
a ``reason`` when the frame the error was raised in did not join: the frame
above it is never named instead. Counts of different windows are listed side
by side, never summed; a route's ``error_count`` from a latency window is
another source and is never added to them.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any

from repowise.core.evidence.error_groups import RELEASE_REASONS

#: Where every listed group is: ``get_health``'s errors block.
ERRORS_MORE = 'get_health(include=["errors"])'

#: Repository functions on the sample stack named per group; the rest are counted.
ON_STACK_SHOWN = 3

#: What to do when a shown group places no frame for want of a readable release.
RELEASE_NOTE = (
    "Some samples place no frame: set the error SDK's release to the deployed "
    "commit SHA and fetch that commit here."
)


def leaf(symbol_id: str) -> str:
    """A function id's last name (``app/x.py::Cart::add`` -> ``add``)."""
    return symbol_id.rsplit("::", 1)[-1].rsplit(".", 1)[-1]


def route_of(group: Mapping[str, Any]) -> str | None:
    """``METHOD /template`` of the sample's route, when it had one."""
    if group.get("method") and group.get("route"):
        return f"{group['method']} {group['route']}"
    return None


def window_span(run: Mapping[str, Any]) -> str:
    """``2026-11-29 to 2026-12-06`` (one day: the date alone); ``window unknown``."""
    window = run.get("window") or {}
    start, end = (window.get(k) for k in ("start", "end"))
    if not start or not end:
        return "window unknown"
    return start[:10] if start[:10] == end[:10] else f"{start[:10]} to {end[:10]}"


def counts(group: Mapping[str, Any]) -> str:
    """``812 events, 97 users`` (users only when the provider gave them)."""
    events = f"{group['count']:,} event{'' if group['count'] == 1 else 's'}"
    if group.get("users") is None:
        return events
    return f"{events}, {group['users']:,} user{'' if group['users'] == 1 else 's'}"


def group_brief(
    group: Mapping[str, Any],
    tests: Any = None,
    *,
    runs: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """One group as an agent reads it: what was raised, how often, where, on
    which route, at which release, and the tests that cover where it was
    raised (*tests*: a ``function_tests.RowTests``). *runs* (``{run id:
    run}``) names each group's workload when the reply lists several."""
    out: dict[str, Any] = {"type": group["type"], "events": group["count"]}
    if group.get("users") is not None:
        out["users"] = group["users"]
    if group.get("handled") is False:
        out["unhandled"] = True
    out.update(_where(group))
    out.update(_stack(group.get("on_stack") or []))
    if tests is not None and tests.tests is not None:
        out["tests"] = tests.tests
        out["tests_basis"] = tests.basis
    if runs is not None and len(runs) > 1:
        out["workload"] = (runs.get(group["run_id"]) or {}).get("workload")
    return out


def _where(group: Mapping[str, Any]) -> dict[str, Any]:
    """Where it was raised (or why no function is named), its route, the
    route's handler when that is another function, and the sample's release."""
    out: dict[str, Any] = {"raised_in": group["raised_in"]}
    if group["raised_in"] is None:
        out["reason"] = group["raised_reason"]
    elif group.get("raised_line"):
        out["line"] = group["raised_line"]
    route = route_of(group)
    if route:
        out["route"] = route
    if group.get("handler") and group["handler"] != group["raised_in"]:
        out["handler"] = group["handler"]
    if group.get("sample_commit"):
        out["release"] = group["sample_commit"][:12]
    return out


def _stack(stack: Sequence[str]) -> dict[str, Any]:
    """The first :data:`ON_STACK_SHOWN` other functions on the stack, the rest counted."""
    if not stack:
        return {}
    out: dict[str, Any] = {"on_stack": list(stack[:ON_STACK_SHOWN])}
    if len(stack) > ON_STACK_SHOWN:
        out["on_stack_more"] = len(stack) - ON_STACK_SHOWN
    return out


def run_brief(run: Mapping[str, Any]) -> dict[str, Any]:
    """A run as an agent reads it: workload, environment, window, its group counts."""
    out = {
        "workload": run["workload"],
        "environment": run["environment"],
        "window": window_span(run),
        "groups": run["groups"],
        "placed": run["placed"],
    }
    if run["unplaced"]:
        out["unplaced"] = run["unplaced"]
    return out


def runs_of(found: Mapping[str, Any], groups: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The runs *groups* come from, in ``found``'s order (newest first)."""
    wanted = {g["run_id"] for g in groups}
    return [run_brief(r) for r in found["runs"] if r["run_id"] in wanted]


def release_note(groups: Collection[Mapping[str, Any]]) -> str | None:
    """:data:`RELEASE_NOTE` when a group places nothing for want of a readable release."""
    return RELEASE_NOTE if any(g["raised_reason"] in RELEASE_REASONS for g in groups) else None


async def tests_of(session: Any, repository_id: str, groups: Sequence[Mapping[str, Any]]) -> dict:
    """``{symbol id: RowTests}`` for the functions *groups* were raised in; empty
    when the read fails (each group then lists no tests)."""
    from repowise.core.persistence.crud import function_row_tests

    raised = {g["raised_in"] for g in groups if g["raised_in"]}
    if not raised:
        return {}
    try:
        return await function_row_tests(session, repository_id, raised)
    except Exception:  # Optional part: the groups stand without their tests.
        return {}


__all__ = [
    "ERRORS_MORE",
    "RELEASE_NOTE",
    "counts",
    "group_brief",
    "leaf",
    "release_note",
    "route_of",
    "run_brief",
    "runs_of",
    "tests_of",
    "window_span",
]
