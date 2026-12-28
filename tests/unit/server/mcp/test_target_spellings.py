"""A path written the way Windows, an editor or a shell writes it finds the indexed file."""

from __future__ import annotations

import pytest

from repowise.server.mcp_server import get_context, get_why
from repowise.server.repo_paths import stored_target

_PATH = "src/auth/service.py"
_SPELLINGS = ("src\\auth\\service.py", ".\\src\\auth\\service.py", "./src/auth/service.py")


@pytest.mark.asyncio
@pytest.mark.parametrize("member", ["", "::AuthService"])
async def test_get_context_reads_every_spelling_as_the_stored_path(setup_mcp, tmp_path, member):
    want = (await get_context([_PATH + member]))["targets"][_PATH + member]
    assert "error" not in want
    for written in (*_SPELLINGS, str(tmp_path / _PATH)):
        cards = (await get_context([written + member]))["targets"]
        assert cards == {written + member: want}


@pytest.mark.asyncio
async def test_two_spellings_of_one_file_both_get_its_card(setup_mcp):
    cards = (await get_context([_SPELLINGS[0], _PATH]))["targets"]
    assert list(cards) == [_SPELLINGS[0], _PATH]
    assert cards[_SPELLINGS[0]] == cards[_PATH]


@pytest.mark.asyncio
async def test_get_why_reads_every_spelling_as_the_stored_path(setup_mcp, tmp_path):
    want = await get_why(targets=[_PATH])
    assert want["candidates"]
    for written in (*_SPELLINGS, str(tmp_path / _PATH)):
        for reply in (await get_why(targets=[written]), await get_why(query=written)):
            assert reply["path"] == _PATH
            assert reply["candidates"] == want["candidates"]


@pytest.mark.asyncio
async def test_two_spellings_of_one_file_get_the_full_path_answer(setup_mcp):
    assert await get_why(targets=[_PATH, _SPELLINGS[0]]) == await get_why(targets=[_PATH])


@pytest.mark.parametrize(
    "target",
    ["Client.send", "Store::Find", "src/auth/", "component:web", "@scope/pkg", "../up.py", "./", "\\src\\a.py"],
)
def test_any_other_target_stays_as_written(tmp_path, target):
    assert stored_target(target, str(tmp_path)) == target


def test_a_path_outside_the_repo_stays_as_written(tmp_path):
    outside = str(tmp_path.parent / "elsewhere" / "a.py")
    assert stored_target(outside, str(tmp_path)) == outside
    assert stored_target(f"{outside}::f", str(tmp_path)) == f"{outside}::f"
