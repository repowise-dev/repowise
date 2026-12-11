"""``get_health(include=["errors"])``: the stored production error groups.

Never in a default response. Each error workload's newest run (``runs``,
with how many of its groups name the function they were raised in) and its
groups most users first (``crud.error_groups``, the reader every errors
surface shares), :data:`ERRORS_CAP` of them, or ``limit`` up to
:data:`ERRORS_PAGE_CAP` from ``cursor``. A targeted call lists only the groups raised in, or
handled by, a function of its files.

``include=["errors", "suspects"]`` adds, per listed group, the changes worth
reading for it: ``suspects.find_suspects`` over the files of the function it
was raised in, its route's handler and the repository functions on its sample
stack, before the group was first seen, with suspects' own ``note``. It ranks
candidates; it never says a change caused the error.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from repowise.core.evidence.error_payload import NO_ERROR_RUNS, most_users
from repowise.core.ingestion.symbol_identity import file_of_symbol
from repowise.server.mcp_server._error_groups import group_brief, release_note, run_brief

if TYPE_CHECKING:
    from repowise.core.plugins.catalog import CatalogEntry, CatalogRow

_log = logging.getLogger("repowise.mcp.health")

#: Groups listed without ``limit``.
ERRORS_CAP = 5
#: Most groups one ``limit`` lists.
ERRORS_PAGE_CAP = 25
#: Suspects per group with ``include=["suspects"]``.
SUSPECTS_PER_GROUP = 3


async def attach_errors(
    result: dict[str, Any], session: Any, repository: Any, req: Any, pop: Any, root: Path
) -> None:
    """``result["errors"]`` when ``include`` asks for it; a targeted call reads its files only.

    *root* is the checkout the call serves, where the empty state reads plugin state."""
    if "errors" not in req.include_set:
        return
    files = list(pop.target_paths or ()) if pop.scoped else None
    try:
        # A savepoint: get_health reads on after this, and a failed statement
        # (a store older than the table) must not abort its transaction.
        async with session.begin_nested():
            result["errors"] = await errors_block(session, repository, req, files, root)
    except Exception:  # The response stands without the block.
        _log.debug("get_health: error groups read failed", exc_info=True)


async def errors_block(
    session: Any, repository: Any, req: Any, files: Sequence[str] | None, root: Path
) -> dict[str, Any]:
    """The ``errors`` block, or ``{"status": "no_error_runs"}`` when no error run is stored."""
    from repowise.core.persistence.crud import error_groups, function_row_tests

    cap = min(req.limit, ERRORS_PAGE_CAP) if req.limit_explicit else ERRORS_CAP
    # Each run read down to the page's end, so the page is the global ranking's.
    found = await error_groups(
        session,
        repository.id,
        files=files,
        limit=None if files is not None else max(req.cursor + cap, 1),
    )
    if found is None:
        return await _no_error_runs(session, repository.id, root)
    ranked = sorted(found["groups"], key=most_users)
    shown = ranked[req.cursor : req.cursor + cap]
    raised = {g["raised_in"] for g in shown if g["raised_in"]}
    # Not ``tests_of``: a swallowed failure here would leave the savepoint aborted.
    tests = await function_row_tests(session, repository.id, raised) if raised else {}
    runs = {r["run_id"]: r for r in found["runs"]}
    groups = [group_brief(g, tests.get(g["raised_in"]), runs=runs) for g in shown]
    if "suspects" in req.include_set:
        for brief, group in zip(groups, shown, strict=True):
            brief["suspects"] = await _suspects(session, repository, group)
    total = len(ranked) if files is not None else sum(r["groups"] for r in found["runs"])
    return _block(found, groups, shown, total, req.cursor)


async def _no_error_runs(session: Any, repo_id: str, root: Path) -> dict[str, Any]:
    """The empty state, with ``connect`` when the production code reports to an
    error tracker: its catalog ``plugin``, what connecting it gives and the next
    step left. Nothing more when none is declared, so a repository with no
    tracker pays nothing."""
    from repowise.core.evidence.runtime_setup import error_reporters
    from repowise.core.evidence.setup import errors_reporter
    from repowise.core.plugins.catalog import entry

    try:
        # Its own savepoint: an index older than a column it reads keeps the
        # empty state instead of losing the block.
        async with session.begin_nested():
            reporter = errors_reporter(await error_reporters(session, repo_id))
    except Exception:
        _log.debug("get_health: error tracker read failed", exc_info=True)
        reporter = None
    tracker = entry(reporter[0]) if reporter is not None else None
    if tracker is None:
        return {"status": NO_ERROR_RUNS}
    return {"status": NO_ERROR_RUNS, "connect": await _connect(root, tracker)}


async def _connect(root: Path, tracker: CatalogEntry) -> dict[str, Any]:
    """*tracker*'s first step left from its catalog row (install, a setting, a
    first sync) and what it unlocks; the evidence plan when the row cannot be
    read or reads synced with no run stored. A workspace member other than
    the default names itself in the command (``member_command``)."""
    from repowise.core.evidence.setup import SETUP_COMMAND
    from repowise.server.mcp_server._meta import member_command

    try:
        row = await asyncio.to_thread(_catalog_row, root, tracker.id)
    except Exception:
        _log.debug("get_health: plugin catalog read failed", exc_info=True)
        row = None
    if row is None or row.next_command is None:
        return {"plugin": tracker.id, "command": member_command(SETUP_COMMAND, root)}
    command = member_command(row.next_command, root)
    return {"plugin": tracker.id, "unlocks": tracker.unlocks, "command": command}


def _catalog_row(root: Path, entry_id: str) -> CatalogRow | None:
    """*entry_id*'s catalog row for the checkout at *root*."""
    from repowise.core.plugins.catalog import catalog_rows

    # Settings resolve as a sync run in *root* would see them (the catalog reads
    # the checkout's own .env). Signals only order rows, and the tracker is chosen already.
    rows = catalog_rows(root, signals={})
    return next((r for r in rows if r.entry.id == entry_id), None)


