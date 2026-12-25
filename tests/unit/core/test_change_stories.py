"""Stories of a window: grouped only on shared words and a shared place."""

from __future__ import annotations

import random

from repowise.core.changes import stories
from repowise.core.changes.ranking import ChangeFacts


def _ch(cid: str, title: str, *paths: str, lines: int = 100, category: str = "feature"):
    files = {p: lines for p in paths}
    return ChangeFacts(cid, title, None, {"c": lines}, category=category, files=files)


def _others(n: int = 12) -> list[ChangeFacts]:
    """Changes with nothing in common, so a shared word is worth something."""
    nouns = (
        "invoice ledger mailbox palette beacon turbine glacier walnut compass lantern harbor meadow"
    )
    verbs = "parses rotates paints greets weighs folds stacks sorts trims marks counts seals"
    pairs = list(zip(nouns.split(), verbs.split(), strict=True))[:n]
    return [_ch(f"x{i}", f"{a} {b} quickly", f"src/{a}/{b}.py") for i, (a, b) in enumerate(pairs)]


def _calls() -> list[ChangeFacts]:
    langs = ("C#", "Python", "TypeScript and JavaScript", "Rust")
    return [
        _ch(
            f"pr-{i}",
            f"feat(ingestion): resolve {n} calls by type (#{i})",
            "src/calls/a.py",
            f"src/calls/{i}.py",
            lines=900 - i,
        )
        for i, n in enumerate(langs)
    ]


def test_one_change_per_language_is_one_story():
    [story] = stories.window_stories([*_others(), *_calls()])
    assert story.title == "Resolve calls by type"
    assert story.changes == ["pr-0", "pr-1", "pr-2", "pr-3"]
    assert story.paths == ["src/calls/a.py"]
    assert "4 titles share “resolve calls by type”" in story.why


def test_the_order_of_the_changes_does_not_matter():
    changes = [*_others(), *_calls()]
    before = stories.window_stories(changes)
    random.Random(3).shuffle(changes)
    assert stories.window_stories(changes) == before


def test_shared_words_in_unrelated_places_are_no_story():
    apart = [_ch(f"p{i}", "cache eviction policy", f"src/area{i}/x.py") for i in range(4)]
    assert stories.window_stories([*_others(), *apart]) == []


def test_one_place_with_unrelated_titles_is_no_story():
    here = [
        _ch("a", "feat(core): colour picker", "src/core/a.py"),
        _ch("b", "feat(core): retry webhook", "src/core/a.py"),
        _ch("c", "feat(core): export archive", "src/core/a.py"),
    ]
    assert stories.window_stories([*_others(), *here]) == []


def test_a_file_most_changes_touch_joins_nothing():
    changes = [_ch(c.change_id, c.title, "main.py") for c in _others()]
    changes += [_ch(f"p{i}", "cache eviction policy", "main.py") for i in range(2)]
    assert stories.window_stories(changes) == []


def test_a_phrase_needs_three_changes_and_names_the_story():
    titles = (
        "graphite dark mode",
        "readable avatars in dark mode",
        "dark mode for charts and tables",
    )
    dark = [_ch(f"d{i}", f"feat: {t}", "ui/theme/a.ts") for i, t in enumerate(titles)]
    [story] = stories.window_stories([*_others(), *dark])
    assert (story.title, len(story.changes)) == ("Dark mode", 3)
    assert stories.window_stories([*_others(), dark[1], dark[2]]) == []


def test_words_that_read_as_no_phrase_take_the_largest_changes_title():
    pair = [
        _ch("a", "walkthrough catalog pages", "ui/t/a.ts", lines=10),
        _ch("b", "one catalog holds every walkthrough", "ui/t/a.ts", lines=500),
    ]
    [story] = stories.window_stories([*_others(), *pair])
    assert story.title == "One catalog holds every walkthrough"
    assert "the words “catalog walkthrough”" in story.why


