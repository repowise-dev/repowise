"""Run every rule, merge overlaps, apply user state, rank per horizon.

Pure: facts and states in, a JSON-ready view out.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, NamedTuple

from .context import RepoContext, build_context
from .facts import RepoFacts
from .model import (
    HORIZONS,
    RULE_PAYOFF,
    RULE_RANK,
    RULE_RUNG,
    RULE_VIEW,
    TIER_RANK,
    Action,
    RuleOutcome,
    shared_priority,
)
from .model import NEXT_ACTIONS_HEAD as NEXT_ACTIONS_HEAD  # its old home
from .rules import code, hygiene, signal
from .rules.setup import SETUP_RULES, SUPERSEDES
from .setup import LADDER_RUNGS, SETUP_STATE_ID, SetupFacts, setup_block
from .summary import summarize

Rule = Callable[[RepoFacts, RepoContext], RuleOutcome]

RULES: tuple[Rule, ...] = (
    hygiene.live_secret,
    code.fresh_regressions,
    code.fragile_file,
    code.fix_concentration,
    code.fix_first,
    hygiene.stale_decision,
    hygiene.knowledge_loss,
    hygiene.broken_doc_refs,
    hygiene.dead_code_batch,
    signal.coverage_missing,
    signal.coverage_stale,
    signal.runtime_missing,
    signal.runtime_stale,
)

#: Stored per horizon. The page shows fewer; the rest stay one click away and
#: the total is always the full count.
KEEP_PER_HORIZON = 20

#: In the head of each tier but the setup ladder's, no rule takes more than
#: this many places before every other rule with something to say has had one.
PER_RULE_HEAD = 2


@dataclass(frozen=True, slots=True)
class ActionStateRecord:
    state: str
    fingerprint: str
    until: datetime | None = None
    #: Why the person answered so; ``None`` when they gave no reason.
    note: str | None = None


class Ranked(NamedTuple):
    """One ranked unit: the rule's ordering weight and the action as served."""

    weight: float
    action: dict[str, Any]


def answer_holds(record: ActionStateRecord | None, fingerprint: str, now: datetime) -> bool:
    """Whether a person's answer still stands on something whose facts read *fingerprint*."""
    if record is None:
        return False
    if record.state == "snoozed":
        return record.until is not None and _naive(record.until) > _naive(now)
    # Dismissed and done both hold only while the facts are the ones the person
    # saw. A dismissed "raise coverage" returns when ten more fixes land.
    return record.fingerprint == fingerprint


def _hidden(action: dict[str, Any], record: ActionStateRecord | None, now: datetime) -> bool:
    return answer_holds(record, action["fingerprint"], now)


