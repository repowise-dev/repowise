"""The row behind a page id that an HTTP route received without a trusted repository."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.persistence import crud
from repowise.core.persistence.models import Page


async def find_page(session: AsyncSession, page_id: str) -> Page | None:
    """The page with this id, whichever repository of the store holds it.

    The route then asks ``deps.may_reach_object_repo`` about
    ``page.repository_id``, unless its path already names the repository. An
    id names one row in a store, so there is at most one owner.
    """
    owners = await crud.page_owners(session, page_id)
    return await crud.get_page(session, owners[0], page_id) if owners else None
