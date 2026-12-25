"""/api/pages — Wiki page CRUD endpoints.

Note: Routes with path suffixes (/versions, /regenerate) must be defined
BEFORE the catch-all {page_id:path} route, otherwise FastAPI's path
parameter greedily matches the suffix as part of the page_id.
"""

from __future__ import annotations

from urllib.parse import quote

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, TypeAdapter
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.generation.models import MAX_STEERING_CHARS
from repowise.core.generation.nav_titles import apply_outline_labels
from repowise.core.generation.page_redirects import (
    SupersededError,
    repo_wide_successor_type,
    resolve_superseded,
)
from repowise.core.persistence import crud
from repowise.core.persistence.crud.tombstoned_pages import retired_page_successor
from repowise.core.persistence.models import _now_utc
from repowise.server.deps import (
    RoutingRepoId,
    get_db_session,
    repo_checked_principal,
    verify_api_key,
)
from repowise.server.schemas import (
    JobAcceptedResponse,
    PageResponse,
    PageSummaryResponse,
    PageVersionResponse,
)
from repowise.server.services.page_lookup import find_page, find_retired_page, sole_owner

logger = structlog.get_logger(__name__)

router = APIRouter(
    prefix="/api/pages",
    tags=["pages"],
    dependencies=[Depends(verify_api_key)],
)

# The listing encodes its rows with the models' own serializer: the generic
# encoder walks every field of every row in Python, which was ~40% of a
# 2,000-row summary request.
_SUMMARY_LIST = TypeAdapter(list[PageSummaryResponse])
_FULL_LIST = TypeAdapter(list[PageResponse])

# Names the id the reader actually asked for when they were moved. Without it a
# redirect is indistinguishable from having requested the successor directly,
# and a client cannot tell the reader their link is out of date.
REDIRECTED_FROM_HEADER = "X-Repowise-Redirected-From"


async def _sole_page_of_type(
    request: Request, session: AsyncSession, page_type: str, retired_id: str, repo_id: str | None
):
    """The single page of *page_type* the caller can reach, or ``None``.

    Some retirements hand off to "the repository's overview" rather than to a
    named id, because the retired id carries nothing that identifies the
    successor. The store is what knows, so it is asked here.

    Several repositories that have one answer 409, since picking either would
    send readers of one repository into another's wiki. Within the repository
    it requires exactly one: zero means the index never produced the successor.
    Anything else is refused and logged, because it strands every inbound link
    to the retired page.
    """
    keys = await crud.page_keys_of_type(session, page_type)
    owners = dict.fromkeys(repository_id for repository_id, _ in keys)
    owner = await sole_owner(request, session, owners, retired_id, repo_id)
    ids = [page_id for repository_id, page_id in keys if repository_id == owner]
    if owner and len(ids) == 1:
        return await crud.get_page(session, owner, ids[0])
    logger.warning(
        "page_redirect_repo_wide_unresolved",
        page_id=retired_id,
        successor_type=page_type,
        matches=len(ids),
    )
    return None