def _naive(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value


def _priority(action: dict[str, Any]) -> float:
    """The action's stored priority; a view stored before actions carried one
    reads :func:`shared_priority` from its value or severity."""
    stored = action.get("priority")
    if stored is not None:
        return stored
    return shared_priority(
        action.get("value"), action["severity"], action["confidence"], action["effort"]
    )


def _order(actions: list[Ranked], hotspots: Mapping[str, float]) -> list[Ranked]:
    # Priority orders a tier; rule rank and the rule's own weight only break ties.
    ranked = sorted(
        actions,
        key=lambda r: (
            TIER_RANK[r.action["tier"]],
            -_priority(r.action),
            RULE_RANK[r.action["rule"]],
            -r.weight,
            r.action["id"],
        ),
    )
    out: list[Ranked] = []
    for tier in sorted({r.action["tier"] for r in ranked}, key=TIER_RANK.__getitem__):
        in_tier = [r for r in ranked if r.action["tier"] == tier]
        head: list[Ranked] = []
        rest: list[Ranked] = []
        taken: dict[str, int] = {}
        for r in in_tier:
            rule = r.action["rule"]
            # Setup rows keep ladder order: only the plugin rule has more than
            # one row, one per catalog entry, and they sit together on rung 5.
            if tier == "improve_signal" or taken.get(rule, 0) < PER_RULE_HEAD:
                head.append(r)
                taken[rule] = taken.get(rule, 0) + 1
            else:
                rest.append(r)
        out.extend(head + rest)
    return _lead_with_hotspot(_lead_with_fix_first(out), hotspots)


def _lead_with_fix_first(ordered: list[Ranked]) -> list[Ranked]:
    """The Fix first lead first in its tier's block. The rule emits only due
    items, and its priorities follow the queue's order, so the lead has the
    highest."""
    leads = [
        (_priority(r.action), r.weight, -i)
        for i, r in enumerate(ordered)
        if r.action["rule"] == "fix_first"
    ]
    return _open_tier(ordered, -max(leads)[2]) if leads else ordered


def _lead_with_hotspot(ordered: list[Ranked], hotspots: Mapping[str, float]) -> list[Ranked]:
    """The work on the file bug fixes land in hardest first in its tier's block,
    ahead of the Fix first lead: repeated failures outrank complexity alone.
    Several actions on that file keep their order, so Fix first names the step
    when it holds one there."""
    leads = [
        (hotspots[r.action["id"]], -i) for i, r in enumerate(ordered) if r.action["id"] in hotspots
    ]
    return _open_tier(ordered, -max(leads)[1]) if leads else ordered


def _open_tier(ordered: list[Ranked], at: int) -> list[Ranked]:
    """*ordered* with the action at *at* first in its tier's block. It never
    moves across tiers: an ``act_now`` row stays above a ``plan`` lead."""
    tier = ordered[at].action["tier"]
    first = next(i for i, r in enumerate(ordered) if r.action["tier"] == tier)
    out = list(ordered)
    out.insert(first, out.pop(at))
    return out


def actions_by_id(facts: RepoFacts) -> dict[str, Action]:
    """Every stored rule's action by id: :func:`find_action` for many ids at once."""
    ctx = build_context(facts)
    return {a.action_id: a for rule in RULES for a in rule(facts, ctx).actions}


def find_action(
    facts: RepoFacts, action_id: str, setup: SetupFacts | None = None
) -> Action | None:
    """One action by id, whatever its rank or the person's answer to it."""
    if setup is not None:
        found = next(
            (a for rule in SETUP_RULES for a in rule(setup).actions if a.action_id == action_id),
            None,
        )
        if found is not None:
            return found
    ctx = build_context(facts)
    return next(
        (a for rule in RULES for a in rule(facts, ctx).actions if a.action_id == action_id),
        None,
    )


def with_setup(ruled: Mapping[str, Any], setup: SetupFacts) -> dict[str, Any]:
    """*ruled* plus the live setup steps; a stored rule a fired step replaces is dropped.

    Never stored: the setup facts change without an index write.
    """
    outcomes = [rule(setup) for rule in SETUP_RULES]
    fired = {a.rule for o in outcomes for a in o.actions}
    replaced = {old for new, olds in SUPERSEDES.items() if new in fired for old in olds}
    return {
        **ruled,
        "rules": [*ruled["rules"], *(o.as_dict() for o in outcomes)],
        "actions": [
            *((w, a) for w, a in ruled["actions"] if a["rule"] not in replaced),
            *((a.weight, a.as_dict()) for o in outcomes for a in o.actions),
        ],
    }


def rule_actions(facts: RepoFacts) -> dict[str, Any]:
    """Every rule's outcome and actions, JSON-ready: the part of the view the
    stores decide. :func:`rank_actions` applies the person's answers and ranks
    it; index and update store it so a read skips the facts and the rules."""
    ctx = build_context(facts)
    outcomes = [rule(facts, ctx) for rule in RULES]
    return {
        "anchor": facts.anchor.isoformat() if facts.anchor else None,
        "week_start": ctx.week_start.isoformat() if ctx.week_start else None,
        "context": {
            "production_files": ctx.production_files,
            "active_authors_90d": ctx.active_authors_90d,
            "fix_commits_90d": ctx.fix_commits_90d,
            "busy_threshold": ctx.busy_threshold,
            "coverage": facts.coverage.status,
            "history_too_short": ctx.history_too_short,
        },
        "rules": [o.as_dict() for o in outcomes],
        "actions": [(a.weight, a.as_dict()) for o in outcomes for a in o.actions],
        "hotspots": {
            a.action_id: a.hotspot for o in outcomes for a in o.actions if a.hotspot is not None
        },
    }


def rank_actions(
    ruled: Mapping[str, Any],
    states: Mapping[str, ActionStateRecord] | None = None,
    *,
    now: datetime,
    setup: SetupFacts | None = None,
    keep_setup: bool = False,
) -> dict[str, Any]:
    """The view: :func:`rule_actions`' output per horizon, answered and ranked.

    With *setup*, the live setup steps join the list (:func:`with_setup`) and
    the view carries a ``setup`` block (:func:`.setup.setup_block`). With
    *keep_setup*, a horizon's list also keeps every setup step ranked past
    :data:`KEEP_PER_HORIZON`, for the Setup page, which lists them all.
    """
    if setup is not None:
        ruled = with_setup(ruled, setup)
    # Each row says which setup rung it stands on, the web view its payoff
    # shows on and that payoff in one short line (``None`` off the ladder);
    # added here so a view stored before rows carried them reads the same.
    actions = [
        Ranked(weight, {**action, "rung": RULE_RUNG.get(action["rule"]), **_landing(action)})
        for weight, action in ruled["actions"]
    ]
    states = states or {}
    # A view stored before hotspots were leads on the Fix first item alone.
    hotspots = ruled.get("hotspots") or {}
    horizons: dict[str, Any] = {}
    for horizon in HORIZONS:
        pool = [r for r in actions if horizon in r.action["horizons"]]
        horizons[horizon] = _horizon(pool, states, now, keep_setup, hotspots)

    view = {
        "status": "available",
        "anchor": ruled["anchor"],
        "week_start": ruled["week_start"],
        "context": ruled["context"],
        "horizons": horizons,
        "summary": {},
        "rules": ruled["rules"],
    }
    if setup is not None:
        answer = states.get(SETUP_STATE_ID)
        view["setup"] = setup_block(
            horizons,
            setup,
            answer is not None and answer.state == "dismissed",
            pending_rungs=_pending_rungs(actions, states, now),
            shown_rungs=_shown_rungs(actions, states, now),
            unread_rungs={
                RULE_RUNG[o["rule"]]
                for o in ruled["rules"]
                if o.get("status") == "unavailable" and o["rule"] in RULE_RUNG
            },
        )
    # Ranked after the person's answers, so composed here, not stored. Setup
    # counts rungs with a step left: the block's count when the facts were
    # read, else the rungs the rows stand on.
    steps = (
        view["setup"]["open"]
        if setup is not None
        else len(_shown_rungs(actions, states, now) & set(LADDER_RUNGS))
    )
    view["summary"] = summarize(horizons, _anchor(ruled["anchor"]), steps)
    return view


def _landing(action: Mapping[str, Any]) -> dict[str, str | None]:
    """*action*'s ``view`` and ``payoff``: a plugin row's from its catalog entry
    (issue history lands on Commits, not Production), any other from its rule."""
    from repowise.core.plugins.catalog import entry

    view, payoff = RULE_VIEW.get(action["rule"]), RULE_PAYOFF.get(action["rule"])
    item = entry(action.get("plugin") or "")
    if item is not None:
        return {"view": item.view, "payoff": item.payoff or payoff}
    return {"view": view, "payoff": payoff}


def _horizon(
    pool: list[Ranked],
    states: Mapping[str, ActionStateRecord],
    now: datetime,
    keep_setup: bool,
    hotspots: Mapping[str, float],
) -> dict[str, Any]:
    """One horizon of the view: its visible actions ranked, capped, and counted."""
    # A folder action speaks for the fragile files inside it, in the time
    # frame it appears in; listing both there tells one story twice. The
    # week's regression roll-up names files too, but only as a starting
    # point, so it absorbs nothing.
    absorbed = {
        p for r in pool if r.action["rule"] == "fix_concentration" for p in r.action["includes"]
    }
    pool = [
        r
        for r in pool
        if not (r.action["rule"] == "fragile_file" and r.action["target"]["path"] in absorbed)
    ]
    visible = [r for r in pool if not _hidden(r.action, states.get(r.action["id"]), now)]
    ordered = _order(visible, hotspots)
    by_tier: dict[str, int] = {}
    for r in ordered:
        by_tier[r.action["tier"]] = by_tier.get(r.action["tier"], 0) + 1
    kept = ordered[:KEEP_PER_HORIZON]
    if keep_setup:
        # Setup steps rank last, so on a busy repo the cap would drop the very
        # rows ``setup.open`` still counts.
        kept += [r for r in ordered[KEEP_PER_HORIZON:] if r.action["tier"] == "improve_signal"]
    return {
        "actions": [r.action for r in kept],
        "total": len(ordered),
        "hidden": len(pool) - len(visible),
        "by_tier": by_tier,
    }


def _pending_rungs(
    actions: list[Ranked], states: Mapping[str, ActionStateRecord], now: datetime
) -> set[int]:
    """The rungs with a setup step left in the week: shown, or hidden only by a
    snooze, which comes back, so that rung is not done."""
    pending: set[int] = set()
    for r in actions:
        a = r.action
        if "week" not in a["horizons"] or a["tier"] != "improve_signal" or a["rung"] is None:
            continue
        record = states.get(a["id"])
        if not _hidden(a, record, now) or (record is not None and record.state == "snoozed"):
            pending.add(a["rung"])
    return pending


def _shown_rungs(
    actions: list[Ranked], states: Mapping[str, ActionStateRecord], now: datetime
) -> set[int]:
    """The rungs with a setup step shown in the week: what the setup count reads."""
    return {
        r.action["rung"]
        for r in actions
        if "week" in r.action["horizons"]
        and r.action["tier"] == "improve_signal"
        and r.action["rung"] is not None
        and not _hidden(r.action, states.get(r.action["id"]), now)
    }


def _anchor(iso: str | None) -> datetime | None:
    return datetime.fromisoformat(iso) if iso else None


def do_next_places(view: Mapping[str, Any]) -> dict[str, int]:
    """Each listed action's place in *view* (:func:`rank_actions`), by id: the
    week's order, then what only the quarter lists. Do next opens on the week,
    so place 0 is the item it leads with."""
    places: dict[str, int] = {}
    for horizon in HORIZONS:
        for action in view["horizons"][horizon]["actions"]:
            places.setdefault(action["id"], len(places))
    return places


def compose_actions(
    facts: RepoFacts,
    states: Mapping[str, ActionStateRecord] | None = None,
    *,
    now: datetime,
) -> dict[str, Any]:
    return rank_actions(rule_actions(facts), states, now=now)
