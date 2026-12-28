"""The overview's ``next_actions`` block: the same stored actions the UI ranks."""

from __future__ import annotations

import logging
from typing import Any

from repowise.core.analysis.actions.model import NEXT_ACTIONS_HEAD
from repowise.core.analysis.actions.setup import LADDER_RUNGS
from repowise.core.analysis.actions.summary import work

logger = logging.getLogger(__name__)

#: Rows per horizon. The UI previews five; an agent orienting needs the head,
#: and ``total`` says how much work sits behind it.
_PER_HORIZON = NEXT_ACTIONS_HEAD

_FIELDS = ("id", "tier", "title", "impact", "done_when")

#: The default row: what to do and where, with the impact cut to one line.
#: ``include=["actions"]`` restores ``done_when``, ``by_tier`` and the quarter.
_LEAN_FIELDS = ("id", "tier", "title", "impact")
_IMPACT_CHARS = 140


def _one_line(text: Any) -> Any:
    """The first sentence of *text*, cut at a word boundary to ``_IMPACT_CHARS``."""
    if not isinstance(text, str):
        return text
    flat = " ".join(text.split())
    head, dot, _ = flat.partition(". ")
    line = head + "." if dot else flat
    if len(line) <= _IMPACT_CHARS:
        return line
    return line[: _IMPACT_CHARS - 1].rsplit(" ", 1)[0].rstrip(";,") + "…"


def _compact(action: dict[str, Any], *, full: bool) -> dict[str, Any]:
    row = {k: action.get(k) for k in (_FIELDS if full else _LEAN_FIELDS)}
    if not full:
        row["impact"] = _one_line(row["impact"])
    # A repository-wide target has no path; an empty one is not sent.
    row["target"] = {k: v for k, v in (action.get("target") or {}).items() if v not in (None, "")}
    # The command that does the step, so the agent need not open the action
    # for it. Only rows that have one, and in the default cut only setup rows,
    # so other rows cost what they did.
    if action.get("command") and (full or action.get("tier") == "improve_signal"):
        row["command"] = action["command"]
    # The catalog plugin a suggested-plugin row is about, so the agent can
    # name it to the person. Set on those rows only, so others cost nothing.
    if action.get("plugin"):
        row["plugin"] = action["plugin"]
    return row


def _is_setup(action: dict[str, Any]) -> bool:
    return action.get("tier") == "improve_signal"


def _head(actions: list[dict[str, Any]], *, full: bool) -> list[dict[str, Any]]:
    """The rows a horizon shows: the first ``_PER_HORIZON`` as ranked, setup spread by rung.

    Setup rows rank last, in ladder order, so a plain cut spends the setup
    slots on the lowest rungs and a running-system row (a plugin) never
    reached the agent. The default keeps the same number of rows but gives its
    setup slots to the first row of each open rung before a second row of
    any one, lowest rung first; work rows keep their place. ``full`` lists
    every setup row after the head (``include=["actions"]``).
    """
    top = actions[:_PER_HORIZON]
    if full:
        return top + [a for a in actions[_PER_HORIZON:] if _is_setup(a)]
    slots = sum(map(_is_setup, top))
    if not slots:
        return top
    kept = {id(a) for a in top if not _is_setup(a)} | _spread(actions, slots)
    return [a for a in actions if id(a) in kept]


def _spread(actions: list[dict[str, Any]], slots: int) -> set[int]:
    """The ids of the *slots* setup rows to show: each ladder rung's first, then the rest."""
    setup = [a for a in actions if _is_setup(a)]
    seen: set[int] = set()
    firsts: list[dict[str, Any]] = []
    for a in setup:
        rung = a.get("rung")
        if rung in LADDER_RUNGS and rung not in seen:
            seen.add(rung)
            firsts.append(a)
    led = {id(a) for a in firsts}
    return {id(a) for a in [*firsts, *(a for a in setup if id(a) not in led)][:slots]}


def without_evidence(view: dict[str, Any], ids: frozenset[str]) -> dict[str, Any]:
    """*view* less the actions that rest on *ids*, each horizon recounted.

    *ids* are measured hotspots with no next step to lead with
    (``crud.agent_hidden``): their only step is "profile it", so they stay
    on the people's surfaces, as ``get_health``'s Fix first leaves them out.
    A measured cause that leads with a step and a verify command is work an
    agent can do and stays here. The head refills: a horizon holds
    ``KEEP_PER_HORIZON`` ranked actions and the overview shows the first
    ``_PER_HORIZON`` left. Ceiling: the Fix-first
    rule stores actions for its top ``FIX_FIRST_ACTIONS`` items only, so a
    hidden one there is not replaced by the next Fix-first item; another
    rule's action takes the place. Keeping a spare would grow the stored view
    every surface reads.
    """
    if not ids:
        return view
    horizons = {}
    for name, horizon in (view.get("horizons") or {}).items():
        actions = horizon.get("actions") or []
        gone = [a for a in actions if ids.intersection(a.get("evidence_ids") or ())]
        if not gone:
            horizons[name] = horizon
            continue
        by_tier = dict(horizon.get("by_tier") or {})
        for action in gone:
            by_tier[action["tier"]] = by_tier.get(action["tier"], 0) - 1
        horizons[name] = {
            **horizon,
            "actions": [a for a in actions if not ids.intersection(a.get("evidence_ids") or ())],
            "total": horizon.get("total", 0) - len(gone),
            "by_tier": {k: v for k, v in by_tier.items() if v > 0},
        }
    return {**view, "horizons": horizons}


