"""/api/repos/{repo_id}/changes — merged changes reconstructed from git, and
``/suspects``, the changes in a window ranked against a symptom."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.attribution import attribution_enabled
from repowise.core.changes.briefing import DEPTHS, SINCE, WINDOW_DAYS
from repowise.core.changes.briefing import Request as BriefingRequest
from repowise.core.changes.briefing import briefing as change_briefing
from repowise.core.changes.collect import (
    build_stored_evidence,
    cached_evidence,
    components_stale,
    evidence_summary,
    keep_outcomes,
    list_needing_attention,
    outcomes_item,
    outcomes_key,
    outcomes_stale,
    save_evidence,
    with_current_components,
    with_item,
)
from repowise.core.changes.evidence import ChangeEvidence, item_line
from repowise.core.changes.record import change_record
from repowise.core.changes.summary import start_if_missing, summaries_for
from repowise.core.persistence import crud
from repowise.core.persistence.crud.issue_links import record_linked_issues
from repowise.core.persistence.database import get_session
from repowise.core.suspects import Symptom
from repowise.core.suspects.index import find_suspects
from repowise.server.auth import read_route
from repowise.server.deps import get_db_session, resolve_request_session_factory, verify_api_key
from repowise.server.routers._history_filters import HistoryParams, history_params
from repowise.server.schemas.changes import (
    ChangeBriefingResponse,
    ChangeEvidenceSummary,
    ChangeListResponse,
    ChangeRecord,
    ChecklistsBuilt,
    SuspectsRequest,
    SuspectsResponse,
    summary_from_record,
)
from repowise.server.schemas.history import PeriodHealthSummaryResponse
from repowise.server.services.history.changes import (
    ChangeInputs,
    change_detail_health,
    change_health,
    change_period_summary,
    narrow_by_health,
)
from repowise.server.services.history.health import (
    current_stamp,
    period_response,
    rollup_response,
)

router = APIRouter(
    prefix="/api/repos",
    tags=["changes"],
    dependencies=[Depends(verify_api_key)],
)

_MAX_PAGE = 200

#: How long a request waits on a checklist build before answering without it
#: (``evidence_building``); the build carries on and keeps its result.
EVIDENCE_WAIT_SECONDS = 15.0

#: One build per change at a time, shared by every request that asks.
#: Keyed by ``(repo, change, "full" | "outcomes")``: a refresh asked while
#: only outcomes are being read starts its own full build.
_BUILDS: dict[tuple[str, str, str], asyncio.Task[ChangeEvidence]] = {}


async def _attribution(session: AsyncSession, repo_id: str) -> bool:
    repo = await crud.get_repository(session, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    return attribution_enabled(repo.local_path)


@router.get("/{repo_id}/changes", response_model=ChangeListResponse)
async def list_changes(
    repo_id: str,
    category: str | None = Query(None, description="One commit category, e.g. fix"),
    shape: str | None = Query(None, description="merge | squash | commit"),
    q: str | None = Query(None, description="Substring of the title, id or a file path"),
    evidence: bool = Query(
        False, description="Add each row's kept checklist status counts; never builds one"
    ),
    needs_attention: bool = Query(
        False, description="Only changes whose kept checklist has an attention item"
    ),
    limit: int = Query(50, ge=1, le=_MAX_PAGE),
    offset: int = Query(0, ge=0),
    params: HistoryParams = Depends(history_params),
    session: AsyncSession = Depends(get_db_session),
) -> ChangeListResponse:
    """A page of changes, newest merged first, each led by what its commits did
    to health. ``since``/``until`` read ``merged_at``; ``delta`` and
    ``touches_hotspot`` judge the change's rollup."""
    attribution = await _attribution(session, repo_id)
    stamp = await current_stamp(session, repo_id)
    where = await narrow_by_health(
        session,
        repo_id,
        _change_filter(params, category=category, shape=shape, q=q),
        stamp,
        delta=params.delta,
        touches_hotspot=params.touches_hotspot,
    )
    if needs_attention:
        rows, total = await list_needing_attention(
            session, repo_id, where, limit=limit, offset=offset
        )
    else:
        rows, total = await crud.list_changes(session, repo_id, where, limit=limit, offset=offset)
    health = await change_health(session, repo_id, [_inputs(r) for r in rows], stamp)
    summaries = await summaries_for(session, repo_id, [r.head_sha for r in rows])
    await _summarise_missing(session, repo_id)
    items = []
    for r in rows:
        record = change_record(r, attribution=attribution, summary=summaries.get(r.head_sha))
        item = summary_from_record(record)
        item.health = rollup_response(health[r.change_id].rollup)
        item.touches_hotspot = health[r.change_id].touches_hotspot
        if evidence:
            summary = evidence_summary(r)
            item.evidence_summary = summary and ChangeEvidenceSummary(**summary)
        items.append(item)
    checklists = None
    if evidence:
        built, changes = await crud.count_checklists_built(session, repo_id, where)
        checklists = ChecklistsBuilt(built=built, changes=changes)
    return ChangeListResponse(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
        attribution=attribution,
        checklists_built=checklists,
    )


