"""/api/repos — Repository CRUD + sync endpoints."""

from __future__ import annotations

import asyncio
import functools
import io
import logging
import os
import zipfile
from collections.abc import Awaitable, Callable
from pathlib import Path, PurePosixPath
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse, StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.fs_walk import UnlistableDirectoryError
from repowise.core.persistence import crud
from repowise.core.persistence.crud.analysis.dead_code import shown_production_findings
from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import (
    GenerationJob,
    GraphNode,
    Page,
    Repository,
)
from repowise.server.auth import Action, authorize_repo, checks_repo_access, read_route
from repowise.server.deps import (
    cross_repo_cut_inputs,
    enforce_every_repo_scope,
    get_db_session,
    get_fts,
    request_principal,
    verify_api_key,
)
from repowise.server.job_executor import execute_job
from repowise.server.routers._repo_generate import (
    GenerateRequestBody,
    GenerateSelectionBody,  # noqa: F401 - re-exported beside the body that nests it
    _generate_job_config,
    _validate_generate_selection,
    _validate_generate_style,
)
from repowise.server.routers._repo_listing import (
    attach_workspace_metadata,
    flag_unindexed,
    heal_indexed_commits,
    load_repositories,
    unregistered_workspace_rows,
)
from repowise.server.routers._repo_pricing import (
    cost_fields,
    count_files,
    probe_provider,
    resolve_provider,
)
from repowise.server.routers._repo_settings import repo_response, save_settings, stored_settings
from repowise.server.routers._repo_summary import _freshness_for, _summary_rows_for
from repowise.server.routers.page_archive import router as page_archive_router
from repowise.server.scheduler import EXTERNAL_INDEXER_ENV, external_indexer
from repowise.server.schemas import (
    JobAcceptedResponse,
    RepoCreate,
    RepoDeletedResponse,
    RepoResponse,
    ReposSummaryResponse,
    RepoStatsResponse,
    RepoSummaryRow,
    RepoUpdate,
)
from repowise.server.services.overview_payload import docs_split

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/repos",
    tags=["repos"],
    dependencies=[Depends(verify_api_key)],
)
router.include_router(page_archive_router)


