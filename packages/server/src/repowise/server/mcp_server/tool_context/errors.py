"""get_context's ``errors`` line: the production error groups raised here.

One short string on a symbol or file card, only when a stored error group
(each error workload's newest run, ``crud.error_groups``) was raised in the
function, or in a function of the file, or has it as its route's handler. No
group means no line: no stored error is never written as "no errors".

``include=["errors"]`` adds ``error_groups``, the groups themselves in the
shape ``get_answer`` and ``get_health`` list them. A function a stored
profile also measured keeps its ``measured`` line beside this one: the two
are different runs and are never merged.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any

from repowise.core.evidence.error_payload import most_users
from repowise.core.ingestion.symbol_identity import file_of_symbol
from repowise.server.mcp_server._error_groups import (
    counts,
    group_brief,
    leaf,
    route_of,
    tests_of,
    window_span,
)

_log = logging.getLogger("repowise.mcp.context")

#: Groups a line names; the rest are counted.
NAMED_ON_LINE = 2

#: Groups ``include=["errors"]`` lists per card.
LISTED_PER_CARD = 5


async def attach_errors(
    session: Any,
    repository_id: str,
    cards: dict[str, dict[str, Any]],
    wanted: Mapping[str, tuple[str, str]],
    *,
    listed: bool,
) -> None:
    """Give each card in *wanted* (``{card: ("symbol" | "file", key)}``) its
    ``errors`` line, and with *listed* its ``error_groups``. One read for the
    call; any failure leaves every card as it was."""
    read = await _read_cards(session, repository_id, wanted, listed=listed) if wanted else None
    if read is None:
        return
    per_card, runs, tests = read
    for name, groups in per_card.items():
        if groups:
            kind, key = wanted[name]
            _fill(cards[name], kind, key, groups, runs, tests if listed else None)


async def _read_cards(
    session: Any, repository_id: str, wanted: Mapping[str, tuple[str, str]], *, listed: bool
) -> tuple[dict[str, list[Mapping[str, Any]]], dict[str, Any], dict[str, Any]] | None:
    """Each card's groups, the runs by id and, with *listed*, the tests of the
    groups it lists; None when no group is any card's or the read fails."""
    symbols = {key for kind, key in wanted.values() if kind == "symbol"}
    files = {key for kind, key in wanted.values() if kind == "file"}
    try:
        found = await _read(session, repository_id, symbols, files)
        if not found or not found["groups"]:
            return None
        per_card = {
            name: _groups_for(kind, key, found["groups"]) for name, (kind, key) in wanted.items()
        }
        shown = [g for gs in per_card.values() for g in gs[:LISTED_PER_CARD]]
        tests = await tests_of(session, repository_id, shown) if listed else {}
    except Exception:  # A store without the table, or a failed read: no line.
        _log.debug("get_context: error groups read failed", exc_info=True)
        return None
    return per_card, {r["run_id"]: r for r in found["runs"]}, tests


def _fill(
    card: dict[str, Any],
    kind: str,
    key: str,
    groups: Sequence[Mapping[str, Any]],
    runs: Mapping[str, Any],
    tests: Mapping[str, Any] | None,
) -> None:
    """The card's ``errors`` line; with *tests* (``include=["errors"]``) its groups too."""
    card["errors"] = errors_line(kind, key, groups, runs, pointer=tests is None)
    if tests is None:
        return
    card["error_groups"] = [
        group_brief(g, tests.get(g["raised_in"]), runs=runs) for g in groups[:LISTED_PER_CARD]
    ]
    if len(groups) > LISTED_PER_CARD:
        card["error_groups_total"] = len(groups)


async def _read(
    session: Any, repository_id: str, symbols: set[str], files: set[str]
) -> dict[str, Any] | None:
    from repowise.core.persistence.crud import error_groups

    return await error_groups(session, repository_id, symbols=symbols, files=files)


def _groups_for(
    kind: str, key: str, groups: Sequence[Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    """The groups raised in or handled by the card's function or file, most users first."""
    if kind == "symbol":
        own = [g for g in groups if key in (g["raised_in"], g["handler"])]
    else:
        own = [
            g
            for g in groups
            if any(sid and file_of_symbol(sid) == key for sid in (g["raised_in"], g["handler"]))
        ]
    return sorted(own, key=most_users)


def errors_line(
    kind: str,
    key: str,
    groups: Sequence[Mapping[str, Any]],
    runs: Mapping[str, Mapping[str, Any]],
    *,
    pointer: bool = True,
) -> str:
    """``raised here: KeyError (812 events, 97 users); 1 more; handles GET
    /x: TimeoutError in fetch (40 events); production "sentry:acme/api"
    over 2026-11-29 to 2026-12-06``. A file's line says ``raised in this
    file`` only of groups raised in one of its functions, naming each; the
    groups it only handles follow under ``handles``."""
    head = "raised here" if kind == "symbol" else "raised in this file"
    raised = [g for g in groups if _raised_in(kind, key, g["raised_in"])]
    handled = [g for g in groups if g not in raised]
    parts = []
    if raised:
        parts.append(f"{head}: {_items(raised, where=kind != 'symbol')}")
    if handled:
        routes = sorted({r for g in handled if (r := route_of(g))})
        served = ", ".join(routes[:2]) or "its route"
        parts.append(f"handles {served}: {_items(handled, where=True)}")
    line = f"{'; '.join(parts)}; {_basis(groups, runs)}"
    return f'{line}; include=["errors"] lists them' if pointer else line


def _raised_in(kind: str, key: str, raised: str | None) -> bool:
    """Whether a group raised in *raised* was raised in the card's function or file."""
    return bool(raised) and (raised == key if kind == "symbol" else file_of_symbol(raised) == key)


def _items(groups: Sequence[Mapping[str, Any]], *, where: bool) -> str:
    shown = []
    for g in groups[:NAMED_ON_LINE]:
        place = ""
        if where:
            place = f" in {leaf(g['raised_in'])}" if g["raised_in"] else " (function not placed)"
        shown.append(f"{g['type']}{place} ({counts(g)})")
    more = len(groups) - NAMED_ON_LINE
    return "; ".join(shown) + (f"; {more} more" if more > 0 else "")


def _basis(groups: Sequence[Mapping[str, Any]], runs: Mapping[str, Mapping[str, Any]]) -> str:
    """The run the groups come from (workload, environment, window), or how many."""
    ids = {g["run_id"] for g in groups}
    if len(ids) > 1:
        return f"across {len(ids)} error workloads"
    run = runs[next(iter(ids))]
    return f'{run["environment"]} "{run["workload"]}" over {window_span(run)}'


__all__ = ["attach_errors", "errors_line"]
