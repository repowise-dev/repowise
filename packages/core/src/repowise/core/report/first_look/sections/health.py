"""Code health: where bug fixes keep landing, the Fix-first queue and the
lowest-scoring files.

The first items are the head of Do next's own code actions (:data:`CODE_RULES`),
so the report can lead with what the overview leads with. Then the queue's due
work (``DUE_TIERS``) that is not a performance fix
(the Performance section lists those from their own read model), plus the
three lowest-health production files. Its count (``due``) is the queue's due
count, the one every Fix first surface quotes. The headline is the measured
association every health surface shows (``compute_defect_accuracy``): how many
of the lowest-health files had a recent bug fix, against the base rate.
"""

from __future__ import annotations

import logging
import math
from collections import defaultdict
from collections.abc import Mapping
from typing import Any

from sqlalchemy import select

from repowise.core.analysis.actions.model import fingerprint, shared_priority
from repowise.core.analysis.actions.rules import code as code_rules
from repowise.core.analysis.health.grading import band_for
from repowise.core.analysis.health.queue.order import DUE_TIERS
from repowise.core.analysis.health.worth import measure

from ..context import FirstLookContext
from ..model import (
    Collected,
    FirstLookSection,
    Item,
    Link,
    Location,
    Member,
    PromptRef,
    file_link,
    first_look_sections,
    item_id,
)
from ._common import TIER_SEVERITY, confidence, effort, short_symbol

SECTION = "health"
logger = logging.getLogger(__name__)
#: Lowest-health production files listed beside the queue.
LOWEST_FILES = 3
#: Do next's rules about files and folders rather than one Fix-first item.
CODE_RULES = (
    code_rules.fresh_regressions,
    code_rules.fragile_file,
    code_rules.fix_concentration,
)
#: Items those rules give the section.
CODE_ACTIONS = 3
#: Paths per ``IN`` clause, under SQLite's bound-parameter ceiling.
_PATH_CHUNK = 500


def _sizes(
    ctx: FirstLookContext, path: str, function: Mapping[str, int] | None = None
) -> dict[str, int | None]:
    """The numbers a health row is read by. CCN and code lines are *function*'s
    on a row that names one (:func:`_shapes`), else the file's (its largest
    function's CCN, from its health metrics). The files importing it and its
    commits in 90 days are always the file's. ``None`` when the index has no
    figure: a file's number never stands in for a function's."""
    metric = ctx.metric(path)
    facts = ctx.facts.files.get(path)
    if function is not None:
        ccn, nloc = function.get("ccn"), function.get("nloc")
    else:
        ccn, nloc = (metric.max_ccn, metric.nloc) if metric is not None else (None, None)
    return {
        "ccn": ccn,
        "nloc": nloc,
        "importers": facts.dependents if facts is not None else None,
        "changes_90d": facts.commits_90d if facts is not None else None,
    }


def _members(fix: Any) -> tuple[Member, ...]:
    """The stored rows a Fix-first item stands for: a refactor's opportunity
    (its plans follow it), else its plans; a finding's health findings."""
    source = fix.source
    if fix.kind == "refactor":
        if source.opportunity_id:
            return (Member("refactoring_opportunity", source.opportunity_id),)
        return tuple(Member("refactoring_plan", p) for p in source.plan_ids)
    return tuple(Member("health_finding", f) for f in source.finding_ids)


def _start_file(ctx: FirstLookContext, action: Any) -> str | None:
    """The production file *action* is about; for a roll-up or a folder, the
    first one it lists. ``None`` when it has none."""
    if action.target_kind in ("file", "symbol"):
        paths = (action.target_path,)
    else:
        paths = (*action.includes, *(d.path for d in action.details))
    return next((p for p in paths if p and ctx.is_production(p)), None)


