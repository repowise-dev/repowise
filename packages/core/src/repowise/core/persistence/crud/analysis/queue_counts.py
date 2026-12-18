"""The count vocabulary of each queue unit, read from the stored judgements.

Findings, performance causes and refactoring plans each carry their judgement
(``models.QueueVerdict``), so their counts are one grouped read. Fix first
items count from the stored queue. Every surface reads these, so a number
means the same thing in the CLI, MCP, REST and the web UI.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal, get_args

from sqlalchemy import func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.finding_registry import GateLayer
from repowise.core.analysis.health.perf.opportunities import PERFORMANCE_MODEL_VERSION
from repowise.core.analysis.health.queue.counts import (
    NOT_JUDGED,
    OBSERVATION,
    QueueCounts,
    queue_counts,
)

from ...models import HealthFinding, PerformanceOpportunity, RefactoringOpportunity
from .fix_first import (
    load_fix_first,
    open_opportunities,
    queue_findings,
    stored_item_counts,
    unjudged,
)
from .performance import agent_hidden
from .shown import gated_counts, ungated

Unit = Literal["findings", "causes", "plans", "items"]
#: One noun per unit, in the order surfaces list them.
UNITS: tuple[Unit, ...] = get_args(Unit)
#: The units whose rows carry a stored judgement.
JudgedUnit = Literal["findings", "causes", "plans"]


#: The gate layer and gated-kind column of each judged unit's rows.
_GATE_LAYERS: dict[str, tuple[GateLayer, str]] = {
    "findings": ("health", "biomarker_type"),
    "causes": ("performance", "biomarker_type"),
    "plans": ("refactoring", "lead_refactoring_type"),
}


def _population(unit: str, repo_id: str) -> tuple[Any, Any]:
    if unit == "findings":
        return HealthFinding, queue_findings(repo_id)
    if unit == "causes":
        p = PerformanceOpportunity
        return p, (
            (p.repository_id == repo_id)
            & (p.status == "open")
            & (p.performance_model_version == PERFORMANCE_MODEL_VERSION)
            # An observation is no unit: not served, and not gated either.
            & or_(p.queue_reason.is_(None), p.queue_reason != OBSERVATION)
        )
    return RefactoringOpportunity, open_opportunities(repo_id)


async def any_unjudged(session: AsyncSession, repo_id: str, unit: JudgedUnit) -> bool:
    """Whether an open unit has no stored judgement yet. A default queue
    then reads its rule live rather than filtering on the column."""
    return await unjudged(session, *_population(unit, repo_id))


async def unit_counts(
    session: AsyncSession,
    repo_id: str,
    unit: Unit,
    *,
    shown: int = 0,
    file_paths: Sequence[str] | None = None,
    include_unverified: bool = False,
    include_measured_hotspots: bool = True,
) -> QueueCounts:
    """``unit``'s counts over its open inventory, in ``file_paths`` when named.

    List filters (type, effort, context) never narrow these: the counts say
    where a list sits in the whole queue, and ``shown`` is what it carries.
    Rows a language gate holds back count once, in ``gated``, unless
    ``include_unverified`` serves them. Fix first items are counted over the
    whole repository only: their exclusions carry no file, so ``file_paths``
    is refused for them, and no gate applies to them.
    """
    if unit == "items":
        if file_paths is not None:
            raise ValueError("Fix first items are counted repository-wide only")
        stored = await stored_item_counts(session, repo_id)
        if stored is not None:
            return QueueCounts(**{**stored, "shown": shown})
        # Ceiling: a store with no counts row (written before it existed, or
        # its snapshot write failed) builds the queue once; the next index
        # stores the counts.
        return (await load_fix_first(session, repo_id, limit=None)).counts(shown)
    model, population = _population(unit, repo_id)
    scoped = model.file_path.in_(list(file_paths)) if file_paths is not None else true()
    if unit == "causes" and not include_measured_hotspots:
        # The agent surface counts no measured hotspot it leaves out.
        scoped = scoped & ~agent_hidden(model)
    layer, kind = _GATE_LAYERS[unit]
    kind_col = getattr(model, kind)
    served = ungated(layer, model.file_path, kind_col, include_unverified=include_unverified)
    if unit == "plans" and await any_unjudged(session, repo_id, "plans"):
        groups = await _live_plan_groups(session, repo_id, population, scoped, served)
    else:
        rows = await session.execute(
            select(model.queue_eligible, model.queue_reason, model.queue_tier, func.count())
            .where(population, scoped, served)
            .group_by(model.queue_eligible, model.queue_reason, model.queue_tier)
        )
        groups = [
            (NOT_JUDGED if eligible is None else None if eligible else reason, tier, n)
            for eligible, reason, tier, n in rows.all()
        ]
    gated = await gated_counts(
        session,
        layer,
        model,
        population,
        scoped,
        kind_col=kind_col,
        include_unverified=include_unverified,
    )
    return queue_counts(groups, shown, gated=sum(cell["count"] for cell in gated.values()))


async def _live_plan_groups(
    session: AsyncSession, repo_id: str, population: Any, scoped: Any, served: Any
) -> list[tuple[str | None, str | None, int]]:
    """The plans' ``(reason, tier, n)`` groups on a store whose plans are not
    all judged: eligible are the ones the live Fix first queue takes, at its
    tier, as the refactoring list's ``fix_first`` scope reads them; the rest
    are not judged.

    Ceiling: builds the queue once per store write (it is cached); the next
    index stores every plan's judgement and the grouped read replaces this.
    """
    queue = await load_fix_first(session, repo_id, limit=None, verify=False)
    tiers = {i.source.opportunity_id: i.tier for i in queue.items if i.kind == "refactor"}
    o = RefactoringOpportunity
    ids = (
        await session.execute(select(o.opportunity_id).where(population, scoped, served))
    ).scalars()
    groups: dict[tuple[str | None, str | None], int] = {}
    for opportunity_id in ids:
        key = (None, tiers[opportunity_id]) if opportunity_id in tiers else (NOT_JUDGED, None)
        groups[key] = groups.get(key, 0) + 1
    return [(reason, tier, n) for (reason, tier), n in groups.items()]


async def all_unit_counts(
    session: AsyncSession,
    repo_id: str,
    *,
    shown: dict[str, int] | None = None,
    include_unverified: bool = False,
) -> dict[str, dict[str, Any]]:
    """Every unit's counts, by noun, for a surface that reports them together."""
    out: dict[str, dict[str, Any]] = {}
    for unit in UNITS:
        counts = await unit_counts(
            session,
            repo_id,
            unit,
            shown=(shown or {}).get(unit, 0),
            include_unverified=include_unverified,
        )
        out[unit] = counts.as_dict()
    return out


__all__ = ["UNITS", "JudgedUnit", "Unit", "all_unit_counts", "any_unjudged", "unit_counts"]
