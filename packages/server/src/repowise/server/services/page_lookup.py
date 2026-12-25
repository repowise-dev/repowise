"""The row behind a page id that an HTTP route received.

A page id is a type and a path, so several repositories of one store can hold it.
"""

from __future__ import annotations

from collections.abc import Iterable

from fastapi import HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.persistence import crud
from repowise.core.persistence.models import Page, PageArchive
from repowise.server.deps import may_reach_object_repo, repositories_named


async def sole_owner(
    request: Request,
    session: AsyncSession,
    owners: Iterable[str],
    page_id: str,
    repo_id: str | None,
) -> str | None:
    """The one of *owners* the caller means by *page_id*, or None when they can reach none.

    *repo_id* is the request's own, an id or a name. When several repositories
    qualify, this answers 409 with them rather than pick one. It names only
    repositories the caller can reach.
    """
    if repo_id:
        named = await repositories_named(session, repo_id)
        owners = [o for o in owners if o in named]
    reachable = [o for o in owners if await may_reach_object_repo(request, session, o)]
    if len(reachable) > 1:
        repos = [await crud.get_repository(session, o) for o in reachable]
        raise HTTPException(
            status_code=409,
            detail={
                "status": "ambiguous",
                "page_id": page_id,
                "candidates": [{"repository_id": r.id, "name": r.name} for r in repos if r],
            },
        )
    return reachable[0] if reachable else None


async def find_page(
    request: Request, session: AsyncSession, page_id: str, repo_id: str | None
) -> Page | None:
    """The page the caller means, chosen by :func:`sole_owner`."""
    owners = await crud.page_owners(session, page_id)
    owner = await sole_owner(request, session, owners, page_id, repo_id)
    return await crud.get_page(session, owner, page_id) if owner else None


async def find_retired_page(
    request: Request, session: AsyncSession, page_id: str, repo_id: str
) -> PageArchive | None:
    """The latest retirement of *page_id* the caller means, chosen by :func:`sole_owner`."""
    archived = {}
    for owner in sorted(await repositories_named(session, repo_id)):
        if page := await crud.get_retired_page(session, owner, page_id):
            archived[owner] = page
    owner = await sole_owner(request, session, archived, page_id, None)
    return archived[owner] if owner else None