async def _get_repo_or_404(session: AsyncSession, repo_id: str) -> Repository:
    repo = await crud.get_repository(session, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    return repo


def _sent_metadata(body: RepoCreate) -> tuple[str | None, str | None]:
    """``(url, default_branch)`` the client sent; ``None`` for an omitted one.

    An existing row keeps what the body leaves out, as PATCH does; a new row
    reads an omitted one from git, else takes the schema default
    (:func:`crud.upsert_repository`).
    """
    sent = body.model_fields_set
    return (
        body.url if "url" in sent else None,
        body.default_branch if "default_branch" in sent else None,
    )


async def _is_registered(request: Request, session: AsyncSession, local_path: str) -> bool:
    """Whether the checkout at *local_path*, however it is spelled, belongs to a
    repository of this server or to a workspace member, indexed or not."""

    def spelled(path: str | Path) -> str:
        return os.path.normcase(Path(path).resolve())

    state = request.app.state
    known = [path for path in await session.scalars(select(Repository.local_path)) if path]
    ws_config = getattr(state, "workspace_config", None)
    ws_root = getattr(state, "workspace_root", None)
    if ws_config is not None and ws_root is not None:
        known += [Path(ws_root) / entry.path for entry in ws_config.repos]
    return spelled(local_path) in {spelled(path) for path in known}


async def _new_row_metadata(
    session: AsyncSession, body: RepoCreate
) -> tuple[str | None, str | None]:
    """``(url, default_branch)`` for a canonical row ``POST`` may create.

    What the body omits comes from the registry row an earlier ``index=false``
    call stored; ``None`` (read from git) when there is none.
    """
    url, branch = _sent_metadata(body)
    registered = await crud.get_repository_by_path(session, body.local_path)
    if registered is None:
        return url, branch
    return (
        registered.url if url is None else url,
        registered.default_branch if branch is None else branch,
    )


async def _primary_settings_json(session: AsyncSession, local_path: str) -> str | None:
    repo = await crud.get_repository_by_path(session, local_path)
    return repo.settings_json if repo is not None else None


async def _settings_to_store(
    body: RepoCreate, load_stored: Callable[[], Awaitable[str | None]]
) -> dict[str, Any] | None:
    if body.settings is None:
        return None
    sent = body.settings.model_dump(exclude_unset=True)
    return save_settings(body.local_path, sent, stored_settings(await load_stored()))


@router.post("", response_model=RepoResponse, status_code=201)
async def create_repo(
    body: RepoCreate,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> RepoResponse:
    """Register a new repository (or update if same local_path exists).

    The repository's data lives in its own ``<repo>/.repowise/wiki.db`` (the
    same store the CLI uses); the server's primary database only keeps a
    registry row so the repo stays listed across restarts. With ``index``
    (the default) the first full index — docs included, when a provider is
    configured — is enqueued immediately; the created job's id is returned
    as ``initial_job_id`` so clients can attach to its progress stream.
    """
    if await _is_registered(request, session, body.local_path):
        await enforce_every_repo_scope(request)
    if not body.index:
        # Metadata-only registration: per-repo storage is created on first index.
        settings = await _settings_to_store(
            body, lambda: _primary_settings_json(session, body.local_path)
        )
        url, branch = _sent_metadata(body)
        repo = await crud.upsert_repository(
            session,
            name=body.name,
            local_path=body.local_path,
            url=url,
            default_branch=branch,
            settings=settings,
        )
        return repo_response(repo)

    from repowise.server.repo_db import (
        canonical_settings_json,
        ensure_repo_registration,
        upsert_registry_row,
    )

    app_state = request.app.state
    settings = await _settings_to_store(
        body, lambda: canonical_settings_json(app_state, body.local_path)
    )

    sent_url, sent_branch = _sent_metadata(body)
    url, branch = await _new_row_metadata(session, body)

    # Canonical row in the repo-local DB; the factory routes all later access.
    repo_factory, repo_id = await ensure_repo_registration(
        app_state,
        local_path=body.local_path,
        name=body.name,
        url=url,
        default_branch=branch,
        settings=settings,
    )

    # Apply any metadata updates to the canonical row (registration itself
    # never clobbers an existing row).
    async with get_session(repo_factory) as repo_session:
        repo = await crud.get_repository(repo_session, repo_id)
        if repo is not None:
            repo.name = body.name
            if sent_url is not None:
                repo.url = sent_url
            if sent_branch is not None:
                repo.default_branch = sent_branch
            if settings is not None:
                import json as _json

                repo.settings_json = _json.dumps(
                    crud.keep_analysis_ran(repo.settings_json, settings)
                )
            await repo_session.flush()
            response = repo_response(repo)
            stored_url, stored_branch = repo.url, repo.default_branch
        else:  # pragma: no cover — the row was created two lines above
            raise HTTPException(status_code=500, detail="Repository registration failed")

    # Registry row in the primary DB (skip when the repo IS the primary DB).
    if repo_factory is not app_state.session_factory:
        await upsert_registry_row(
            session,
            repo_id=repo_id,
            name=body.name,
            local_path=body.local_path,
            url=stored_url,
            default_branch=stored_branch,
            settings=settings,
        )
        await session.commit()

    response.initial_job_id = await _enqueue_index_job(request, repo_factory, repo_id)
    return response


async def _has_active_job(session: AsyncSession, repo_id: str) -> bool:
    active = await session.execute(
        select(GenerationJob.id)
        .where(GenerationJob.repository_id == repo_id)
        .where(GenerationJob.status.in_(["pending", "running"]))
        .limit(1)
    )
    return active.scalar_one_or_none() is not None


async def _enqueue_index_job(request: Request, session_factory, repo_id: str) -> str | None:
    """Create and launch an ``initial_index`` job unless one is already active.

    ``None`` too when another process does the indexing, so registering a
    repository still works on such a server.
    """
    if external_indexer():
        return None
    async with get_session(session_factory) as session:
        if await _has_active_job(session, repo_id):
            return None
        job = await crud.upsert_generation_job(
            session,
            repository_id=repo_id,
            status="pending",
            config={"mode": "initial_index"},
        )
        # Commit (not just flush) so the background task's separate session
        # can see the job row.
        await session.commit()
        job_id = job.id
    _launch_job_task(request, job_id, repo_id)
    return job_id


@router.get("", response_model=list[RepoResponse])
async def list_repos(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> list[RepoResponse]:
    """List all registered repositories.

    In workspace mode, aggregates indexed repos from the primary DB and
    every workspace repo DB, AND includes synthetic entries for
    workspace repos that haven't been indexed yet (status="needs_index")
    or whose directory has gone missing (status="missing_dir"). This is
    what powers the web UI sidebar — silently dropping unindexed repos
    used to cause the "I only see the primary" Discord report.
    """
    app_state = request.app.state
    repos, indexed_repo_ids = await load_repositories(
        session, getattr(app_state, "workspace_sessions", {})
    )
    responses = [repo_response(r) for r in repos]
    heal_indexed_commits(responses)
    flag_unindexed(responses, indexed_repo_ids)

    # Augment with workspace metadata. We do this in a second pass (rather
    # than during from_orm) because the workspace context lives on
    # app.state, not on the Repository row.
    ws_config = getattr(app_state, "workspace_config", None)
    ws_root = getattr(app_state, "workspace_root", None)
    if ws_config is not None and ws_root is not None:
        ws_root_path = Path(ws_root)
        matched = attach_workspace_metadata(responses, ws_config, ws_root_path, indexed_repo_ids)
        responses.extend(unregistered_workspace_rows(ws_config, ws_root_path, matched))

    principal = request_principal(request)
    if principal is not None and checks_repo_access(principal):
        responses = [r for r in responses if authorize_repo(principal, (r.id, r.name), Action.READ)]
    return responses


@router.get("/summary", response_model=ReposSummaryResponse)
async def repos_summary(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> ReposSummaryResponse:
    """One-call payload for the multi-repo dashboard.

    Its cost does not grow with the number of repos. Declared **before**
    ``/{repo_id}``: FastAPI matches in declaration order.
    """
    repos = await list_repos(request, session)

    # Workspace repos keep their own wiki.db, so fan out; an unreadable one reads as zeros.
    cut_for = functools.partial(cross_repo_cut_inputs, request)
    stats = await _summary_rows_for(session, cut_for)
    ws_sessions: dict = getattr(request.app.state, "workspace_sessions", {})
    for repo_id, ws_factory in ws_sessions.items():
        if repo_id in stats:
            continue
        try:
            async with ws_factory() as ws_session:
                stats.update(await _summary_rows_for(ws_session, cut_for))
        except Exception:  # one unreadable store must not fail the whole list
            logger.debug("repos_summary_workspace_db_unreadable", extra={"repo": repo_id})

    rows: list[RepoSummaryRow] = []
    for repo in repos:
        indexed, live, behind = _freshness_for(repo)
        rows.append(
            RepoSummaryRow(
                id=repo.id,
                name=repo.name,
                local_path=repo.local_path,
                updated_at=repo.updated_at,
                status=repo.workspace_status or "indexed",
                indexed_commit=indexed,
                live_head=live,
                index_behind=behind,
                **stats.get(repo.id, {}),
            )
        )
    return ReposSummaryResponse(repos=rows)


@router.get("/{repo_id}", response_model=RepoResponse)
async def get_repo(
    repo_id: str,
    session: AsyncSession = Depends(get_db_session),
) -> RepoResponse:
    """Get a single repository by ID."""
    return repo_response(await _get_repo_or_404(session, repo_id))


@router.patch("/{repo_id}", response_model=RepoResponse)
async def update_repo(
    repo_id: str,
    body: RepoUpdate,
    session: AsyncSession = Depends(get_db_session),
) -> RepoResponse:
    """Update repository fields.

    ``exclude_patterns`` and ``wiki_style`` in ``settings`` go to the repo's
    ``.repowise/config.yaml`` (where the CLI reads them), written first so a
    failed write leaves the row untouched.
    """
    import json

    repo = await _get_repo_or_404(session, repo_id)

    row_settings = None
    if body.settings is not None:
        row_settings = save_settings(
            repo.local_path,
            body.settings.model_dump(exclude_unset=True),
            stored_settings(repo.settings_json),
        )
    if body.name is not None:
        repo.name = body.name
    if body.url is not None:
        repo.url = body.url
    if body.default_branch is not None:
        repo.default_branch = body.default_branch
    if row_settings is not None:
        repo.settings_json = json.dumps(crud.keep_analysis_ran(repo.settings_json, row_settings))
    await session.flush()
    return repo_response(repo)


def _forget_workspace_member(app_state: Any, alias: str) -> bool:
    """Remove an unregistered workspace member from the workspace config.

    Backs deleting a synthetic ``ws:<alias>`` row. Returns False when the
    server is not in workspace mode or knows no such alias.
    """
    ws_config = getattr(app_state, "workspace_config", None)
    ws_root = getattr(app_state, "workspace_root", None)
    if ws_config is None or ws_root is None:
        return False
    ws_root_path = Path(ws_root)
    entry = ws_config.get_repo(alias)
    if entry is None:
        return False
    repo_path_str = str((ws_root_path / entry.path).resolve())
    ws_config.remove_repo(alias)
    ws_config.save(ws_root_path)
    app_state.workspace_config = ws_config
    path_to_rid = getattr(app_state, "workspace_path_to_repo_id", None)
    if path_to_rid and repo_path_str in path_to_rid:
        path_to_rid.pop(repo_path_str)
    return True


async def _drop_repo_routing(app_state: Any, repo_id: str) -> None:
    # Drop per-repo routing and the primary-DB registry row, if any, so the
    # repo neither lingers in listings nor resurrects on the next restart.
    ws_sessions = getattr(app_state, "workspace_sessions", None) or {}
    if repo_id not in ws_sessions:
        return
    ws_sessions.pop(repo_id, None)
    getattr(app_state, "workspace_fts", {}).pop(repo_id, None)
    try:
        async with get_session(app_state.session_factory) as primary:
            registry = await crud.get_repository(primary, repo_id)
            if registry is not None:
                await crud.delete_repository(primary, repo_id)
    except Exception:
        logger.debug("registry_row_delete_failed", extra={"repo_id": repo_id})


async def _clear_repo_vectors(app_state: Any, repo_id: str, repo_path: str | Path) -> None:
    from repowise.server.search_helpers import resolve_repo_vector_store

    try:
        # create=True: a keyless server opens the store too. Its search
        # resolver skips keyless stores, and a later keyed open would serve
        # the deleted rows.
        store = await resolve_repo_vector_store(
            app_state, repo_id, repo_path=repo_path, create=True
        )
        if store is None:
            return
        stored = await store.list_page_ids()
        if stored:
            await store.delete_many(sorted(stored))
    except Exception:
        logger.warning("repo_vector_delete_failed", extra={"repo_id": repo_id}, exc_info=True)


@router.delete("/{repo_id}", response_model=RepoDeletedResponse)
async def delete_repo(
    repo_id: str,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    fts=Depends(get_fts),
) -> dict:
    """Delete a repository and all its data."""
    app_state = request.app.state
    if repo_id.startswith("ws:") and _forget_workspace_member(app_state, repo_id[3:]):
        return {"ok": True, "deleted_pages": 0}

    repo = await _get_repo_or_404(session, repo_id)
    repo_path = repo.local_path
    page_ids = await crud.list_page_ids(session, repo_id)

    # Search stores have their own transactions. Commit first so a failed SQL
    # delete can't leave a live repository without its search entries.
    await crud.delete_repository(session, repo_id)
    await session.commit()

    repo_fts = getattr(app_state, "workspace_fts", {}).get(repo_id) or fts
    if repo_fts is not None:
        try:
            await repo_fts.for_repository(repo_id).delete_many(page_ids)
        except SQLAlchemyError:
            logger.warning("repo_fts_delete_failed", extra={"repo_id": repo_id}, exc_info=True)

    await _clear_repo_vectors(app_state, repo_id, repo_path)
    await _drop_repo_routing(app_state, repo_id)
    return {"ok": True, "deleted_pages": len(page_ids)}


async def _scalar_or(session: AsyncSession, stmt: Any, default: Any) -> Any:
    """The single value ``stmt`` selects, or ``default`` when it is NULL or zero."""
    return (await session.execute(stmt)).scalar_one() or default


@router.get("/{repo_id}/stats", response_model=RepoStatsResponse)
async def get_repo_stats(
    repo_id: str,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> RepoStatsResponse:
    """Get aggregate stats for a repository."""
    await _get_repo_or_404(session, repo_id)

    file_count = await crud.count_files(session, repo_id)
    symbol_count = await crud.count_symbols(session, repo_id)
    entry_point_count = await _scalar_or(
        session,
        select(func.count(GraphNode.id)).where(
            GraphNode.repository_id == repo_id,
            GraphNode.is_entry_point == True,  # noqa: E712
        ),
        0,
    )
    # The page figures Overview shows, from the same reader.
    docs = await docs_split(session, repo_id)
    # The Dead code page's count: open findings in production code.
    unused_exports, _outside = await shown_production_findings(
        session, repo_id, kinds=("unused_export",), **cross_repo_cut_inputs(request, repo_id)
    )
    dead_export_count = len(unused_exports)

    return RepoStatsResponse(
        file_count=file_count,
        symbol_count=symbol_count,
        entry_point_count=entry_point_count,
        doc_coverage_pct=docs["doc_coverage_pct"],
        freshness_score=docs["freshness_score"],
        dead_export_count=dead_export_count,
    )


def _accepted(job_id: str) -> JobAcceptedResponse:
    """Standard 202 launch payload, carrying a stream token for the new job.

    The token lets a client stream ``/api/jobs/{id}/stream`` immediately without
    a second round-trip, and without putting the API key in the query string.
    """
    from repowise.server.stream_auth import mint_stream_token

    return JobAcceptedResponse(job_id=job_id, stream_token=mint_stream_token(job_id))


def _refuse_when_indexing_is_external() -> None:
    """Raise 409 when another process keeps the index current.

    Two writers on one index race, and the update lock cannot always see a
    writer in another container, so such a server starts no job at all.
    """
    if external_indexer():
        raise HTTPException(
            status_code=409,
            detail=f"This server starts no index jobs: {EXTERNAL_INDEXER_ENV} is set, "
            "so another process keeps the index current",
        )


async def _ensure_no_active_job(session: AsyncSession, repo_id: str) -> None:
    """Raise 409 if a pending/running job already holds this repo, or if this
    server starts no jobs (``REPOWISE_EXTERNAL_INDEXER``).

    The active-job guard is repo-wide: overlapping runs share a process-global
    cancel-token slot, so a second concurrent job is refused rather than started.
    Shared by every job-launching endpoint.
    """
    _refuse_when_indexing_is_external()
    if await _has_active_job(session, repo_id):
        raise HTTPException(
            status_code=409, detail="A job is already in progress for this repository"
        )


async def _start_pending_job(
    request: Request, session: AsyncSession, repo_id: str, config: dict | None = None
) -> JobAcceptedResponse:
    """Record a pending job, launch it in the background, and return the 202 payload."""
    job = await crud.upsert_generation_job(
        session,
        repository_id=repo_id,
        status="pending",
        config=config,
    )
    # Commit (not just flush) so the background task's separate session can
    # see the job row.  SQLite WAL isolation hides uncommitted rows from
    # other connections, so flush() alone is not sufficient.
    await session.commit()
    _launch_job_task(request, job.id, repo_id)
    return _accepted(job.id)


@router.post("/{repo_id}/sync", response_model=JobAcceptedResponse, status_code=202)
async def sync_repo(
    repo_id: str,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Trigger an incremental documentation sync for a repository.

    Creates a generation job, launches the pipeline in the background,
    and returns immediately with the job ID.
    """
    await _get_repo_or_404(session, repo_id)
    await _ensure_no_active_job(session, repo_id)
    return await _start_pending_job(request, session, repo_id)


@router.post("/{repo_id}/full-resync", response_model=JobAcceptedResponse, status_code=202)
async def full_resync(
    repo_id: str,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Trigger a full re-generation of all documentation.

    Creates a generation job, launches the pipeline in the background,
    and returns immediately with the job ID.
    """
    await _get_repo_or_404(session, repo_id)
    await _ensure_no_active_job(session, repo_id)
    return await _start_pending_job(request, session, repo_id, {"mode": "full_resync"})


@router.post("/{repo_id}/generate", response_model=JobAcceptedResponse, status_code=202)
async def generate_pages(
    repo_id: str,
    request: Request,
    body: GenerateRequestBody,
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Write a subset of the wiki with a model (the HTTP ``repowise generate``).

    Launches a background ``generate`` job that rehydrates the graph, resolves
    the requested selection + cascade, and writes exactly those pages via the
    shared core engine. Returns immediately with a job id to stream.
    """
    await _get_repo_or_404(session, repo_id)

    _validate_generate_selection(body.selection)
    _validate_generate_style(body.style)
    await _ensure_no_active_job(session, repo_id)
    return await _start_pending_job(request, session, repo_id, _generate_job_config(body))


@router.post("/{repo_id}/generate/estimate")
@read_route
async def generate_estimate(
    repo_id: str,
    request: Request,
    body: GenerateRequestBody,
    provider: str | None = None,
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Cost + page counts for a generate selection, including cascade fallout.

    Resolves the exact same scope the job would (rehydrating the graph and
    re-parsing), so the returned page count and estimate match what a launched
    job spends. Heavier than the pre-index preflight because it walks the real
    dependency graph rather than a file count. ``?provider=`` prices a
    provider the repo does not use yet, so a picker can show the cost first.
    """
    repo = await _get_repo_or_404(session, repo_id)

    _validate_generate_selection(body.selection)
    _validate_generate_style(body.style)
    repo_path = Path(repo.local_path)

    from repowise.core.pipeline.scoped_generation import rehydrate_repo
    from repowise.server.job_executor import (
        _build_generation_config,
        _load_state,
        _repo_exclude_patterns,
        _repo_wiki_style,
        _resolve_generate_scope,
    )

    exclude_patterns = _repo_exclude_patterns(repo, str(repo_path))
    wiki_style = _repo_wiki_style(repo, str(repo_path))
    job_config = _generate_job_config(body)
    gen_config = _build_generation_config(repo_path, job_config, wiki_style)

    # Price with the repo's configured provider/model, if one resolves.
    _client, provider_name, model_name, provider_error = resolve_provider(
        str(repo_path), provider, repo_id=repo_id
    )
    priced_with = {"name": provider_name, "model": model_name, "error": provider_error}

    session_factory = _resolve_repo_session_factory(request.app.state, repo_id)
    state = _load_state(repo_path)
    # Read-only preflight: an un-indexed repo (no persisted graph) or one with no
    # wiki pages yet is a zero estimate, not an error. A launched job would fail
    # loudly instead; here we just report there is nothing to price.
    note: str | None = None
    rehydrated = None
    try:
        rehydrated = await rehydrate_repo(
            session_factory,
            repo_id,
            repo_path,
            generation_config=gen_config,
            exclude_patterns=exclude_patterns,
            include_submodules=bool(state.get("include_submodules", False)),
            include_nested_repos=bool(state.get("include_nested_repos", False)),
        )
    except Exception as exc:
        note = str(exc)

    if rehydrated is None:
        return {
            "total_pages": 0,
            "pages_by_type": {},
            "pages_to_mark_stale": 0,
            "unknown_page_ids": [],
            "provider": priced_with,
            "estimate": None,
            "note": note,
        }

    # Resolve the exact same scope a launched job would, including a ranked
    # coverage seed, so the estimate's page count and cost never under-quote.
    plan = _resolve_generate_scope(job_config, rehydrated, gen_config)
    pages_by_type = {p.page_type: p.count for p in plan.cost_plans}

    estimate: dict | None = None
    if provider_name and model_name and plan.cost_plans:
        from repowise.core.cost_estimator import estimate_cost

        est = estimate_cost(plan.cost_plans, provider_name, model_name, repo_path=str(repo_path))
        estimate = cost_fields(est)

    return {
        "total_pages": sum(pages_by_type.values()),
        "pages_by_type": pages_by_type,
        "pages_to_mark_stale": len(plan.stale_ids),
        "unknown_page_ids": list(plan.unknown_page_ids),
        "provider": priced_with,
        "estimate": estimate,
    }


@router.post("/{repo_id}/index", response_model=JobAcceptedResponse, status_code=202)
async def index_repo(
    repo_id: str,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Run the first full index (docs included) for a registered repository.

    Unlike ``/sync`` and ``/full-resync``, this endpoint also establishes the
    repo-local database and writes the ``repowise init`` baseline
    (``state.json``, ``config.yaml``), so a repo that was merely registered
    becomes fully indexed and CLI-compatible. Safe to call on an already
    indexed repo — it behaves like a full rebuild.
    """
    from repowise.server.repo_db import ensure_repo_registration

    repo = await _get_repo_or_404(session, repo_id)
    _refuse_when_indexing_is_external()

    # Carry settings (e.g. a wiki_style chosen at registration) into the
    # repo-local row this call may be creating; an existing row is never
    # clobbered by registration.
    import json as _json

    try:
        settings = _json.loads(repo.settings_json) or None
    except (TypeError, ValueError):
        settings = None

    factory, canonical_id = await ensure_repo_registration(
        request.app.state,
        local_path=repo.local_path,
        name=repo.name,
        url=repo.url,
        default_branch=repo.default_branch,
        settings=settings,
        repo_id=repo.id,
    )
    job_id = await _enqueue_index_job(request, factory, canonical_id)
    if job_id is None:
        raise HTTPException(
            status_code=409, detail="A job is already in progress for this repository"
        )
    return _accepted(job_id)


@router.post("/{repo_id}/preflight")
@read_route
async def preflight_index(
    repo_id: str,
    request: Request,
    coverage_pct: float = Query(0.20, ge=0.0, le=1.0),
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Pre-index readiness check: provider connectivity + rough cost estimate.

    Mirrors the CLI's pre-generation gate — a live provider smoke test plus a
    page-count/cost estimate — so the UI can surface the expected spend and a
    broken API key *before* launching an index job. The estimate is derived
    from a fast file walk (no parsing), so page counts are approximate; the
    reported range absorbs the variance.
    """
    repo = await _get_repo_or_404(session, repo_id)

    repo_path = repo.local_path
    from repowise.server.job_executor import _repo_exclude_patterns

    exclude_patterns = _repo_exclude_patterns(repo, repo_path)

    provider = await probe_provider(repo_path, repo_id)

    try:
        file_count = await asyncio.to_thread(count_files, repo_path, exclude_patterns)
    except UnlistableDirectoryError as exc:
        # The index job would stop on the same folder.
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception:
        logger.exception("preflight_file_count_failed", extra={"repo_id": repo_id})
        file_count = 0

    estimate: dict | None = None
    if provider["name"] and provider["model"]:
        from repowise.core.cost_estimator import approximate_generation_plan, estimate_cost

        plans = approximate_generation_plan(file_count, coverage_pct=coverage_pct)
        est = estimate_cost(plans, provider["name"], provider["model"], repo_path=repo_path)
        estimate = {
            "total_pages": est.total_pages,
            **cost_fields(est),
            "coverage_pct": coverage_pct,
        }

    return {"provider": provider, "file_count": file_count, "estimate": estimate}


def _resolve_repo_session_factory(app_state, repo_id: str):
    """Backward-compatible alias for :func:`deps.resolve_session_factory`.

    Kept to avoid churn at call sites; new code should call
    ``resolve_session_factory`` (or its request-scoped sibling
    ``resolve_request_session_factory``) directly.
    """
    from repowise.server.deps import resolve_session_factory

    return resolve_session_factory(app_state, repo_id)


def _launch_job_task(request: Request, job_id: str, repo_id: str) -> None:
    """Launch a background job task with proper lifecycle management.

    Stores a strong reference in ``app.state.background_tasks`` to prevent
    garbage collection, and removes it when the task finishes.  Exceptions
    are logged instead of silently swallowed.

    If task creation itself fails (or the task ends with an unhandled
    exception that ``execute_job`` couldn't record), we mark the job as
    failed via a fallback path so the active-job guard never gets stuck.

    ``repo_id`` is required so we can resolve the per-repo session factory
    in workspace mode — that's the same DB the route handler just wrote
    the job to.
    """
    app_state = request.app.state
    session_factory = _resolve_repo_session_factory(app_state, repo_id)

    async def _mark_terminal(status: str, reason: str) -> None:
        expected = ("pending",) if status == "cancelled" else ("pending", "running")
        try:
            async with get_session(session_factory) as session:
                await crud.finish_job_if_status(
                    session, job_id, expected_statuses=expected, status=status, reason=reason[:500]
                )
        except Exception:
            logger.exception("fallback_job_failure_record_failed", extra={"job_id": job_id})

    try:
        task = asyncio.create_task(
            execute_job(job_id, app_state, session_factory_override=session_factory),
            name=f"job-{job_id}",
        )
    except Exception as exc:
        logger.exception("create_task_failed", extra={"job_id": job_id})
        # Schedule the failure-marking on the running loop; we're already in
        # an async request handler so a fresh task is fine. Hold a strong ref
        # so garbage collection doesn't drop the task mid-flight.
        _t = asyncio.create_task(
            _mark_terminal("failed", f"Failed to launch background task: {exc}")
        )
        app_state.background_tasks.add(_t)
        _t.add_done_callback(app_state.background_tasks.discard)
        return

    bg_tasks: set[asyncio.Task] = app_state.background_tasks  # type: ignore[assignment]
    bg_tasks.add(task)

    def _fire_and_track(coro) -> None:
        """Create a short-lived task and hold a strong reference until it completes."""
        t = asyncio.create_task(coro)
        bg_tasks.add(t)
        t.add_done_callback(bg_tasks.discard)

    # Track by job id so the cancel endpoint can interrupt the task itself.
    job_tasks = getattr(app_state, "job_tasks", None)
    if job_tasks is None:
        job_tasks = {}
        app_state.job_tasks = job_tasks
    job_tasks[job_id] = task

    def _on_done(t: asyncio.Task) -> None:
        bg_tasks.discard(t)
        job_tasks.pop(job_id, None)
        if t.cancelled():
            # A worker that reached the claim handles its own row. The
            # fallback only covers a task cancelled before it could start.
            _fire_and_track(_mark_terminal("cancelled", "Worker cancelled"))
            return
        exc = t.exception()
        if exc is not None:
            logger.error("background_job_failed", exc_info=exc)
            # execute_job already tries to mark failed in its except block,
            # but if that itself raised we must still ensure the row is
            # not left in pending/running.
            _fire_and_track(_mark_terminal("failed", f"Background task crashed: {exc}"))

    task.add_done_callback(_on_done)


@router.get("/{repo_id}/export")
async def export_wiki(
    repo_id: str,
    session: AsyncSession = Depends(get_db_session),
) -> StreamingResponse:
    """Export all wiki pages as a ZIP of markdown files with folder structure."""
    repo = await _get_repo_or_404(session, repo_id)

    pages = (
        (await session.execute(select(Page).where(Page.repository_id == repo_id))).scalars().all()
    )
    if not pages:
        raise HTTPException(status_code=404, detail="No pages to export")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for page in pages:
            target = page.target_path or page.id
            safe = target.replace("::", "/").replace("->", "--").replace("\\", "/")
            path = PurePosixPath("wiki") / page.page_type / safe
            if path.suffix != ".md":
                path = path.with_suffix(path.suffix + ".md")

            content = f"# {page.title}\n\n{page.content}"
            zf.writestr(str(path), content)

    buf.seek(0)
    filename = f"{repo.name}-wiki.zip"
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


async def _is_indexed_file(session: AsyncSession, repo_id: str, file_path: str) -> bool:
    """True when the indexer recorded ``file_path`` for this repo.

    Same three-table existence test ``GET /files/{path}`` uses: which of them
    is populated depends on the index tier, so any one of them counts.
    """
    if await crud.get_graph_node(session, repo_id, file_path) is not None:
        return True
    if await crud.get_git_metadata(session, repo_id, file_path) is not None:
        return True
    return bool(await crud.get_health_metrics(session, repo_id, file_paths=[file_path]))


# Credential-bearing file names refused wherever they appear in the path
# (not just the first segment): indexed or not, the file-content endpoint must
# never hand these out. Ordinary source and config files stay readable.
_CREDENTIAL_FILE_NAMES = frozenset(
    {
        ".env",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "secrets.yml",
        "secrets.yaml",
        "secrets.json",
    }
)


def _is_credential_file_name(name: str) -> bool:
    """True for ``.env``, any ``.env.*`` variant, or a known secrets file, in any case.

    Case-insensitive file systems (Windows, macOS) open ``.ENV`` as ``.env``.
    """
    folded = name.casefold()
    return folded in _CREDENTIAL_FILE_NAMES or folded.startswith(".env.")


@router.get("/{repo_id}/file-content")
async def get_file_content(
    repo_id: str,
    file_path: str = Query(...),
    session: AsyncSession = Depends(get_db_session),
) -> PlainTextResponse:
    """Return raw file content from the repository's local checkout.

    Only files the indexer actually recorded are servable. Containment in the
    repo root is not a sufficient guard on its own: ``.repowise/.env`` (the
    user's provider API keys) and ``.git/config`` live inside the root too, so
    the endpoint was an exfiltration path for anything under the checkout.
    """
    repo = await _get_repo_or_404(session, repo_id)

    # Backs up the index membership test below. Only credential directories are
    # named; other dot-paths (e.g. `.github/`) are indexed and readable.
    segments = file_path.replace("\\", "/").split("/")
    if segments and segments[0].casefold() in (".git", ".repowise"):
        raise HTTPException(status_code=400, detail="Invalid file path")

    # Credential-bearing names are refused in any directory, not only at the
    # root: ``config/.env`` or ``deploy/id_rsa`` is as sensitive as ``.env``.
    if any(_is_credential_file_name(segment) for segment in segments if segment):
        raise HTTPException(status_code=400, detail="Invalid file path")

    # Cheap containment first: an out-of-tree probe shouldn't cost three queries.
    base = Path(repo.local_path).resolve()
    target = (base / file_path).resolve()
    if not target.is_relative_to(base):
        raise HTTPException(status_code=400, detail="Invalid file path")

    if not await _is_indexed_file(session, repo_id, file_path):
        raise HTTPException(status_code=404, detail=f"File not indexed: {file_path}")

    if not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")

    try:
        content = target.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    return PlainTextResponse(content)
