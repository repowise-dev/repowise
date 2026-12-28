"""/api/repos/{repo_id}/external-systems — the dependency registry.

The ``external_systems`` table (populated by the manifest parsers during
ingestion) previously only fed the C4 L1 boundary. This endpoint exposes the
full registry — category, ecosystem, version, dev/prod split and the manifest
each dependency was declared in — for the Architecture Dependencies view.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.external_systems import build_registry
from repowise.core.persistence.models import ExternalSystem
from repowise.server.deps import get_db_session, verify_api_key
from repowise.server.routers._local_git import local_repo_path
from repowise.server.schemas.external_systems import (
    ExternalSystemImportingFilesResponse,
    ExternalSystemRelationshipGraphResponse,
    ExternalSystemsResponse,
    ExternalSystemsSummaryResponse,
    PackageAdvisoriesResponse,
    PackageUsageResponse,
)
from repowise.server.services.external_system_relationships import (
    DEFAULT_FILE_LIMIT,
    DEFAULT_RELATIONSHIP_EDGE_LIMIT,
    DEFAULT_RELATIONSHIP_NODE_LIMIT,
    MAX_FILE_LIMIT,
    MAX_RELATIONSHIP_EDGE_LIMIT,
    MAX_RELATIONSHIP_NODE_LIMIT,
    build_external_system_importing_files,
    build_external_system_relationship_graph,
)
from repowise.server.services.external_systems import (
    MAX_SUMMARY_LIMIT,
    build_external_systems_summary,
)

router = APIRouter(
    prefix="/api/repos",
    tags=["external-systems"],
    dependencies=[Depends(verify_api_key)],
)


@router.get(
    "/{repo_id}/external-systems/summary",
    response_model=ExternalSystemsSummaryResponse,
)
async def summarize_external_systems(
    repo_id: str,
    scope: Literal["primary", "all"] = "primary",
    limit: int = Query(default=200, ge=1, le=MAX_SUMMARY_LIMIT),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_db_session),
) -> ExternalSystemsSummaryResponse:
    """Canonical packages joined to already-persisted import evidence."""
    return await build_external_systems_summary(
        session, repo_id, scope=scope, limit=limit, offset=offset
    )


@router.get(
    "/{repo_id}/external-systems/{package_key:path}/usage",
    response_model=PackageUsageResponse,
)
async def external_system_usage(
    repo_id: str,
    package_key: str,
    session: AsyncSession = Depends(get_db_session),
) -> PackageUsageResponse:
    """Where a package is imported; *package_key* is ``ecosystem:name`` or a bare name.

    Reads the importing files from the local checkout for line numbers, so it
    needs one (a 404 says when there is none)."""
    from repowise.core.inventory.usage import package_usage

    repo_root = await local_repo_path(session, repo_id)
    doc = await package_usage(session, repo_id, repo_root, package_key)
    return PackageUsageResponse.model_validate(doc)


@router.get(
    "/{repo_id}/external-systems/{package_key:path}/advisories",
    response_model=PackageAdvisoriesResponse,
)
async def external_system_advisories(
    repo_id: str,
    package_key: str,
    session: AsyncSession = Depends(get_db_session),
) -> PackageAdvisoriesResponse:
    """The package's advisories from the last imported advisory document, each
    with its tier; *package_key* is ``ecosystem:name`` or a bare name.
    ``imported`` is false when nothing was checked: no document, or a plain SBOM."""
    from repowise.core.inventory.advisories import load_advisories
    from repowise.core.inventory.advisory_tiers import tier_advisories
    from repowise.core.inventory.usage import parse_query

    name, ecosystem = parse_query(package_key)
    repo_root = await local_repo_path(session, repo_id)
    asked = [(ecosystem, name)]
    rows = await tier_advisories(session, repo_id, repo_root, packages=asked)
    if not rows:
        stored = await load_advisories(session, repo_id, packages=asked)
        return PackageAdvisoriesResponse(imported=stored is not None and stored.judges, advisories=[])
    return PackageAdvisoriesResponse(imported=True, advisories=[r.as_dict() for r in rows])


@router.get(
    "/{repo_id}/external-systems/{package_key:path}/graph/files",
    response_model=ExternalSystemImportingFilesResponse,
)
async def external_system_importing_files(
    repo_id: str,
    package_key: str,
    aggregate_key: str = Query(...),
    scope: Literal["primary", "all"] = "primary",
    limit: int = Query(default=DEFAULT_FILE_LIMIT, ge=1, le=MAX_FILE_LIMIT),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_db_session),
) -> ExternalSystemImportingFilesResponse:
    """Paginate importing files only after a relationship aggregate is opened."""
    try:
        response = await build_external_system_importing_files(
            session,
            repo_id,
            package_key,
            aggregate_key,
            scope=scope,
            limit=limit,
            offset=offset,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if response is None:
        raise HTTPException(status_code=404, detail="Declared package not found in this scope")
    return response


@router.get(
    "/{repo_id}/external-systems/{package_key:path}/graph",
    response_model=ExternalSystemRelationshipGraphResponse,
)
async def external_system_relationship_graph(
    repo_id: str,
    package_key: str,
    scope: Literal["primary", "all"] = "primary",
    node_limit: int = Query(
        default=DEFAULT_RELATIONSHIP_NODE_LIMIT, ge=1, le=MAX_RELATIONSHIP_NODE_LIMIT
    ),
    edge_limit: int = Query(
        default=DEFAULT_RELATIONSHIP_EDGE_LIMIT, ge=1, le=MAX_RELATIONSHIP_EDGE_LIMIT
    ),
    session: AsyncSession = Depends(get_db_session),
) -> ExternalSystemRelationshipGraphResponse:
    """Show bounded first-party communities related to one declared package."""
    try:
        response = await build_external_system_relationship_graph(
            session,
            repo_id,
            package_key,
            scope=scope,
            node_limit=node_limit,
            edge_limit=edge_limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if response is None:
        raise HTTPException(status_code=404, detail="Declared package not found in this scope")
    return response


@router.get("/{repo_id}/external-systems", response_model=ExternalSystemsResponse)
async def list_external_systems(
    repo_id: str,
    session: AsyncSession = Depends(get_db_session),
) -> ExternalSystemsResponse:
    """Every declared third-party dependency, unfiltered and undeduplicated.

    Unlike the C4 L1 view (which dedupes by name for the diagram boundary),
    this returns one row per (name, declared_in) so a monorepo's per-package
    manifests stay distinguishable. Sorted by category prominence, then name.
    """
    rows = (
        (
            await session.execute(
                select(ExternalSystem).where(ExternalSystem.repository_id == repo_id)
            )
        )
        .scalars()
        .all()
    )
    return ExternalSystemsResponse.model_validate(build_registry(rows).as_dict())
