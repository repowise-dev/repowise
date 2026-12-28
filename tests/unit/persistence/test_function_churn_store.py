"""``repositories.function_churn``: what an update does with the stored function changes."""

from __future__ import annotations

import pytest

from repowise.core.persistence.crud import (
    get_repo_function_churn,
    get_repo_function_mod_p80,
    replace_git_function_blame_for_files,
    set_repo_function_churn,
)
from repowise.core.persistence.models import Repository
from repowise.core.pipeline.incremental.health import _follow_function_churn
from tests.unit.persistence.helpers import insert_repo

pytestmark = pytest.mark.asyncio

_HOT = [7, "run", 1, 10, 12, 3]


async def test_an_update_puts_in_its_files_and_moves_the_bar(async_session) -> None:
    repo = await insert_repo(async_session)
    await set_repo_function_churn(
        async_session, repo.id, {"a.py": [_HOT, 1], "gone.py": [9, 9], "é.py": [5]}, 9
    )
    churn, bar = await _follow_function_churn(
        async_session, repo.id, {"a.py": [_HOT, 2]}, gone=lambda path: path in ("a.py", "gone.py")
    )
    assert (churn, bar) == ({"a.py": [_HOT, 2], "é.py": [5]}, 7)
    assert await get_repo_function_churn(async_session, repo.id) == (churn, bar)


async def test_a_finding_s_details_keep_their_order(async_session) -> None:
    repo = await insert_repo(async_session)
    details = {"test_code": True, "symbol_line": 1, "symbol_index": 1}
    await set_repo_function_churn(async_session, repo.id, {"a.py": [[*_HOT, details]]}, 7)
    churn, _ = await get_repo_function_churn(async_session, repo.id)
    assert list(churn["a.py"][0][6]) == list(details)


async def test_no_function_left_leaves_no_bar(async_session) -> None:
    repo = await insert_repo(async_session)
    await set_repo_function_churn(async_session, repo.id, {"a.py": [6]}, 6)
    assert await _follow_function_churn(async_session, repo.id, {}, gone=lambda path: True) == (
        {},
        None,
    )
    assert await get_repo_function_churn(async_session, repo.id) == ({}, None)
    # Known to have none, so the rollup's older rows are not asked.
    row = {"symbol_id": "a.py::f", "file_path": "a.py", "function_name": "f", "mod_count": 9}
    await replace_git_function_blame_for_files(async_session, repo.id, [row])
    assert await get_repo_function_mod_p80(async_session, repo.id) is None
    await set_repo_function_churn(async_session, repo.id, None, None)
    assert await get_repo_function_mod_p80(async_session, repo.id) == 9


@pytest.mark.parametrize("stored", [None, b"not packed"])
async def test_an_index_without_counts_keeps_its_bar(async_session, stored) -> None:
    repo = await insert_repo(async_session)
    await set_repo_function_churn(async_session, repo.id, None, 4)
    (await async_session.get(Repository, repo.id)).function_churn = stored
    for _ in range(2):
        assert await _follow_function_churn(
            async_session, repo.id, {"a.py": [50]}, gone=lambda path: False
        ) == (None, 4)