def _code_items(ctx: FirstLookContext) -> list[Item]:
    """The first :data:`CODE_ACTIONS` actions of :data:`CODE_RULES` in Do next's
    order. An answered one keeps its row, and the next open ones join it."""
    found = {
        a.action_id: (a, path)
        for rule in CODE_RULES
        for a in rule(ctx.facts, ctx.rules).actions
        if (path := _start_file(ctx, a)) is not None
    }
    heads = {
        i for order in (ctx.order, ctx.places) for i in [i for i in order if i in found][:CODE_ACTIONS]
    }
    items: list[Item] = []
    ceiling = math.inf
    # An answer can bring in one the list before it was too long to hold.
    ranked = dict.fromkeys((*ctx.order, *ctx.places))
    for action, path in (found[i] for i in ranked if i in heads):
        # Strictly falling, so the section keeps Do next's order across rules.
        ceiling = min(math.nextafter(ceiling, 0.0), action.effective_priority)
        items.append(
            Item(
                id=item_id(SECTION, action.rule, action.identity or action.target_path),
                section=SECTION,
                rule=action.rule,
                title_facts={
                    "title": action.title,
                    "impact": action.impact,
                    **_sizes(ctx, path),
                },
                locations=(Location(path),),
                locations_total=1,
                confidence=action.confidence,
                # Counted from the commits, unlike a refactor's expected gain.
                basis="measured",
                severity=TIER_SEVERITY[action.tier],
                effort=action.effort,
                link=file_link(path),
                prompt=PromptRef("action", action.action_id),
                fingerprint=action.fingerprint,
                origin=ctx.origin(path),
                priority=ceiling,
                place=ctx.places.get(action.action_id),
                members=(Member("action", action.action_id, action.fingerprint),),
            )
        )
    return items


async def _shapes(
    ctx: FirstLookContext, fixes: list[Any]
) -> dict[str, dict[str, dict[str, int]]]:
    """Each named function's measured CCN and code lines, by path and name:
    read off its open findings as the queue reads them, so a row's numbers are
    the ones its text states."""
    from repowise.core.persistence.models import HealthFinding

    paths = sorted({f.target.file_path for f in fixes if f.target.symbol})
    found: dict[tuple[str, str], list[Any]] = defaultdict(list)
    for n in range(0, len(paths), _PATH_CHUNK):
        rows = await ctx.session.scalars(
            select(HealthFinding).where(
                HealthFinding.repository_id == ctx.repository_id,
                HealthFinding.status == "open",
                HealthFinding.function_name.is_not(None),
                HealthFinding.file_path.in_(paths[n : n + _PATH_CHUNK]),
            )
        )
        for row in rows:
            found[row.file_path, row.function_name].append(row)
    shapes: dict[str, dict[str, dict[str, int]]] = defaultdict(dict)
    for (path, name), rows in found.items():
        shapes[path][name] = measure(rows)
    return shapes


def _shape(shapes: Mapping[str, Mapping[str, dict]], path: str, symbol: str) -> dict[str, int]:
    """*symbol*'s size in *path*: its exact name, else the one function of that
    last name when either side leaves the class out. Empty when two match or the
    classes differ, so a row never shows another function's numbers."""
    named = {name.replace("::", "."): shape for name, shape in shapes.get(path, {}).items()}
    symbol = symbol.replace("::", ".")
    if symbol in named:
        return named[symbol]
    tail = symbol.rsplit(".", 1)[-1]
    same = [name for name in named if name.rsplit(".", 1)[-1] == tail]
    if len(same) == 1 and tail in (symbol, same[0]):
        return named[same[0]]
    return {}


async def _fix_items(ctx: FirstLookContext, queue: Any) -> list[Item]:
    due = [
        fix
        for fix in queue.items
        if fix.tier in DUE_TIERS
        and fix.kind != "perf_fix"
        and ctx.is_production(fix.target.file_path)
    ]
    shapes = await _shapes(ctx, due)
    items = []
    for fix in due:
        path = fix.target.file_path
        symbol = short_symbol(fix.target.symbol)
        level = confidence(fix.confidence.level)
        facts = {f.label: f.value for f in fix.facts}
        items.append(
            Item(
                id=item_id(SECTION, fix.kind, path, symbol),
                section=SECTION,
                rule=fix.kind,
                title_facts={
                    "symbol": symbol,
                    "title": fix.title,
                    "facts": facts,
                    "verify": fix.verify.command,
                    **_sizes(ctx, path, _shape(shapes, path, target) if (target := fix.target.symbol) else None),
                },
                locations=(Location(path, fix.target.line_start, symbol),),
                locations_total=1,
                confidence=level,
                basis="inferred",
                severity="plan",
                effort=effort(fix.effort.bucket),
                link=file_link(path, fix.target.line_start),
                prompt=PromptRef("fix_item", fix.id),
                fingerprint=fingerprint(fix.title, *sorted(facts.items())),
                origin=ctx.origin(path),
                priority=shared_priority(fix.value, "medium", level, fix.effort.bucket),
                # The queue's own order breaks ties inside a priority.
                weight=float(-fix.rank),
                place=ctx.fix_place(fix.id),
                members=_members(fix),
            )
        )
    return items


