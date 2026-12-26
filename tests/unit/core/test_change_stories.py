"""Stories of a window: the areas its titles declare, else its folders."""

from __future__ import annotations

import random

import pytest

from repowise.core.changes import stories
from repowise.core.changes.ranking import ChangeFacts


def _ch(cid: str, title: str, *paths: str, lines: int = 100, category: str = "feature"):
    files = {p: lines for p in paths}
    return ChangeFacts(cid, title, None, {"c": lines}, category=category, files=files)


def _others(n: int = 8, scoped: bool = True) -> list[ChangeFacts]:
    """Changes with an area each, too small to be a story."""
    nouns = (
        *("invoice", "ledger", "mailbox", "palette", "beacon"),
        *("turbine", "glacier", "walnut", "compass", "lantern"),
    )
    return [
        _ch(f"x{i}", f"fix({a}): seal {a}" if scoped else f"Seal {a}", f"src/{a}/x.py")
        for i, a in enumerate(nouns[:n])
    ]


def _calls() -> list[ChangeFacts]:
    langs = ("C#", "Python", "TypeScript and JavaScript", "Rust")
    return [
        _ch(f"pr-{i}", f"feat(ingestion): resolve {n} calls by type (#{i})", "src/calls/a.py")
        for i, n in enumerate(langs)
    ]


def test_a_declared_scope_is_the_story_and_its_main_thread_leads():
    big = _ch("big", "fix(ingestion): read archives", "src/calls/z.py", lines=9000)
    [story] = stories.window_stories([*_others(), big, *_calls()])
    assert (story.title, story.paths) == ("Ingestion", ["src/calls"])
    assert story.changes == ["pr-0", "pr-1", "pr-2", "pr-3", "big"]
    assert story.why == "5 of 13 changes (38%), 4 of them on “resolve … calls by type”."


def test_the_order_of_the_changes_does_not_matter():
    changes = [*_others(), *_calls()]
    before = stories.window_stories(changes)
    random.Random(3).shuffle(changes)
    assert stories.window_stories(changes) == before


@pytest.mark.parametrize(
    "title",
    [
        "fix(code-health): {}",
        "[code_health] {}",
        "[3/n] [code-health] {}",
        "code-health: {}",
        ":bug: Code-Health: {}",
        "feat(code-health, web)!: {}",
        "Fixes #12: ABC-3 code-health: {}",
        "fix(@code-health): {}",
        "✨ fix: code-health: {}",
    ],
)
def test_every_way_to_declare_an_area(title):
    three = [_ch(f"c{i}", title.format(w), "a.py") for i, w in enumerate(("one", "two", "six"))]
    [story] = stories.window_stories([*_others(), *three])
    assert (story.title, len(story.changes)) == ("Code Health", 3)


@pytest.mark.parametrize(
    "title",
    [
        "fix: {}",
        "[WIP] {}",
        "chore(deps): {}",
        "ENG-42: {}",
        "#7: {}",
        "[5.2.x] {}",
        "release/9.0: {}",
        "Added: {}",
    ],
)
def test_a_kind_or_an_issue_is_no_area(title):
    category = "deps" if "deps" in title else "fix"
    some = [
        _ch(f"c{i}", title.format(w), "a.py", category=category)
        for i, w in enumerate(("one", "two", "six"))
    ]
    assert stories.window_stories([*_others(), *some]) == []


def test_an_area_of_docs_and_tests_and_a_revert_tell_no_story():
    notes = [_ch(f"d{i}", f"docs(guide): page {i}", category="docs") for i in range(4)]
    undone = [_ch(f"r{i}", 'Revert "feat(cache): warm it"', "src/c.py") for i in range(4)]
    assert stories.window_stories([*_others(), *notes, *undone]) == []


def test_a_few_changes_of_a_busy_window_are_no_story():
    busy = [_ch(f"b{i}", f"fix(area{i}): seal", "a.py") for i in range(100)]
    five = [_ch(f"w{i}", f"fix(web): part {i}", "a.py") for i in range(5)]
    assert stories.window_stories([*busy, *five]) == []
    assert stories.window_stories([*busy[:90], *five])[0].title == "Web"


def test_without_scopes_the_folder_is_the_area():
    views = [_ch(f"v{i}", f"Seal view {i}", f"src/shop/views/{i}.py") for i in range(4)]
    data = [_ch(f"j{i}", f"Update data {i}", "src/lang/all.json") for i in range(4)]
    [story] = stories.window_stories([*_others(scoped=False), *views, *data])
    assert (story.title, story.paths) == ("Shop Views", ["src/shop/views"])
    assert story.changes == ["v0", "v1", "v2", "v3"]


