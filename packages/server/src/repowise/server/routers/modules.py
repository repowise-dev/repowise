"""/api/repos/{repo_id}/modules — Module Health endpoints.

Per-module rollups of ownership, churn, dead-code, docs, and decisions.
No core ingestion changes.
"""

from __future__ import annotations

from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.persistence.crud.decision_private import servable_rows
from repowise.core.persistence.models import DecisionRecord
from repowise.server.deps import cross_repo_cut_inputs, get_db_session, verify_api_key
from repowise.server.schemas import (
    GoverningDecisionRef,
    ModuleHealthDetail,
    ModuleHealthOwner,
    ModuleHealthSummary,
    Paginated,
)
from repowise.server.services.module_health import (
    aggregate_modules,
    build_single_file_health,
    detail_extras,
    summarize,
)

router = APIRouter(
    prefix="/api/repos",
    tags=["modules"],
    dependencies=[Depends(verify_api_key)],
)


@router.get(
    "/{repo_id}/modules/health",
    response_model=Paginated[ModuleHealthSummary],
)
async def list_module_health(
    repo_id: str,
    request: Request,
    sort: str = Query(
        "health_score", description="health_score | hotspot_count | dead_code_lines | file_count"
    ),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_db_session),
) -> Paginated[ModuleHealthSummary]:
    accs = await aggregate_modules(session, repo_id, cross_repo_cut_inputs(request, repo_id))
    rows = [ModuleHealthSummary(**summarize(a)) for a in accs.values()]

    # Default ascending for health_score (worst first); descending for others.
    if sort == "health_score":
        rows.sort(key=lambda r: r.health_score)
    elif sort == "hotspot_count":
        rows.sort(key=lambda r: r.hotspot_count, reverse=True)
    elif sort == "dead_code_lines":
        rows.sort(key=lambda r: r.dead_code_lines, reverse=True)
    elif sort == "file_count":
        rows.sort(key=lambda r: r.file_count, reverse=True)

    total = len(rows)
    page = rows[offset : offset + limit]
    next_offset = offset + limit if offset + limit < total else None
    return Paginated[ModuleHealthSummary](
        items=page,
        total=total,
        has_more=next_offset is not None,
        next_offset=next_offset,
    )


async def _decision_refs(
    session: AsyncSession, repo_id: str, decision_ids: list[str]
) -> list[GoverningDecisionRef]:
    """Hydrate decision ids into title-bearing refs (UUIDs are unreadable)."""
    if not decision_ids:
        return []
    rows = (
        (
            await session.execute(
                select(DecisionRecord).where(
                    DecisionRecord.repository_id == repo_id,
                    DecisionRecord.id.in_(decision_ids),
                    await servable_rows(session),
                )
            )
        )
        .scalars()
        .all()
    )
    by_id = {d.id: d for d in rows}
    refs: list[GoverningDecisionRef] = []
    for did in decision_ids:
        d = by_id.get(did)
        refs.append(
            GoverningDecisionRef(
                id=did,
                title=d.title if d else did,
                status=d.status if d else "unknown",
            )
        )
    return refs


@router.get(
    "/{repo_id}/modules/health/{module_path:path}",
    response_model=ModuleHealthDetail,
)
async def get_module_health(
    repo_id: str,
    module_path: str,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> ModuleHealthDetail:
    from repowise.server.services.module_health import top_level_module

    cut = cross_repo_cut_inputs(request, repo_id)
    accs = await aggregate_modules(session, repo_id, cut)
    decoded = unquote(module_path)

    # 1. Exact module match
    acc = accs.get(decoded)
    if acc is not None:
        base = summarize(acc)
        extras = detail_extras(acc)
        return ModuleHealthDetail(
            **base,
            owners=[ModuleHealthOwner(**o) for o in extras["owners"]],
            top_hotspots=extras["top_hotspots"],
            governing_decisions=await _decision_refs(
                session, repo_id, extras["governing_decisions"]
            ),
            contributor_count=extras["contributor_count"],
        )

    # 2. Single-file health from individual DB rows
    single = await build_single_file_health(session, repo_id, decoded, cut)
    if single is not None:
        owners = single.pop("owners")
        top_hotspots = single.pop("top_hotspots")
        governing_decisions = single.pop("governing_decisions")
        contributor_count = single.pop("contributor_count")
        return ModuleHealthDetail(
            **single,
            owners=[ModuleHealthOwner(**o) for o in owners],
            top_hotspots=top_hotspots,
            governing_decisions=await _decision_refs(session, repo_id, governing_decisions),
            contributor_count=contributor_count,
        )

    # 3. Parent module fallback
    acc = accs.get(top_level_module(decoded))
    if acc is not None:
        base = summarize(acc)
        extras = detail_extras(acc)
        return ModuleHealthDetail(
            **base,
            owners=[ModuleHealthOwner(**o) for o in extras["owners"]],
            top_hotspots=extras["top_hotspots"],
            governing_decisions=await _decision_refs(
                session, repo_id, extras["governing_decisions"]
            ),
            contributor_count=extras["contributor_count"],
        )

    raise HTTPException(status_code=404, detail="Module not found")