def _lowest_files(ctx: FirstLookContext, listed: set[str]) -> list[Item]:
    """The lowest-scoring production files that have no row of their own yet."""
    items = []
    for m in ctx.metrics:
        if len(items) >= LOWEST_FILES:
            break
        if m.score is None or m.file_path in listed or not ctx.is_production(m.file_path):
            continue
        raw_score = float(m.score)
        score = round(raw_score, 1)  # one decimal for display only
        # The band must come from the raw score: rounding to one decimal can
        # cross a cutoff (8.46 -> 8.5) and drop a Good file as if Excellent.
        band = band_for(raw_score)
        # "Do these first" is a to-do list: an Excellent file has nothing a
        # refactor would improve, and an empty file has no code to refactor.
        # The CLI says "nothing eligible" for the same clean repo.
        if band == "excellent" or m.nloc == 0:
            continue
        items.append(
            Item(
                id=item_id(SECTION, "lowest_health_file", m.file_path),
                section=SECTION,
                rule="lowest_health_file",
                title_facts={"score": score, "band": band, **_sizes(ctx, m.file_path)},
                locations=(Location(m.file_path),),
                locations_total=1,
                confidence="medium",
                basis="inferred",
                severity="plan",
                effort="M",
                link=Link("health_file", {"path": m.file_path}),
                prompt=PromptRef("first_look_item"),
                fingerprint=fingerprint(band),
                origin=ctx.origin(m.file_path),
            )
        )
    return items


async def _defect_accuracy(ctx: FirstLookContext) -> dict | None:
    from repowise.core.analysis.health.defect_accuracy import compute_defect_accuracy
    from repowise.core.persistence.crud.analysis.health.findings import (
        get_deduction_by_path,
        get_health_findings,
    )

    # The labels, read as the health overview reads them: every open row.
    prior = await get_health_findings(
        ctx.session, ctx.repository_id, biomarker_type="prior_defect", include_unverified=True
    )
    found = compute_defect_accuracy(
        ctx.metrics,
        prior,
        deductions=await get_deduction_by_path(ctx.session, ctx.repository_id),
    )
    if found is None:
        return None
    keep = ("k", "hits", "precision", "base_rate", "lift", "window_days", "scored_files")
    return {k: found[k] for k in keep}


async def collect(ctx: FirstLookContext) -> Collected:
    from repowise.core.persistence.crud.analysis.fix_first import load_fix_first
    from repowise.core.persistence.crud.analysis.queue_counts import unit_counts

    ctx.require("files")
    queue = await load_fix_first(ctx.session, ctx.repository_id, limit=None, verify=False)
    code = _code_items(ctx)
    listed = {i.locations[0].path for i in code}
    items = [*code, *await _fix_items(ctx, queue), *_lowest_files(ctx, listed)]
    # The section's count is Fix first's due items, the one count `repowise
    # health`, get_health and the Fix first card quote; the lowest-health
    # files listed beside them are context, not items to do first.
    facts: dict = {"due": (await unit_counts(ctx.session, ctx.repository_id, "items")).due}
    try:
        async with ctx.session.begin_nested():
            accuracy = await _defect_accuracy(ctx)
        if accuracy is not None:
            facts["defect_accuracy"] = {**accuracy, "basis": "measured"}
    except Exception:  # the headline is optional; the items stand without it
        logger.warning("repo report: defect accuracy unavailable", exc_info=True)
    return Collected(tuple(items), facts)


first_look_sections.register(SECTION, FirstLookSection(SECTION, collect))
