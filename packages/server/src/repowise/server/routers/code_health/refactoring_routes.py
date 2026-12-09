"""Health work/triage queue (impact / effort).

The legacy URL is retained for compatibility; these file-level findings are
not structured refactoring plans.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from fastapi import Depends, HTTPException, Query
from sqlalchemy import extract, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.finding_registry import label_previews
from repowise.core.analysis.health.impact_effort import (
    WORK_QUEUE_SORTS,
    build_impact_effort,
    fix_first_marks,
    work_queue_targets,
)
from repowise.core.analysis.health.scope import parse_scope
from repowise.core.analysis.health.scoring import ZERO_IMPACT_DIMENSIONS
from repowise.core.persistence import crud
from repowise.core.persistence.crud.analysis.fix_first import load_fix_first
from repowise.core.persistence.crud.analysis.health import health_exclude_spec
from repowise.core.persistence.index_cache import IndexStampCache
from repowise.core.persistence.models import HealthFinding
from repowise.server.deps import get_db_session
from repowise.server.schemas import HealthWorkQueueResponse, ImpactEffortResponse

from ._router import router
from .counts import CountsQuery, project
from .file_filters import FAILING_DESCRIPTION, hotspot_paths, metric_filter
from .scope import ScopeQuery, narrow
from .statuses import STATUS_FILTER_DESCRIPTION, parse_status_filter


@dataclass(frozen=True, slots=True)
class QueueFilters:
    """The narrowing the work queue and its impact / effort plane share."""

    module: str | None
    biomarker: str | None
    min_severity: str | None
    severity: str | None
    dimension: str | None
    status: str
    search: str | None
    only_hotspots: bool
    only_untested: bool
    only_failing: bool
    max_effort: str | None
    scope: str
    counts: str


def queue_filters(
    module: str | None = Query(None, description="Filter to files in this module path"),
    biomarker: str | None = Query(None, description="Filter to one biomarker type"),
    min_severity: str | None = Query(None, description="Severity floor"),
    severity: str | None = Query(
        None, description="Exact severities, comma-separated. Overrides min_severity."
    ),
    dimension: str | None = Query(
        None, description="defect | maintainability | performance | advisory"
    ),
    status: str = Query("open", description=STATUS_FILTER_DESCRIPTION),
    search: str | None = Query(None, description="Substring filter on file_path"),
    only_hotspots: bool = Query(False),
    only_untested: bool = Query(False),
    only_failing: bool = Query(False, description=FAILING_DESCRIPTION),
    max_effort: str | None = Query(None, description="S | M | L | XL"),
    scope: str = ScopeQuery,
    counts: str = CountsQuery,
) -> QueueFilters:
    return QueueFilters(
        module=module,
        biomarker=biomarker,
        min_severity=min_severity,
        severity=severity,
        dimension=dimension,
        status=status,
        search=search,
        only_hotspots=only_hotspots,
        only_untested=only_untested,
        only_failing=only_failing,
        max_effort=max_effort,
        scope=scope,
        counts=counts,
    )


async def _load_queue_rows(
    session: AsyncSession, repo_id: str, q: QueueFilters
) -> tuple[dict[str, Any], list[Any]]:
    """The metrics the file-level filters keep, by path, and the findings read."""
    metrics = await crud.get_health_metrics(session, repo_id)
    # As the findings list does, so a row's count and the list behind it agree:
    # the zero-impact dimensions stay out of the ranking, and naming one thing
    # -- here a marker -- takes the caller out of that ranking and returns it.
    # The marker options come from the unfiltered breakdown, so without this
    # every advisory and performance marker in that menu matches nothing.
    findings = await crud.get_health_findings(
        session,
        repo_id,
        dimension=q.dimension,
        status=parse_status_filter(q.status),
        exclude_dimensions=(
            tuple(sorted(ZERO_IMPACT_DIMENSIONS)) if q.biomarker is None else None
        ),
        # The queue counts history-only files itself (``history_only_excluded``)
        # and ``history=include`` lists them, so it reads history markers.
        hold_history=False,
    )
    metrics, findings = narrow(q.scope, metrics, findings)
    metrics, findings, _unscored = project(q.counts, metrics, findings)

    keep_metric = metric_filter(
        search=q.search,
        module=q.module,
        only_hotspots=q.only_hotspots,
        only_untested=q.only_untested,
        only_failing=q.only_failing,
        hotspots=await hotspot_paths(session, repo_id) if q.only_hotspots else None,
    )
    return {m.file_path: m for m in metrics if keep_metric(m)}, findings


# The work queue and its impact / effort plane ask for the same targets at
# once (the Findings tab loads both), and each built them from every finding of
# the repository. They are kept per index state and per state of the findings
# table, which a triage or status change moves without moving the index.
_targets = IndexStampCache(16)
# One build per repository at a time, so the two concurrent asks build once.
_locks: dict[str, asyncio.Lock] = {}


def clear_queue_target_cache() -> None:
    _targets.clear()
    # A lock is bound to the loop that first waited on it.
    _locks.clear()


async def _findings_state(session: AsyncSession, repo_id: str) -> tuple[Any, ...]:
    """What moves when any finding of *repo_id* is added, removed or changed.

    A delete moves the count. Every update sets the row's ``updated_at``
    (``onupdate``) later than it was, so the sum of those times grows even when
    the newest time stays put (a write that commits after a later one, or two
    writes inside one second). The open count and impact total move with a
    triage or a judgement on their own.
    """
    f = HealthFinding
    row = await session.execute(
        select(
            func.count(),
            func.max(f.updated_at),
            func.sum(_seconds(session, f.updated_at)),
            func.count().filter(f.status == "open"),
            func.sum(f.health_impact),
        ).where(f.repository_id == repo_id)
    )
    return tuple(row.one())


def _seconds(session: AsyncSession, column: Any) -> Any:
    """*column* in seconds from a recent origin, sub-second on every backend.

    SQLite's ``extract`` drops the fraction, so it reads ``julianday``. The
    origin keeps the sum of ~20k rows inside a double's exact range.
    """
    if session.bind is not None and session.bind.dialect.name == "sqlite":
        return (func.julianday(column) - _JULIAN_ORIGIN) * 86_400
    return extract("epoch", column) - _EPOCH_ORIGIN


#: 2026-01-01 as a Julian day and as Unix seconds.
_JULIAN_ORIGIN = 2_461_041.5
_EPOCH_ORIGIN = 1_767_225_600


async def _state_key(
    session: AsyncSession, repo_id: str, q: QueueFilters, history: str
) -> tuple[Any, ...]:
    state = (await _findings_state(session, repo_id), await _exclude_patterns(session, repo_id))
    return await _targets.key(session, repo_id, *state, q, history)


async def _exclude_patterns(session: AsyncSession, repo_id: str) -> tuple[str, ...]:
    """The exclude rules the findings read applies: settings and config.yaml,
    neither of which moves the index stamp."""
    spec = await health_exclude_spec(session, repo_id)
    return tuple(str(p.pattern) for p in spec.patterns) if spec is not None else ()


async def _build_targets(
    session: AsyncSession, repo_id: str, q: QueueFilters, history: str
) -> tuple[list[dict], int]:
    metric_by_path, findings = await _load_queue_rows(session, repo_id, q)
    return work_queue_targets(
        metric_by_path,
        findings,
        biomarker=q.biomarker,
        severity=q.severity,
        min_severity=q.min_severity,
        max_effort=q.max_effort,
        history=history,
    )


async def _queue_targets(
    session: AsyncSession, repo_id: str, q: QueueFilters, *, history: str
) -> tuple[list[dict], int]:
    """Every work item the filters keep, unsorted, and the history-only count.

    The list is a fresh one per call; its rows are shared and never mutated.
    """
    repo = await crud.get_repository(session, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    if q.only_hotspots:
        # Git metadata decides it, which no part of the key follows.
        return await _build_targets(session, repo_id, q, history)

    key = await _state_key(session, repo_id, q, history)
    if key in _targets:
        return _served(_targets.get(key))
    async with _locks.setdefault(repo_id, asyncio.Lock()):
        if key in _targets:
            return _served(_targets.get(key))
        built = await _build_targets(session, repo_id, q, history)
        # Kept only when nothing it read moved while it was built (a triage, an
        # edited exclude rule); otherwise it answers this request alone.
        # Ceiling: an exclude rule added and removed again inside one build is
        # not seen; the next findings write or index run replaces the entry.
        if await _state_key(session, repo_id, q, history) == key:
            # Older states go; other filters over this state stay.
            _targets.drop_repo_except(repo_id, key[: len(key) - 2])
            _targets.remember(key, (tuple(built[0]), built[1]))
        return built


def _served(entry: tuple[tuple[dict, ...], int]) -> tuple[list[dict], int]:
    """A fresh list over the kept rows, which no caller mutates."""
    rows, history_only = entry
    return list(rows), history_only


_HISTORY_QUERY = Query(
    "exclude",
    pattern="^(exclude|include)$",
    description=(
        "exclude (default) leaves out files whose only findings are history "
        "markers: context, not work an edit can do. include keeps them."
    ),
)


@router.get(
    "/api/repos/{repo_id}/health/refactoring-targets",
    response_model=HealthWorkQueueResponse,
)
async def health_work_queue(
    repo_id: str,
    limit: int = Query(200, ge=1, le=500),
    offset: int = Query(0, ge=0),
    sort: str = Query(
        "impact_per_effort", pattern="^(impact_per_effort|total_impact|score|finding_count)$"
    ),
    history: str = _HISTORY_QUERY,
    filters: QueueFilters = Depends(queue_filters),
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Health work items ranked by impact / effort.

    A target carries its *primary* finding plus ``finding_count``, not the
    findings themselves. Serializing every file's full finding list here cost
    1.8 MB at the default ``limit=200`` (2.9 MB at 500) to render a list that
    shows none of it — the work was done for all ~2,400 files with findings,
    before the ``[:limit]`` slice, and ~90% was then discarded. The two
    consumers both sit behind a click and fetch what they need from
    ``GET /health/findings?file_path=``.
    """
    targets, history_only = await _queue_targets(session, repo_id, filters, history=history)
    targets.sort(key=WORK_QUEUE_SORTS[sort])
    # Both counts, because the view lists files but triages findings: "50 of
    # 812 files" alone leaves the size of the work unsaid.
    return {
        "targets": label_previews(
            "health", targets[offset : offset + limit], kind="primary_biomarker"
        ),
        "total": len(targets),
        "finding_total": sum(t["finding_count"] for t in targets),
        "history_only_excluded": history_only,
        "offset": offset,
        "limit": limit,
    }


@router.get(
    "/api/repos/{repo_id}/health/impact-effort",
    response_model=ImpactEffortResponse,
)
async def health_impact_effort(
    repo_id: str,
    filters: QueueFilters = Depends(queue_filters),
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Every file the work queue's filters keep, placed by effort and gain.

    The whole filtered set, not a page, so the plane and the queue's header
    count describe the same files. History-only files are always left out:
    nothing in their code can be changed to recover the health they cost.
    """
    targets, history_only = await _queue_targets(session, repo_id, filters, history="exclude")
    paths = [t["file_path"] for t in targets]
    opportunities: list[Any] = []
    if paths:
        opportunities, _n = await crud.list_refactoring_opportunities(
            session, repo_id, file_paths=paths, limit=len(paths)
        )
    # The Fix-first card on the same page builds this queue too, so this is
    # normally a cache hit. Only the items it shows are marked on the plane.
    queue = await load_fix_first(
        session,
        repo_id,
        scope="production" if parse_scope(filters.scope) == "production" else "all",
    )
    plane = build_impact_effort(targets, opportunities, fix_first_marks(queue.items))
    return {**plane.as_dict(), "history_only_excluded": history_only}