def test_titles_that_say_nothing_are_named_by_their_folder():
    poor = [
        _ch(f"w{i}", t, "src/billing/tax.py") for i, t in enumerate(("fix", "wip", "more fixes"))
    ]
    [story] = stories.window_stories([*_others(), *poor])
    assert story.title == "Changes in src/billing"
    assert stories.window_stories([*_others(), *poor[:2]]) == []


def test_one_title_on_every_merge_names_no_story():
    same = [_ch(f"m{i}", f"Develop jordan {i}", "src/billing/tax.py") for i in range(3)]
    [story] = stories.window_stories([*_others(), *same])
    assert story.title == "Changes in src/billing"


def test_plain_title():
    assert stories.plain_title("Fixes #24025: Validate items (#24026)") == "Validate items"
    assert stories.plain_title("[ui][table] feat(a)!: sort rows") == "sort rows"
    assert stories.plain_title("fix: closed ABC-12") == "closed"
    assert stories.plain_title(":sparkles: web/ui: login page") == "login page"
    assert stories.plain_title("Decode UTF-8 names (ENG-42)") == "Decode UTF-8 names"
    assert stories.plain_title("std::vector use") == "std::vector use"


def test_a_word_keeps_the_prefix_that_turns_it_round():
    pair = [
        _ch(f"u{i}", f"Un-ignore vendored {w}", "src/scan.py")
        for i, w in enumerate(("folders", "paths"))
    ]
    [story] = stories.window_stories([*_others(), *pair])
    assert story.title == "Un-ignore vendored"


def test_a_number_that_names_a_thing_stays():
    three = [
        _ch(f"u{i}", f"Decode UTF-8 {w}", "src/scan.py")
        for i, w in enumerate(("names", "bodies", "headers"))
    ]
    [story] = stories.window_stories([*_others(), *three])
    assert story.title == "Decode UTF-8"


def test_a_scope_or_a_revert_makes_no_story():
    scoped = [
        _ch(f"s{i}", f"web/ui: {w}", "web/a.ts")
        for i, w in enumerate(("login", "logout", "avatars"))
    ]
    undone = [
        _ch("a", "Cache archive reads", "src/c.py"),
        _ch("b", 'Revert "Cache archive reads"', "src/c.py"),
    ]
    assert stories.window_stories([*_others(), *scoped, *undone]) == []


def test_a_title_cut_inside_backticks_keeps_none():
    assert stories._quoted("a `b c` d", 3, 4) == "b"
    assert stories._quoted("a `b` d", 3, 4) == "`b`"
    assert stories._quoted("retry (with backoff) uploads", 0, 19) is None


def test_a_name_before_the_same_words_is_no_repeat():
    sites = [_ch(f"s{i}", f"{n}: switch to torznab", "src/sites/a.cs") for i, n in enumerate("pq")]
    [story] = stories.window_stories([*_others(), *sites])
    assert story.title == "Switch to torznab"


def test_bumps_docs_and_data_files_tell_no_story():
    bumps = [_ch(f"b{i}", "bump lodash catalog", "src/a/x.ts", category="deps") for i in range(4)]
    data = [_ch(f"j{i}", "third party licenses", "src/licenses.json") for i in range(4)]
    assert stories.window_stories([*_others(), *bumps, *data]) == []


def test_at_most_three_stories_and_no_change_twice():
    topics = ("amber falcon", "cobalt heron", "crimson otter", "violet badger")
    many = [
        _ch(f"{k}{i}", topic, f"src/{topic.split()[1]}/a.py")
        for k, topic in enumerate(topics)
        for i in range(3)
    ]
    found = stories.window_stories([*_others(), *many])
    ids = [cid for s in found for cid in s.changes]
    assert len(found) == stories.STORIES_MAX and len(ids) == len(set(ids))


def test_small_windows():
    assert stories.window_stories([]) == []
    assert stories.window_stories([_ch("a", "", "a.py")]) == []
    assert stories.window_stories(_calls()[:1]) == []