def _horizon_block(horizon: dict[str, Any], *, full: bool, lead: bool) -> dict[str, Any]:
    """One horizon's total, and its rows when it leads or with ``full``.

    The total counts work rows only (``summary.work``); setup and tuning rows
    sit in ``by_tier`` (and setup steps in ``setup.open``), not in the number
    an agent quotes as things to do.
    """
    row: dict[str, Any] = {"total": work(horizon)}
    if full:
        row["by_tier"] = horizon.get("by_tier", {})
    if full or lead:
        # Every setup row with include=["actions"], in the lead horizon only:
        # the other one repeats the same steps.
        head = _head(horizon.get("actions", []), full=full and lead)
        row["actions"] = [_compact(a, full=full) for a in head]
    return row


def compact_actions_view(view: dict[str, Any], *, full: bool = True) -> dict[str, Any]:
    """The head of each horizon plus its totals, from a ``load_actions_view`` result.

    ``full=False`` is the default overview's cut: rows for the lead horizon
    only, and a bare total for the other. The lead is the nearest horizon with
    work, as ``repowise next`` picks, else the nearest with any row.
    """
    horizons = view.get("horizons") or {}
    block: dict[str, Any] = {"anchor": view.get("anchor")} if full else {}
    lead = next((n for n, h in horizons.items() if work(h)), None) or next(
        (n for n, h in horizons.items() if h.get("actions")), None
    )
    for name, horizon in horizons.items():
        block[name] = _horizon_block(horizon, full=full, lead=name == lead)
    # ``unavailable`` stays the sorted name list older readers expect;
    # ``unavailable_reasons`` says why each one is missing.
    setup = view.get("setup") or {}
    if setup.get("open"):
        # Only while steps are left, and only what an agent acts on: how many,
        # whether to offer the pass, and since when it could have.
        block["setup"] = {
            k: v for k, v in setup.items() if k in ("open", "offer", "first_call_at") and v
        }
    reasons = view.get("unavailable") or {}
    if reasons:
        block["unavailable"] = sorted(reasons)
        block["unavailable_reasons"] = dict(sorted(reasons.items()))
    return block


async def _build_next_actions(
    session: Any, repository: Any, *, full: bool = False, alias: str | None = None
) -> tuple[dict[str, Any], str | None]:
    """``(block, None)``, or ``({}, reason)`` when the actions could not be read.

    The loader already tolerates a store missing from an older index; this
    guard is for anything else, so the overview never fails on its account.
    The savepoint keeps a failed read from poisoning the session the rest of
    the overview still uses.
    """
    # Imported here so ``compact_actions_view`` stays free of persistence.
    from repowise.core.analysis.next_call import view_for_member
    from repowise.core.persistence.crud.analysis.actions import load_actions_view
    from repowise.core.persistence.crud.analysis.performance import measured_hotspot_ids
    from repowise.server.mcp_server._helpers import _cross_repo_cut
    from repowise.server.mcp_server._meta import member_path, served_root

    try:
        async with session.begin_nested():
            setup = await setup_facts(session, repository)
            view = await load_actions_view(
                session, repository.id, setup=setup, keep_setup=full, **_cross_repo_cut(alias)
            )
            hidden = await measured_hotspot_ids(session, repository.id, without_step=True)
        # A workspace member other than the default names itself in each command.
        view = view_for_member(without_evidence(view, hidden), member_path(served_root(repository)))
        return compact_actions_view(view, full=full), None
    except Exception as exc:
        logger.warning("get_overview: next actions unavailable: %s", exc)
        from repowise.server.mcp_server._failure_shield import (
            is_stale_server_error,
            stale_server_notice,
        )

        # Old modules in memory beside new ones on disk: a restart fixes it,
        # the index does not.
        if is_stale_server_error(exc, rescan=False):
            return {}, f"Next actions could not be read: {stale_server_notice(exc)}"
        return {}, f"Next actions could not be read from this index ({type(exc).__name__})."


async def setup_facts(session: Any, repository: Any) -> Any | None:
    """The live setup facts when the checkout is on this machine, else ``None``.

    This call is an agent call, so the pass is offered from it on even before
    the ledger records it. ``get_health`` reads the same facts to open a
    setup step by id. The rewrite hook lives in the agent's settings,
    which the server does not read, so the distill step stays out here.
    """
    from pathlib import Path

    from repowise.core.persistence.crud.analysis.setup_facts import (
        load_setup_facts,
        with_current_call,
    )
    from repowise.server.mcp_server._meta import served_root

    # The served checkout, none for a context with no source: the stored path
    # names where the index was built, which such a server cannot read.
    served = served_root(repository)
    root = Path(served or "")
    if not served or not root.is_dir():
        return None
    try:
        return with_current_call(await load_setup_facts(session, repository.id, root))
    except Exception as exc:  # the rest of the actions must not fail on its account
        logger.warning("get_overview: setup steps unavailable: %s", exc)
        return None