async def _get_page_or_successor(
    request: Request, session: AsyncSession, page_id: str, repo_id: str | None, response: Response
):
    """The requested page, or the page that took over from it.

    Wiki pages are public and linkable, so an id that stops being generated has
    to keep resolving. A miss is retried against the retirement table before it
    becomes a 404.

    Returns ``None`` when the caller can reach neither the page nor a successor — callers
    raise the 404, so a genuine miss can never be turned into a success here.
    """
    page = await find_page(request, session, page_id, repo_id)
    if page is not None:
        successor = await retired_page_successor(session, page)
        if successor is None:
            return page
        logger.info("page_redirect_served", page_id=page_id, successor_id=successor.id)
        response.headers[REDIRECTED_FROM_HEADER] = page_id
        return successor

    try:
        successor_id = resolve_superseded(page_id)
        repo_wide_type = None if successor_id else repo_wide_successor_type(page_id)
    except SupersededError:
        # The table is static and a test resolves every entry in it, so this
        # means a real bug. It must not take page serving down with it.
        logger.warning("page_redirect_table_broken", page_id=page_id, exc_info=True)
        return None

    if repo_wide_type is not None:
        successor = await _sole_page_of_type(request, session, repo_wide_type, page_id, repo_id)
        if successor is None:
            return None
        logger.info("page_redirect_served", page_id=page_id, successor_id=successor.id)
        response.headers[REDIRECTED_FROM_HEADER] = page_id
        return successor

    if successor_id is None:
        return None

    successor = await find_page(request, session, successor_id, repo_id)
    if successor is None:
        # The table points at a page this index did not produce. Every inbound
        # link to the retired id is stranded, so say so rather than 404ing mute.
        logger.warning(
            "page_redirect_successor_missing",
            page_id=page_id,
            successor_id=successor_id,
        )
        return None

    logger.info("page_redirect_served", page_id=page_id, successor_id=successor_id)
    response.headers[REDIRECTED_FROM_HEADER] = page_id
    return successor


