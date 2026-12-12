"""Git submodules the index skipped are named, not read as absent code.

The last index stores the skipped ``.gitmodules`` entries on the repository
row. get_overview lists them, get_context says a target inside one is an
unindexed submodule, and get_answer adds one line when the question names one.
A repository without any gets byte-identical replies.
"""

from __future__ import annotations

import json

import pytest

from repowise.core.persistence.crud import (
    UNINDEXED_SUBMODULES_KEY,
    keep_analysis_ran,
    record_unindexed_submodules,
    unindexed_submodules,
)
from repowise.core.persistence.models import Repository
from repowise.server.mcp_server._submodules import (
    overview_fields,
    submodule_at,
    submodules_named_line,
)
from repowise.server.mcp_server.tool_context.targets import _resolve_one_target

LIBFOO = {"path": "vendor/libfoo", "url": "https://example.com/org/libfoo.git"}
BAR = {"path": "third_party/bar", "url": ""}


def _repo(submodules: list[dict[str, str]] | None = None) -> Repository:
    repo = Repository(id="r", name="r", local_path="/r", settings_json='{"tech_stack": []}')
    if submodules is not None:
        record_unindexed_submodules(repo, submodules)
    return repo


@pytest.fixture
async def skipped(session, setup_mcp) -> Repository:
    repo = await session.get(Repository, setup_mcp)
    record_unindexed_submodules(repo, [LIBFOO, BAR])
    await session.commit()
    return repo


def test_the_stored_list_merges_and_an_empty_list_clears_the_key() -> None:
    repo = _repo([LIBFOO, BAR])
    assert unindexed_submodules(repo) == [LIBFOO, BAR]
    assert json.loads(repo.settings_json)["tech_stack"] == []
    record_unindexed_submodules(repo, [])
    assert json.loads(repo.settings_json) == {"tech_stack": []}
    assert unindexed_submodules(repo) == []
    assert unindexed_submodules(None) == []


def test_a_wholesale_settings_replace_keeps_the_list() -> None:
    old = _repo([LIBFOO]).settings_json
    assert keep_analysis_ran(old, {"exclude_patterns": []}) == {
        "exclude_patterns": [],
        UNINDEXED_SUBMODULES_KEY: [LIBFOO],
        "tech_stack": [],
    }
    assert keep_analysis_ran('{"tech_stack": []}', {"a": 1}) == {"a": 1, "tech_stack": []}


@pytest.mark.parametrize(
    ("target", "hit"),
    [
        ("vendor/libfoo", LIBFOO),
        ("vendor/libfoo/", LIBFOO),
        ("./vendor/libfoo/src/x.c", LIBFOO),
        ("libfoo", LIBFOO),
        ("third_party/bar", BAR),
        ("vendor/libfoobar", None),
        ("vendor", None),
        ("src/libfoo/x.c", None),
    ],
)
def test_a_target_matches_a_submodule_it_is_in_or_names(target, hit) -> None:
    assert submodule_at(_repo([LIBFOO, BAR]), target) == hit


@pytest.mark.parametrize(
    ("question", "named"),
    [
        (
            "How does vendor/libfoo parse input?",
            "vendor/libfoo (https://example.com/org/libfoo.git)",
        ),
        ("Where does LIBFOO allocate?", "vendor/libfoo"),
        ("What calls third_party/bar/api.c?", "third_party/bar"),
        ("Is libfoo.", "vendor/libfoo"),
    ],
)
def test_a_question_naming_a_submodule_gets_one_line(question, named) -> None:
    line = submodules_named_line(_repo([LIBFOO, BAR]), question)
    assert line is not None and line.startswith(named)
    assert line.endswith("is a git submodule that this index does not include.")


@pytest.mark.parametrize(
    "question",
    ["How does libfoobar work?", "What reads libfoo.c?", "Where is the barrier?", "my-libfoo"],
)
def test_other_questions_get_no_line(question) -> None:
    assert submodules_named_line(_repo([LIBFOO, BAR]), question) is None


def test_basenames_shorter_than_three_characters_are_not_matched() -> None:
    repo = _repo([{"path": "ui", "url": ""}])
    assert submodules_named_line(repo, "How does ui render?") is None


def test_the_overview_block_is_capped_with_a_total() -> None:
    assert overview_fields(_repo()) == {}
    many = [{"path": f"vendor/lib{i:02}", "url": ""} for i in range(12)]
    fields = overview_fields(_repo(many))
    assert len(fields["submodules_not_indexed"]) == 10
    assert fields["submodules_not_indexed_total"] == 12
    assert "submodules_not_indexed_total" not in overview_fields(_repo([LIBFOO]))


@pytest.mark.asyncio
async def test_get_overview_lists_the_skipped_submodules(skipped) -> None:
    from repowise.server.mcp_server import get_overview

    result = await get_overview()
    assert result["submodules_not_indexed"] == [LIBFOO, BAR]
    assert "submodules_not_indexed_total" not in result


@pytest.mark.asyncio
async def test_get_overview_leaves_the_block_out_without_submodules(setup_mcp) -> None:
    from repowise.server.mcp_server import get_overview

    assert "submodules_not_indexed" not in await get_overview()


@pytest.mark.asyncio
async def test_get_context_names_the_submodule_instead_of_not_found(session, skipped) -> None:
    card = await _resolve_one_target(session, skipped, "vendor/libfoo", None, True)
    assert card == {
        "target": "vendor/libfoo",
        "error": (
            "vendor/libfoo is a git submodule (https://example.com/org/libfoo.git) "
            "that is not indexed"
        ),
    }
    card = await _resolve_one_target(session, skipped, "bar", None, True)
    assert card["error"] == "third_party/bar is a git submodule that is not indexed"
    # A found target and an ordinary miss do not move.
    found = await _resolve_one_target(session, skipped, "src/auth/service.py", None, True)
    assert "error" not in found
    miss = await _resolve_one_target(session, skipped, "nowhere/x.py", None, True)
    assert miss["error"].startswith("Target not found")


@pytest.mark.asyncio
async def test_get_answer_adds_the_line_only_when_the_question_names_one(
    skipped, monkeypatch
) -> None:
    from repowise.server.mcp_server import get_answer

    monkeypatch.setenv("REPOWISE_ANSWER_DISABLE_CACHE", "1")
    named = await get_answer(question="How does vendor/libfoo handle auth?")
    assert named["submodules_note"] == (
        "vendor/libfoo (https://example.com/org/libfoo.git) is a git submodule "
        "that this index does not include."
    )
    other = await get_answer(question="How does the auth service work?")
    assert "submodules_note" not in other