async def _summarise_missing(session: AsyncSession, repo_id: str) -> None:
    """Start the background summaries an ``init`` left to its first reader."""
    repo = await crud.get_repository(session, repo_id)
    if repo is not None:
        await start_if_missing(session, repo_id, repo.local_path)


def _change_filter(params: HistoryParams, **narrow: str | None) -> crud.ChangeFilter:
    return crud.ChangeFilter(
        **narrow,
        since=params.since,
        until=params.until,
        author=params.author,
        area=params.area,
    )


def _inputs(row: Any) -> ChangeInputs:
    return ChangeInputs.parse(row.change_id, row.commit_shas_json, row.files_json)


@router.get("/{repo_id}/changes/summary", response_model=PeriodHealthSummaryResponse)
async def changes_summary(
    repo_id: str,
    category: str | None = Query(None, description="One commit category, e.g. fix"),
    params: HistoryParams = Depends(history_params),
    session: AsyncSession = Depends(get_db_session),
) -> PeriodHealthSummaryResponse:
    """A period headline: how many changes made health better, worse, both or
    neither (improvements first), and the findings behind it."""
    await _attribution(session, repo_id)
    summary = await change_period_summary(
        session,
        repo_id,
        _change_filter(params, category=category),
        await current_stamp(session, repo_id),
        delta=params.delta,
        touches_hotspot=params.touches_hotspot,
    )
    return period_response(summary, params.since, params.until)