@router.get("", response_model=None)
async def list_pages(
    repo_id: str = Query(..., description="Repository ID"),
    page_type: str | None = Query(None, description="Filter by page type"),
    has_prose: bool | None = Query(
        None,
        description="Scoped to the model-written page types (the concept tree and "
        "onboarding): true = only the ones a model has written, false = only the "
        "ones still stubs; omit for every page of every type.",
    ),
    sort_by: str = Query(
        "updated_at", description="Sort field: updated_at, confidence, created_at"
    ),
    order: str = Query("desc", description="Sort order: asc or desc"),
    limit: int = Query(100, ge=1, le=5000),
    offset: int = Query(0, ge=0),
    fields: str = Query(
        "full",
        description="How much of each page to return. 'full' (the default) is "
        "every field. 'summary' drops 'content' and 'metadata' — together 95% "
        "of a listing's bytes, and read by nothing that renders a list of "
        "pages — and adds 'content_chars' in their place.",
    ),
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    """List wiki pages for a repository."""
    if fields not in ("full", "summary"):
        raise HTTPException(
            status_code=400,
            detail=f"Unknown fields '{fields}'. Valid: full, summary.",
        )
    listing = crud.PageListing(
        page_type=page_type,
        has_prose=has_prose,
        limit=limit,
        offset=offset,
        sort_by=sort_by,
        order=order,
    )
    # response_model is off on this route: the two shapes are serialized by the
    # models themselves, so FastAPI can't coerce a summary back into a full row.
    if fields == "summary":
        rows = await crud.list_page_summaries(session, repo_id, listing)
        out: list = [PageSummaryResponse.from_row(r) for r in rows]
        adapter: TypeAdapter = _SUMMARY_LIST
    else:
        pages = await crud.list_pages(session, repo_id, **vars(listing))
        out = [PageResponse.from_orm(p) for p in pages]
        adapter = _FULL_LIST
    await _label_in_place(session, repo_id, out)
    return Response(content=adapter.dump_json(out), media_type="application/json")


async def _label_in_place(session: AsyncSession, repo_id: str, rows: list) -> None:
    """Name each outline row in its place: not repeating its parent or the product.

    Read over every outline page of the repository, not just this window of
    the listing, so a row's label never depends on which request its parent
    arrived in.
    """
    if not any(getattr(r, "nav_title", None) for r in rows):
        return
    repository = await crud.get_repository(session, repo_id)
    outline = await crud.list_outline_labels(session, repo_id)
    apply_outline_labels(outline, repository.name if repository is not None else "")
    labels = {o.id: o.nav_title for o in outline}
    for row in rows:
        if row.nav_title and row.id in labels:
            row.nav_title = labels[row.id]


@router.get("/lookup", response_model=PageResponse)
async def get_page_by_query(
    request: Request,
    response: Response,
    page_id: str = Query(..., description="Page ID (e.g. file_page:src/main.py)"),
    repo_id: str | None = Query(
        None,
        description="Repository the page belongs to: its id, or its name when the "
        "server has one database. Required in workspace mode for a page outside the "
        "default store, and when several repositories hold the page id (409 without it).",
    ),
    session: AsyncSession = Depends(get_db_session),
) -> PageResponse:
    """Get a single wiki page by ID passed as query parameter.

    Use this endpoint when the page_id contains characters that are
    difficult to encode in a URL path.

    ``repo_id`` is what routes the session to the right database. Without it a
    workspace server looks the page up in whichever store is the default, and a
    page id that exists in another repo comes back as a 404 — so any caller
    that knows the repo should say so.

    A retired page id resolves to whatever took over from it; the response then
    carries ``X-Repowise-Redirected-From``.
    """
    page = await _get_page_or_successor(request, session, page_id, repo_id, response)
    if page is None:
        await _raise_retired_miss(request, session, page_id, repo_id)
        raise HTTPException(status_code=404, detail="Page not found")
    return PageResponse.from_orm(page)


async def _raise_retired_miss(
    request: Request, session: AsyncSession, page_id: str, repo_id: str | None
) -> None:
    """An exact repository-bound old link names its archive instead of a mute 404."""
    if repo_id is None:
        return
    archived = await find_retired_page(request, session, page_id, repo_id)
    if archived is None:
        return
    raise HTTPException(
        status_code=410,
        detail={
            "status": "retired",
            "page_id": page_id,
            "reason": archived.reason,
            "superseded_by": archived.superseded_by,
            "archive_id": archived.id,
            "archive_url": f"/api/repos/{archived.repository_id}/pages/retired/"
            f"{quote(page_id, safe='')}?archive_id={archived.id}",
        },
    )


@router.get("/lookup/versions", response_model=list[PageVersionResponse])
async def get_page_versions_by_query(
    request: Request,
    page_id: str = Query(..., description="Page ID"),
    limit: int = Query(50, ge=1, le=200),
    repo_id: RoutingRepoId = None,
    session: AsyncSession = Depends(get_db_session),
) -> list[PageVersionResponse]:
    """Get version history for a wiki page (page_id as query param)."""
    page = await find_page(request, session, page_id, repo_id)
    if page is None:
        # A caller with repo checks gets the same answer for a page it may not reach.
        if repo_checked_principal(request) is not None:
            raise HTTPException(status_code=404, detail="Page not found")
        return []
    versions = await crud.get_page_versions(session, page.repository_id, page_id, limit=limit)
    return [PageVersionResponse.from_orm(v) for v in versions]


class PageNotesUpdate(BaseModel):
    """PATCH body for /lookup/notes. ``None`` clears the note."""

    human_notes: str | None = None


class PageRegenerateBody(BaseModel):
    """POST body for /lookup/regenerate.

    ``steering`` lives in the body rather than the URL: the textarea allows
    2000 characters, which percent-encodes to a request line the Next.js proxy
    rejects with a 431 before the request reaches the API.
    """

    steering: str | None = Field(default=None, max_length=MAX_STEERING_CHARS)


@router.patch("/lookup/notes", response_model=PageResponse)
async def update_page_notes(
    request: Request,
    body: PageNotesUpdate,
    page_id: str = Query(..., description="Page ID"),
    repo_id: RoutingRepoId = None,
    session: AsyncSession = Depends(get_db_session),
) -> PageResponse:
    """Set or clear the human-curated note pinned above a page's generated
    content. Notes survive regeneration, so this never touches versions."""
    page = await find_page(request, session, page_id, repo_id)
    if page is None:
        raise HTTPException(status_code=404, detail="Page not found")
    note = (body.human_notes or "").strip()
    page.human_notes = note or None
    page.updated_at = _now_utc()
    await session.flush()
    return PageResponse.from_orm(page)


@router.post("/lookup/regenerate", response_model=JobAcceptedResponse, status_code=202)
async def regenerate_page_by_query(
    request: Request,
    page_id: str = Query(..., description="Page ID"),
    repo_id: str | None = Query(
        None,
        description="Repository the page belongs to: its id, or its name when the "
        "server has one database. Required in workspace mode, and when several "
        "repositories hold the page id (409 without it).",
    ),
    style: str | None = Query(
        None,
        description="Optional wiki style to regenerate this page in (per-page override).",
    ),
    cascade: str = Query(
        "none",
        description="What to do with the pages that summarize this one: none / dependents / full.",
    ),
    body: PageRegenerateBody | None = None,
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Force-regenerate a single wiki page (page_id as query param).

    Creates a ``single_page`` generation job and launches it immediately (D1):
    the previous version created a ``pending`` row and never committed or
    launched it, so the click did nothing until a 15-minute polling fallback
    picked it up while the active-job guard blocked syncs.

    An optional ``style`` overrides the repo's default style for this page only,
    and ``cascade`` controls whether the pages summarizing this one are refreshed
    too. Both are validated here and carried in the job config; the executor
    resolves them.

    ``steering`` is the reader's lever for a page that came out wrong: a
    sentence about what the page should cover, applied to this request and
    dropped afterwards. It rides in the request body — at up to 2000 characters
    it can percent-encode past the proxy's request-line limit and 431 — and is
    carried in the job config and appended to this page's prompt; never stored
    on the page. The page's stored notes are a separate, display-only field, so
    this never rewrites them (issue #2289).
    """
    from repowise.server.routers.repos import _accepted, _ensure_no_active_job, _launch_job_task

    page = await find_page(request, session, page_id, repo_id)
    if page is None:
        raise HTTPException(status_code=404, detail="Page not found")

    if cascade not in ("none", "dependents", "full"):
        raise HTTPException(
            status_code=400,
            detail=f"Unknown cascade '{cascade}'. Valid: none, dependents, full.",
        )

    job_config: dict = {"mode": "single_page", "page_id": page_id, "cascade": cascade}
    steering_text = ((body.steering if body else None) or "").strip()
    if steering_text:
        job_config["steering"] = steering_text
    if style is not None:
        from repowise.core.generation.styles import is_known_style, list_styles

        if not is_known_style(style):
            valid = ", ".join(s.name for s in list_styles())
            raise HTTPException(
                status_code=400,
                detail=f"Unknown style '{style}'. Valid styles: {valid}.",
            )
        job_config["style"] = style

    await _ensure_no_active_job(session, page.repository_id)

    job = await crud.upsert_generation_job(
        session,
        repository_id=page.repository_id,
        status="pending",
        config=job_config,
    )
    # Commit (not just flush) so the background task's separate session sees the
    # job row, then launch it — the fix for the click that did nothing.
    await session.commit()
    _launch_job_task(request, job.id, page.repository_id)
    return _accepted(job.id)


@router.get("/{page_id:path}", response_model=PageResponse)
async def get_page(
    request: Request,
    page_id: str,
    response: Response,
    repo_id: str | None = Query(None, description="Repository the page belongs to"),
    session: AsyncSession = Depends(get_db_session),
) -> PageResponse:
    """Get a single wiki page by ID in path (e.g. ``file_page:src/main.py``).

    The page_id is URL-decoded automatically by FastAPI.

    A retired page id resolves to whatever took over from it; the response then
    carries ``X-Repowise-Redirected-From``.
    """
    page = await _get_page_or_successor(request, session, page_id, repo_id, response)
    if page is None:
        await _raise_retired_miss(request, session, page_id, repo_id)
        raise HTTPException(status_code=404, detail="Page not found")
    return PageResponse.from_orm(page)