def test_a_folder_gives_way_to_the_ones_inside_that_hold_half_of_it():
    def at(folder: str, n: int) -> list[ChangeFacts]:
        return [_ch(f"{folder}{i}", f"Seal {i}", f"{folder}/{i}.py".lstrip("/")) for i in range(n)]

    rest = _others(10, scoped=False)
    inner = stories.window_stories([*rest, *at("db/sql", 3), *at("db/orm", 1)])
    assert [s.title for s in inner] == ["SQL"]
    outer = stories.window_stories(
        [*rest, *at("db/sql", 3), *at("db/orm", 2), *at("db/x", 2), *at("", 2)]
    )
    assert [(s.title, len(s.changes)) for s in outer] == [("DB", 7)]


def test_a_folder_most_of_the_window_works_in_says_nothing():
    changes = [_ch(f"c{i}", f"Seal {i}", f"shop/{'abcdefghijkl'[i]}/x.py") for i in range(12)]
    assert stories.window_stories(changes) == []


def test_a_branch_name_on_every_merge_is_no_thread():
    same = [_ch(f"m{i}", f"Develop jordan {i}", "src/billing/tax.py") for i in range(4)]
    [story] = stories.window_stories([*_others(scoped=False), *same])
    assert story.why == "4 of 12 changes (33%)."


@pytest.mark.parametrize(
    ("title", "said"),
    [
        ("support GPT-4 vision input {}", "support GPT-4 vision input"),
        ("add drag and drop rows {}", "add drag and drop rows"),
        ("jump to Go module cache {}", "jump to Go module cache"),
        ("stop it. Retry the upload {}", "Retry the upload"),
        ("sort rows, thanks @jsmith {}", "sort rows thanks"),
    ],
)
def test_a_thread_is_quoted_as_the_titles_write_it(title, said):
    three = [_ch(f"m{i}", f"fix(web): {title.format(w)}") for i, w in enumerate("abc")]
    [story] = stories.window_stories([*_others(), *three])
    assert story.why.endswith(f"3 of them on “{said}”.")


def test_a_merge_title_names_no_branch():
    merges = [
        _ch(f"m{i}", f"Merge pull request #{i} from jo/x{i}", "src/tax/a.py") for i in range(3)
    ]
    [story] = stories.window_stories([*_others(scoped=False), *merges])
    assert (story.title, story.why) == ("Tax", "3 of 11 changes (27%).")


def test_two_folders_of_one_name_are_told_apart():
    def at(folder: str) -> list[ChangeFacts]:
        return [_ch(f"{folder}{i}", f"Seal {i}", f"{folder}/{i}.py") for i in range(4)]

    changes = [*_others(scoped=False), *at("web/billing"), *at("api/billing")]
    assert [s.title for s in stories.window_stories(changes)] == ["api/billing", "web/billing"]


def test_two_scopes_of_one_name_are_told_apart():
    same = [_ch(f"{a}{i}", f"fix({a}/auth): seal {i}") for a in ("api", "web") for i in range(3)]
    found = stories.window_stories([*_others(), *same])
    assert [s.title for s in found] == ["api/auth", "web/auth"]


@pytest.mark.parametrize("scope", ["python3.12", "解析器", "docs-infra"])
def test_a_scope_that_looks_like_a_version_or_a_kind_is_an_area(scope):
    three = [_ch(f"c{i}", f"{scope}: seal {i}") for i in range(3)]
    [story] = stories.window_stories([*_others(), *three])
    assert len(story.changes) == 3


def test_a_folder_of_chores_is_no_story():
    here = [
        _ch(f"m{i}", f"Seal {i}", "src/tax/a.py", category="chore" if i else "fix")
        for i in range(4)
    ]
    assert stories.window_stories([*_others(scoped=False), *here]) == []


def test_a_phrase_that_repeats_the_area_is_no_thread():
    same = [_ch(f"m{i}", f"feat(dark-mode): dark mode {w}", "a.py") for i, w in enumerate("abc")]
    [story] = stories.window_stories([*_others(), *same])
    assert "of them" not in story.why


def test_at_most_three_stories_and_no_change_twice():
    many = [
        _ch(f"{k}{i}", f"fix({k}): part {i}", "a.py")
        for k in ("amber", "cobalt", "crimson", "violet")
        for i in range(3)
    ]
    found = stories.window_stories(many)
    ids = [cid for s in found for cid in s.changes]
    assert len(found) == stories.STORIES_MAX and len(ids) == len(set(ids))


def test_a_quiet_window_is_its_own_list():
    assert stories.window_stories([]) == []
    assert stories.window_stories(_calls() * 2) == []
    assert stories.window_stories([_ch(f"e{i}", "") for i in range(12)]) == []
