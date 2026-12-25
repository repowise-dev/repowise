"""Page reads and writes name their repository, so a shared store never crosses them."""

from __future__ import annotations

import pytest

from repowise.core.generation.models import GeneratedPage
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


def _generated(page_id: str, content: str) -> GeneratedPage:
    path = page_id.partition(":")[2]
    return GeneratedPage(
        page_id=page_id,
        page_type="file_page",
        title=path,
        content=content,
        source_hash=content,
        model_name="m",
        provider_name="p",
        input_tokens=0,
        output_tokens=0,
        cached_tokens=0,
        generation_level=2,
        target_path=path,
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
    )


async def _write_one(session, repo_id: str, content: str) -> None:
    await crud.upsert_page(session, **make_page_kwargs(repo_id, content=content))


async def _write_batch(session, repo_id: str, content: str) -> None:
    pages = [_generated(_ID, content), _generated("file_page:src/a.py", content)]
    await crud.upsert_pages_from_generated(session, pages, repo_id)


@pytest.mark.parametrize("write", (_write_one, _write_batch))
async def test_two_repositories_keep_their_own_page_under_one_id(async_session, write):
    first = (await insert_repo(async_session, name="a", local_path="/tmp/a")).id
    second = (await insert_repo(async_session, name="b", local_path="/tmp/b")).id
    for repo_id, content in ((first, "a v1"), (second, "b v1"), (first, "a v2")):
        await write(async_session, repo_id, content)
        await async_session.commit()

    kept = {r: await crud.get_page(async_session, r, _ID) for r in (first, second)}
    assert (kept[first].content, kept[first].version) == ("a v2", 2)
    assert (kept[second].content, kept[second].version) == ("b v1", 1)
    earlier = await crud.get_page_versions(async_session, first, _ID)
    assert [v.content for v in earlier] == ["a v1"]
    assert await crud.get_page_versions(async_session, second, _ID) == []
    assert await crud.page_owners(async_session, _ID) == sorted([first, second])

    await crud.set_page_pinned(async_session, second, _ID, True)
    assert not kept[first].pinned
    assert kept[second].pinned
    listed = await crud.list_page_summaries(async_session, second, crud.PageListing())
    assert {row.repository_id for row in listed} == {second}


async def test_a_batch_inserts_in_id_order(async_session):
    """Two runs inserting the same new pages take the key locks in one order."""
    repo = await insert_repo(async_session)
    ids = [f"file_page:{name}.py" for name in "dbca"]
    pages = await crud.upsert_pages_from_generated(
        async_session, [_generated(i, "x") for i in ids], repo.id
    )
    assert [p.id for p in pages] == sorted(ids)
