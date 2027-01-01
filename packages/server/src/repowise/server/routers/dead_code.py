"""/api/repos/{repo_id}/dead-code — Dead code findings endpoints."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.dead_code.risk_factors import LIST_FLOOR
from repowise.core.analysis.dead_code.serving import (
    EVERYTHING_STORED,
    TIER_FLOORS,
    FindingFilters,
    ServedFinding,
    finding_order,
    serve_findings,
    split_production,
    tier_of,
)
from repowise.core.persistence import crud
from repowise.core.persistence.crud.analysis.dead_code import finding_origins
from repowise.server.deps import (
    cross_repo_cut_inputs,
    get_db_session,
    may_reach_object_repo,
    verify_api_key,
)
from repowise.server.routers._unverified import UnverifiedQuery
from repowise.server.schemas import (
    DeadCodeAnalyzeResponse,
    DeadCodeFindingResponse,
    DeadCodePatchRequest,
    DeadCodeSummaryResponse,
)
from repowise.server.services.analysis_ran_at import dead_code_analyzed_at

router = APIRouter(
    tags=["dead-code"],
    dependencies=[Depends(verify_api_key)],
)


def _response(f: ServedFinding) -> DeadCodeFindingResponse:
    response = DeadCodeFindingResponse.from_orm(f)
    if f.cross_repo_note:
        # Evidence is the list the finding's signals already render from.
        response.evidence.append(f.cross_repo_note)
    return response


@router.get(
    "/api/repos/{repo_id}/dead-code",
    response_model=list[DeadCodeFindingResponse],
)
async def list_dead_code(
    repo_id: str,
    request: Request,
    kind: str | None = Query(None, description="Filter by finding kind"),
    min_confidence: float | None = Query(
        None,
        ge=0.0,
        le=1.0,
        description=(
            f"Open findings start at {LIST_FLOOR}, the list; {EVERYTHING_STORED} adds those that "
            "need a look. Another status returns every finding with it."
        ),
    ),
    tier: Literal["high", "medium", "low"] | None = Query(
        None, description="One tier only; low is the findings that need a look."
    ),
    status: str = Query("open"),
    safe_only: bool = Query(False),
    limit: int = Query(100, ge=1, le=500),
    include_unverified: bool = UnverifiedQuery,
    session: AsyncSession = Depends(get_db_session),
) -> list[DeadCodeFindingResponse]:
    """List dead code findings for a repository."""
    # No SQL floor: a request for everything stored includes the rows a cut lowered.
    rows = await crud.get_dead_code_findings(
        session,
        repo_id,
        kind=kind,
        status=status,
        include_unverified=include_unverified,
    )
    if tier == "low":
        min_confidence = TIER_FLOORS["low"]
    elif min_confidence is None:
        min_confidence = LIST_FLOOR if status == "open" else EVERYTHING_STORED
    filters = FindingFilters(
        kind=None,
        safe_only=safe_only,
        min_confidence=min_confidence,
        directory=None,
        owner=None,
        fold=status == "open",
    )
    findings = serve_findings(rows, **cross_repo_cut_inputs(request, repo_id), filters=filters)
    # Production code only, as the summary counts it.
    findings, _outside = split_production(
        findings, await finding_origins(session, repo_id, findings)
    )
    if tier:
        findings = [f for f in findings if tier_of(f.confidence) == tier]
    findings.sort(key=finding_order)
    return [_response(f) for f in findings[:limit]]


@router.post(
    "/api/repos/{repo_id}/dead-code/analyze",
    response_model=DeadCodeAnalyzeResponse,
    status_code=202,
)
async def analyze_dead_code(
    repo_id: str,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Trigger a fresh dead code analysis.

    Runs an index-only pipeline job (no LLM work) — dead-code detection is
    part of the analysis stage, so a re-index refreshes the findings. Returns
    202 with the job id; poll or stream it like any other job.
    """
    from sqlalchemy import select

    from repowise.core.persistence.models import GenerationJob
    from repowise.server.routers.repos import (
        _launch_job_task,
        _refuse_when_indexing_is_external,
    )

    repo = await crud.get_repository(session, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    _refuse_when_indexing_is_external()

    active = await session.execute(
        select(GenerationJob.id)
        .where(GenerationJob.repository_id == repo_id)
        .where(GenerationJob.status.in_(["pending", "running"]))
        .limit(1)
    )
    if active.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=409, detail="A job is already in progress for this repository"
        )

    job = await crud.upsert_generation_job(
        session,
        repository_id=repo_id,
        status="pending",
        config={"mode": "index_only", "source": "dead_code_analyze"},
    )
    # Commit so the background task's separate session can see the row.
    await session.commit()
    _launch_job_task(request, job.id, repo_id)
    return {"job_id": job.id, "status": "accepted", "repository_id": repo_id}


@router.get(
    "/api/repos/{repo_id}/dead-code/summary",
    response_model=DeadCodeSummaryResponse,
)
async def dead_code_summary(
    repo_id: str,
    request: Request,
    include_unverified: bool = UnverifiedQuery,
    session: AsyncSession = Depends(get_db_session),
) -> DeadCodeSummaryResponse:
    """Get aggregate dead code statistics for a repository."""
    summary = await crud.get_dead_code_summary(
        session, repo_id, include_unverified=include_unverified, **cross_repo_cut_inputs(request, repo_id)
    )
    analyzed_at = await dead_code_analyzed_at(session, repo_id)
    return DeadCodeSummaryResponse(**summary, analyzed_at=analyzed_at)


@router.patch("/api/dead-code/{finding_id}", response_model=DeadCodeFindingResponse)
async def resolve_finding(
    finding_id: str,
    body: DeadCodePatchRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> DeadCodeFindingResponse:
    """Update the status of a dead code finding."""
    valid_statuses = {"acknowledged", "resolved", "false_positive", "open"}
    if body.status not in valid_statuses:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid status. Must be one of: {sorted(valid_statuses)}",
        )

    finding = await crud.update_dead_code_status(session, finding_id, body.status, body.note)
    # Raising rolls the update back.
    if finding is None or not await may_reach_object_repo(request, session, finding.repository_id):
        raise HTTPException(status_code=404, detail="Finding not found")
    repo_id = finding.repository_id
    return _response(serve_findings([finding], **cross_repo_cut_inputs(request, repo_id))[0])
