"""The row behind a page id that an HTTP route received.

A page id is a type and a path, so several repositories of one store can hold it.
"""

from __future__ import annotations

from collections.abc import Iterable

from fastapi import HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.persistence import crud
from repowise.core.persistence.models import Page
from repowise.server.deps import may_reach_object_repo, repositories_named


async def reachable_owners(
    request: Request, session: AsyncSession, owners: Iterable[str], repo_id: str | None
) -> list[str]:
    """Those of *owners* the caller may act on, narrowed to *repo_id* when it is given."""
    if repo_id:
        named = await repositories_named(session, repo_id)
        owners = [o for o in owners if o in named]
    return [o for o in owners if await may_reach_object_repo(request, session, o)]


async def find_page(
    request: Request, session: AsyncSession, page_id: str, repo_id: str | None
) -> Page | None:
    """The page the caller means, or None when they can reach no such page.

    *repo_id* is the request's own, an id or a name. When several repositories
    qualify, this answers 409 with them rather than pick one. It names only
    repositories the caller can reach.
    """
    owners = await reachable_owners(
        request, session, await crud.page_owners(session, page_id), repo_id
    )
    if len(owners) > 1:
        repos = [await crud.get_repository(session, o) for o in owners]
        raise HTTPException(
            status_code=409,
            detail={
                "status": "ambiguous",
                "page_id": page_id,
                "candidates": [{"repository_id": r.id, "name": r.name} for r in repos if r],
            },
        )
    return await crud.get_page(session, owners[0], page_id) if owners else None
