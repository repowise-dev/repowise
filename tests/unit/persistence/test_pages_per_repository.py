"""Page reads and writes name their repository, so a shared store never crosses them."""

from __future__ import annotations

from repowise.core.persistence import crud
from tests.unit.persistence.helpers import insert_repo, make_page_kwargs

_ID = "file_page:src/main.py"


async def _page_of_the_second_repository(session) -> tuple[str, str]:
    """Two repositories; only the second holds ``_ID``, with one earlier version."""
    first = await insert_repo(session, name="a", local_path="/tmp/a")
    second = await insert_repo(session, name="b", local_path="/tmp/b")
    for content in ("v1", "v2"):
        await crud.upsert_page(session, **make_page_kwargs(second.id, content=content))
    await session.commit()
    return first.id, second.id


async def test_another_repositorys_page_is_not_read_or_written(async_session):
    first, second = await _page_of_the_second_repository(async_session)

    assert await crud.get_page(async_session, first, _ID) is None
    assert await crud.get_pages(async_session, first, [_ID]) == []
    assert await crud.get_page_versions(async_session, first, _ID) == []
    assert await crud.set_page_pinned(async_session, first, _ID, True) is None
    # Ranked over the first repository's rows alone, so nothing here is over the cap.
    assert await crud.prune_page_versions(async_session, first, 1, page_ids=[_ID]) == 0

    page = await crud.get_page(async_session, second, _ID)
    assert page.content == "v2"
    assert not page.pinned
    assert await crud.get_pages(async_session, second, [_ID, "file_page:none"]) == [page]
    assert [v.content for v in await crud.get_page_versions(async_session, second, _ID)] == ["v1"]


async def test_page_owners_names_the_holding_repository(async_session):
    _, second = await _page_of_the_second_repository(async_session)

    assert await crud.page_owners(async_session, _ID) == [second]
    assert await crud.page_owners(async_session, "file_page:none") == []