@router.get("/{repo_id}/changes/briefing", response_model=ChangeBriefingResponse)
async def changes_briefing(
    request: Request,
    repo_id: str,
    window: str = Query("7d", description="7d | 30d | since (with ``since``)"),
    since: str | None = Query(None, description="ISO 8601 start of a ``since`` window"),
    after: str | None = Query(
        None,
        description="A ``since`` window's cursor (``window.cursor`` of an earlier briefing):"
        " the changes stored after it, whatever their merge time; ``since`` is then for display",
    ),
    depth: str = Query("plain", description="plain | technical"),
    session: AsyncSession = Depends(get_db_session),
) -> ChangeBriefingResponse:
    """What changed in a window, its components ranked against each other.

    Answers at once with what is ready. Structure still to read and prose
    still to write carry on in the background: ``coverage.structure_pending``
    and ``prose_status: "writing"`` say so, and a later request reads them.
    """
    if window not in (*WINDOW_DAYS, SINCE):
        raise HTTPException(
            status_code=422, detail=f"window must be one of {[*WINDOW_DAYS, SINCE]}"
        )
    if depth not in DEPTHS:
        raise HTTPException(status_code=422, detail=f"depth must be one of {list(DEPTHS)}")
    start = _when(since, "since")
    if (start is None) == (window == SINCE):
        raise HTTPException(
            status_code=422, detail="a since window needs since, and since needs window=since"
        )
    try:
        req = BriefingRequest(window=window, since=start, depth=depth, after=after)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    repo = await crud.get_repository(session, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    # The prose is written over the change summaries: start the ones an init
    # left missing, and the prose waits for that run (not written twice).
    await start_if_missing(session, repo_id, repo.local_path)
    out = await change_briefing(
        resolve_request_session_factory(request), repo_id, repo.local_path, req
    )
    if out is None:
        raise HTTPException(status_code=404, detail="No changes indexed")
    return ChangeBriefingResponse(**out)


@router.get("/{repo_id}/changes/{change_id}", response_model=ChangeRecord)
async def get_change(
    request: Request,
    repo_id: str,
    change_id: str,
    evidence: bool = Query(
        False, description="Include the evidence checklist (built on first read, then kept)"
    ),
    refresh: bool = Query(False, description="Rebuild the evidence checklist"),
    session: AsyncSession = Depends(get_db_session),
) -> ChangeRecord:
    """One change by id (``pr-123``), or the change that landed a commit sha."""
    attribution = await _attribution(session, repo_id)
    row = await crud.get_change(session, repo_id, change_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Change not found")
    summary = (await summaries_for(session, repo_id, [row.head_sha])).get(row.head_sha)
    if summary is None:
        await _summarise_missing(session, repo_id)
    record = change_record(row, attribution=attribution, summary=summary)
    record["headline"] = (summary or {}).get("headline")
    record["metadata"]["linked_issues"] = await record_linked_issues(session, repo_id, record)
    record["health"], record["touches_hotspot"] = await change_detail_health(
        session, repo_id, _inputs(row), await current_stamp(session, repo_id)
    )
    if evidence:
        kept = None if refresh else cached_evidence(row)
        repo = await crud.get_repository(session, repo_id)
        # A kept checklist is current but for ``outcomes``, which follows HEAD,
        # and components, which follow the catalog.
        task = None
        factory = resolve_request_session_factory(request)
        if kept is None:
            task = _build(factory, repo_id, row.change_id, repo.local_path)
        elif await outcomes_stale(repo.local_path, kept) or await components_stale(
            repo.local_path, kept
        ):
            task = _build(factory, repo_id, row.change_id, repo.local_path, kept)
        if task is not None:
            try:
                kept = await asyncio.wait_for(asyncio.shield(task), EVIDENCE_WAIT_SECONDS)
            except TimeoutError:
                record["evidence_building"] = True
        if kept is not None:
            wire = kept.to_dict()
            for item in wire["items"]:
                item["line"] = item_line(item)
            record["evidence"] = wire
    return ChangeRecord(**record, commit_count=len(record["commits"]))


def _build(
    factory: Any, repo_id: str, change_id: str, root: str, kept: ChangeEvidence | None = None
) -> asyncio.Task[ChangeEvidence]:
    """The running build for this change, or a new one; a finished build leaves the map.

    Without *kept* the whole checklist is built. With it only its outcomes are
    read again, unless a full build is already running, which reads them too.
    """
    full = (repo_id, change_id, "full")
    if kept is not None and full in _BUILDS:
        return _BUILDS[full]
    key = full if kept is None else (repo_id, change_id, "outcomes")
    task = _BUILDS.get(key)
    if task is None:
        job = (
            _build_and_keep(factory, repo_id, change_id, root)
            if kept is None
            else _outcomes_and_keep(factory, repo_id, change_id, root, kept)
        )
        task = asyncio.create_task(job)
        _BUILDS[key] = task
        task.add_done_callback(lambda _t: _BUILDS.pop(key, None))
    return task


async def _build_and_keep(factory: Any, repo_id: str, change_id: str, root: str) -> ChangeEvidence:
    """Build outside any write, then keep the result in a short transaction of its own."""
    async with get_session(factory) as session:
        row = await crud.get_change(session, repo_id, change_id)
        evidence = await build_stored_evidence(session, repo_id, root, row)
    async with get_session(factory) as session:
        await save_evidence(session, repo_id, change_id, evidence)
    return evidence


async def _outcomes_and_keep(
    factory: Any, repo_id: str, change_id: str, root: str, kept: ChangeEvidence
) -> ChangeEvidence:
    """Read the outcomes item, then merge only it into what is stored by then;
    then resolve components again if the catalog changed."""
    key = await outcomes_key(root)
    async with get_session(factory) as session:
        row = await crud.get_change(session, repo_id, change_id)
        item = await outcomes_item(session, repo_id, root, row, key)
    async with get_session(factory) as session:
        merged = await keep_outcomes(session, repo_id, change_id, item)
    async with get_session(factory) as session:
        row = await crud.get_change(session, repo_id, change_id)
        current = merged or with_item(kept, item)
        if row is None:  # deleted meanwhile
            return current
        return await with_current_components(session, repo_id, root, row, current)


def _when(value: str | None, field: str) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=422, detail=f"{field} is not an ISO 8601 time") from None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


@router.post("/{repo_id}/suspects", response_model=SuspectsResponse)
@read_route
async def rank_suspects(
    repo_id: str,
    body: SuspectsRequest,
    session: AsyncSession = Depends(get_db_session),
) -> SuspectsResponse:
    """The changes merged in a window, ranked against a symptom, with each row's evidence.

    An order to read changes in, never a cause or a probability.
    """
    repo = await crud.get_repository(session, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    if not (body.symptom.strip() or body.files or body.trace.strip()):
        raise HTTPException(status_code=422, detail="Give a symptom, files or a trace")
    until = _when(body.until, "until")
    got = await find_suspects(
        session,
        repo_id,
        repo.local_path,
        Symptom(text=body.symptom, files=tuple(body.files), trace=body.trace, at=until),
        since=_when(body.since, "since"),
        until=until,
        limit=body.limit,
    )
    return SuspectsResponse(**got)