def _block(
    found: Mapping[str, Any],
    groups: list[dict[str, Any]],
    shown: Sequence[Mapping[str, Any]],
    total: int,
    cursor: int,
) -> dict[str, Any]:
    """The block: every run, the page's groups, the total, where the next page starts."""
    block: dict[str, Any] = {
        "runs": [run_brief(r) for r in found["runs"]],
        "groups": groups,
        "groups_total": total,
    }
    if shown and cursor + len(shown) < total:
        block["next_cursor"] = cursor + len(shown)
    note = release_note(shown)
    if note:
        block["note"] = note
    return block


def _stack_files(group: Mapping[str, Any]) -> tuple[str, ...]:
    """The files of the function a group was raised in, its handler and the
    repository functions on its sample stack, in that order, each once."""
    ids = [group["raised_in"], group["handler"], *group.get("on_stack", ())]
    return tuple(dict.fromkeys(file_of_symbol(sid) for sid in ids if sid))


async def _suspects(session: Any, repository: Any, group: Mapping[str, Any]) -> dict[str, Any]:
    """Changes to read for *group*: ranked before it was first seen, on the
    files of its stack. Its ``note`` says what the ranking rests on."""
    from datetime import datetime

    from repowise.core.suspects import Symptom
    from repowise.core.suspects.index import find_suspects

    files = _stack_files(group)
    if not files:
        return {"suspects": [], "note": "No frame of its sample joined a file to rank changes on."}
    seen = group.get("first_seen")
    found = await find_suspects(
        session,
        repository.id,
        repository.local_path,
        Symptom(
            text=group["type"],
            files=files,
            at=datetime.fromisoformat(seen) if seen else None,
        ),
        limit=SUSPECTS_PER_GROUP,
    )
    return {"suspects": found["suspects"], "note": found["note"]}


__all__ = ["ERRORS_CAP", "ERRORS_PAGE_CAP", "attach_errors", "errors_block"]
