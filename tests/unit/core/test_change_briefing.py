"""The "since you looked" briefing: window, deterministic sections, shapes kept once,
prose written once per window and depth, and held to its rules."""

from __future__ import annotations

import json
import subprocess
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core.changes import briefing as br
from repowise.core.changes.brief_text import show_refs
from repowise.core.changes.structure import MEASURED, UNCERTAIN


def _git(root: Path, *args: str, when: str | None = None) -> str:
    env = {
        "PATH": __import__("os").environ["PATH"],
        "GIT_AUTHOR_NAME": "Ann",
        "GIT_AUTHOR_EMAIL": "ann@example.com",
        "GIT_COMMITTER_NAME": "Ann",
        "GIT_COMMITTER_EMAIL": "ann@example.com",
        "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", ""),
    }
    if when:  # the commit's time on the main line, as its stored change says
        env |= {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    return subprocess.run(
        ["git", *args], cwd=root, env=env, check=True, capture_output=True, text=True
    ).stdout.strip()


class _Provider:
    provider_name = "fake"
    model_name = "fake-1"

    def __init__(self, reply: str | Exception, stop_reason: str = "end_turn") -> None:
        self.reply = reply
        self.stop_reason = stop_reason
        self.calls: list[tuple[str, str]] = []

    async def generate(self, system, user, **kw):
        self.calls.append((system, user))
        # The call is spent under the briefing's own label.
        tracker = getattr(self, "_cost_tracker", None)
        self.operations = [*getattr(self, "operations", []), getattr(tracker, "_operation", None)]
        if isinstance(self.reply, Exception):
            raise self.reply
        return SimpleNamespace(content=self.reply, stop_reason=self.stop_reason)


def _use(monkeypatch, provider: _Provider) -> None:
    monkeypatch.setattr(br, "prose_wanted", lambda _root: True)
    monkeypatch.setattr(
        "repowise.core.changes.summary.build_provider",
        lambda _root, tracker: setattr(provider, "_cost_tracker", tracker) or provider,
    )


_REMOVED = {
    "kind": "api",
    "change_id": "pr-7",
    "change": "removed",
    "symbol": "connect",
    "symbol_id": "c.py::Client::connect",
    "path": "c.py",
}
_UNKNOWN = {
    "kind": "api",
    "change_id": "pr-8",
    "change": "signature",
    "effect": "unknown",
    "symbol": "get",
    "symbol_id": "g.py::get",
    "path": "g.py",
}
_COV = {"api_checked": 30, "api_eligible": 487, "complete": False, "structure_failed": 0}


def _section(text: str, heading: str) -> str:
    return text.split(heading, 1)[1].split("\n## ", 1)[0]


def test_prose_is_held_to_its_rules():
    text = br.hold_prose(
        "## What is different now\n- a b c\n\n## The short version\n- Ranges work — at last [pr-7] [pr-99]",
        {"pr-7"},
    )
    assert "—" not in text
    assert "[pr-7]" in text and "[pr-99]" not in text
    # A line of the material cited as if it were a change is no reference.
    numbers = br.hold_prose(
        "## The short version\n- 243 changes across 15 components. [Numbers line]\n\n"
        "## What is different now\n- a b c [Numbers: 243 changes] [pr-7]\n"
        "- See [Window](https://example.com/w), `list[numbers]`, `items[numbers: n]` and the [measured] value"
        " [Structural facts (measured)]",
        {"pr-7"},
    )
    assert "[Numbers line]" not in numbers and "[Numbers:" not in numbers
    assert "[Structural facts" not in numbers
    assert "- 243 changes across 15 components.\n" in numbers and "a b c [pr-7]" in numbers
    # A link's text, code and an ordinary word in brackets are no material label.
    assert (
        "[Window](https://example.com/w), `list[numbers]`, `items[numbers: n]` and the [measured] value"
        in numbers
    )
    # A briefing always says what might break, even when the model left it out.
    assert br.NOTHING_BREAKS in _section(text, br.MIGHT_BREAK)
    # Left out by the model while measured facts exist: the facts are listed, never "nothing".
    filled = br.hold_prose(
        "## What is different now\n- a b c\n\n## The short version\n- x", {"pr-7"}, [_REMOVED]
    )
    assert "public declaration Client.connect in c.py removed [pr-7]" in filled
    assert br.NOTHING_BREAKS not in filled and filled.count(br.MIGHT_BREAK) == 1


def test_the_model_cannot_talk_a_measured_break_away():
    reply = f"## What is different now\n- a b c\n\n## The short version\n- x [pr-7]\n\n{br.MIGHT_BREAK}\n\n{br.NOTHING_BREAKS}"
    held = br.hold_prose(reply, {"pr-7"}, [_REMOVED], cov=_COV)
    body = _section(held, br.MIGHT_BREAK)
    assert "Client.connect" in body and br.NOTHING_BREAKS not in body
    # The scope of the check is said under it, always.
    assert "Checked 30 of 487 production changes" in body


def test_a_break_cited_on_an_unrelated_change_is_replaced():
    # pr-9 is a real change of the window, but nothing measured breaks in it.
    reply = f"## What is different now\n- a b c\n\n## The short version\n- x\n\n{br.MIGHT_BREAK}\n\n- `send` now needs a token [pr-9] [pr-7]"
    body = _section(br.hold_prose(reply, {"pr-7", "pr-9"}, [_REMOVED]), br.MIGHT_BREAK)
    assert "[pr-9]" not in body and "Client.connect" in body
    # Nothing measured: any break the model claims is dropped.
    reply = f"## What is different now\n- a b c\n\n## The short version\n- x\n\n{br.MIGHT_BREAK}\n\n- `send` was removed [pr-9]"
    assert "[pr-9]" not in _section(br.hold_prose(reply, {"pr-9"}, []), br.MIGHT_BREAK)
    # A citation of a change the model was not given is dropped everywhere.
    assert "[pr-5]" not in br.hold_prose(
        "## What is different now\n- a b c\n\n## The short version\n- y [pr-5]", {"pr-7"}
    )


def _bullet(line: str, known: set[str], material: str | None = None) -> str:
    reply = f"## The short version\n- {line}\n\n## What is different now\n- a"
    held = br.hold_prose(reply, known, material=material)
    return _section(held, br.SHORT_SECTION).strip().removeprefix("- ")


@pytest.mark.parametrize(
    ("line", "held"),
    [
        ("Faster [pr-7, pr-8]", "Faster [pr-7] [pr-8]"),
        ("Faster [pr-7; pr-99 range noted above].", "Faster [pr-7]."),
        ("Faster [pr-7 and commit-ab12cd]", "Faster [pr-7] [commit-ab12cd]"),
        ("Faster [pr-98, pr-99], safer [pr-8]", "Faster, safer [pr-8]"),
        ("Faster [pr-99 noted above], safer [see pr-98, #7].", "Faster, safer."),
        ("The [opt-in only] mode and [pr-7](https://x.dev)", None),
    ],
)
def test_each_citation_is_one_change_of_the_window(line, held):
    assert _bullet(line, {"pr-7", "pr-8", "commit-ab12cd"}) == (held or line)


@pytest.mark.parametrize(
    ("line", "held"),
    [
        ("40 fixes, with 8 features", "Fixes, with features"),
        ("Search got about 12 small fixes and 1,200 commits", "Search got small fixes and commits"),
        ("The 40 changes", "The changes"),
        ("20 of the 58 changes touch search", "Some of the changes touch search"),
        # Given by the material, in its words or as the same count of changes.
        ("58 changes, and 32 of 58 changes went to search", None),
        ("58 PRs merged, 3 features in one", None),
        ("5 changes on calls by type", None),
        # A limit the product has, code, a link's text, a year.
        ("Reads up to 500 commits, `3 fixes`, [the 4 fixes](https://x.dev), 2025 features", None),
        ("Codes, e.g. 4 fixes, moved. 6 fixes too", "Codes, e.g. fixes, moved. Fixes too"),
        # Not a count of changes.
        ("Python 3 fixes land, #40 fixes a crash, 0.12 changes the default, 5 retries", None),
    ],
)
def test_a_count_of_changes_the_material_does_not_give_is_taken_out(line, held):
    material = (
        "Numbers: 58 changes\nSearch: 32 of 58 changes, 5 of them on “calls”"
        "\n- [pr-7] feat: 3 features for Python 3, limit 500 (#40)"
    )
    assert _bullet(line, set(), material) == (held or line)


def test_the_measured_sections_are_never_the_models():
    # Acceptance (round 2): the model cites every right change and still denies the break.
    denial = "Both changes keep compatibility for existing callers [pr-7] [pr-9]."
    shape = {"files": {"added": 2}, "dependencies": [], "links_total": 3, "read": 2}
    reply = (
        "## What is different now\n- a b c\n\n## The short version\n- x\n\n"
        f"{br.SHAPE}\n\n90 files were added [pr-7].\n\n{br.MIGHT_BREAK}\n\n{denial}\n\n"
        "## Keep in mind\n- y"
    )
    second = {**_REMOVED, "symbol": "close", "symbol_id": "c.py::Client::close"}
    for depth in br.DEPTHS:
        held = br.hold_prose(
            reply,
            {"pr-7", "pr-9"},
            [_REMOVED, second, _UNKNOWN],
            depth=depth,
            cov={**_COV, "changes": 9},
            shape=shape,
        )
        assert denial not in held and "90 files" not in held
        assert held.count(br.SHAPE) == 1 and held.count(br.MIGHT_BREAK) == 1
        # The order is kept: shape, then what might break, before "Keep in mind".
        assert held.index(br.SHAPE) < held.index(br.MIGHT_BREAK) < held.index("## Keep in mind")
        # Scoped to the changes read for structure, never a window total.
        assert "In the 2 of 9 changes read for structure: 2 new production files" in held
        assert (
            "no dependency added or removed (version changes and references to folders in this repository are not counted)"
            in held
        )
        body = _section(held, br.MIGHT_BREAK)
        # Two removals in one change: both kept, the possible one said as not confirmed.
        assert "[pr-8]" in body and "not confirmed" in body
        if depth == "technical":
            assert "Client.connect" in body and "Client.close" in body
        else:
            assert "2 public declarations were removed" in body


@pytest.mark.parametrize(
    "heading",
    [
        "## What might break",
        "## Breaking changes",
        "## Shape of the changes",
        "## Structural changes",
    ],
)
def test_a_measured_section_under_another_heading_is_still_dropped(heading):
    reply = (
        "## What is different now\n- a b c\n\n## The short version\n- x\n\n"
        f"{heading}\n\nNothing here breaks anyone [pr-7].\n\n## Keep in mind\n- y"
    )
    held = br.hold_prose(reply, {"pr-7"}, [_REMOVED], cov=_COV, shape={"files": {}})
    assert "Nothing here breaks anyone" not in held and heading not in held
    assert "Client.connect" in _section(held, br.MIGHT_BREAK)


@pytest.mark.parametrize(
    "heading", ["# Breaking changes", "### Compatibility", "### Shape of the code"]
)
def test_a_measured_topic_under_a_heading_inside_a_section_is_dropped(heading):
    reply = (
        "## What is different now\n\n### Search\n- finds sections [pr-7]\n\n"
        f"{heading}\n- nothing breaks [pr-7]\n\n### Access\n- tokens checked\n\n"
        "### Circuit breakers and breakpoints\n- retries back off\n\n"
        "## The short version\n- x"
    )
    held = br.hold_prose(reply, {"pr-7"}, [_REMOVED])
    assert "nothing breaks" not in held and heading not in held
    # Theme subheadings and what follows the dropped block stay.
    assert "### Search\n- finds sections [pr-7]" in held and "### Access\n- tokens checked" in held
    # A theme whose words only contain "break" is no break section.
    assert "### Circuit breakers and breakpoints\n- retries back off" in held


def test_the_prose_key_moves_with_what_its_measured_sections_say():
    from repowise.core.changes.interface import Interface
    from repowise.core.changes.ranking import ChangeFacts, Coverage, Shape, WindowFacts

    when = datetime(2026, 3, 10, tzinfo=UTC)
    row = SimpleNamespace(change_id="pr-1", category="fix", forge_ref="#1", files_json="[]")

    def key(api: list[dict], dependencies: list | None) -> str:
        change = ChangeFacts("pr-1", "t", when, {"core": 5}, shape=Shape(dependencies=dependencies))
        facts = WindowFacts(
            [row], [change], {}, {}, {}, Coverage(1, 1, 0), interface=Interface(api)
        )
        return br.window_key(facts, "plain")

    removed = {**_REMOVED, "change_id": "pr-1"}
    base = key([removed], [])
    assert key([removed], None) != base  # an unread manifest
    assert key([{**removed, "reason": "moved"}], []) != base
    assert key([removed], []) == base  # same data, same key


def test_the_shape_line_says_unmeasured_never_none():
    shape = {"files": {"added": 1}, "dependencies_total": 0, "links_total": 0, "read": 3}
    line = br.shape_line({**shape, "dependencies_unread": 3, "links_unread": 3}, 10)
    assert (
        "dependencies not measured" in line
        and "connections involving the files added not measured" in line
    )
    assert "0 dependenc" not in line and "no dependency" not in line
    line = br.shape_line({**shape, "dependencies_unread": 1}, 3)
    assert line.startswith("1 new production file,")  # all read: no scope
    assert "(not measured in 1 of the 3 read)" in line
    assert (
        br.shape_line({"files": {}, "read": 0}, 5)
        == "The structure of none of the 5 changes was read."
    )
    # Nothing found: still scoped, and version bumps still said as not counted.
    assert br.shape_line({"files": {}, "read": 2}, 5) == (
        "No structural change measured in the 2 of 5 changes read for structure"
        " (dependency version changes and references to folders in this repository are not counted)."
    )


@pytest.mark.parametrize(
    "reply", ["", "   \n ", "Sorry, I can't help with that.", '{"briefing": "x"}']
)
def test_a_reply_that_is_no_briefing_is_rejected(reply):
    assert br.hold_prose(reply, {"pr-7"}, [_REMOVED]) is None


def test_an_unknown_signature_effect_is_uncertain_never_incompatible():
    assert br.certainty(_UNKNOWN) == UNCERTAIN and br.certainty(_REMOVED) == MEASURED
    assert "possible change, not confirmed" in br._fact_text(_UNKNOWN)
    assert "public" not in br._fact_text(_UNKNOWN)
    moved = {**_REMOVED, "certainty": UNCERTAIN, "reason": "moved to d.py"}
    assert "possible removal, not confirmed: moved to d.py" in br._fact_text(moved)
    # Uncertain rows alone are no break: "nothing measured" stays true.
    assert br.NOTHING_BREAKS in br.measured_breaks([_UNKNOWN], "technical")
    assert br.qualified("a/b.py::Client::send") == "Client.send"


def test_refs_show_each_citation_as_its_forge_names_it():
    refs = {"pr-7": "#7", "mr-3": "!3"}
    assert br.cited_refs("a [pr-7] b [mr-3] c [pr-9]", refs) == refs
    assert show_refs("a [pr-7] b [mr-3]", refs) == "a (#7) b (!3)"


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str, str]:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "commit.gpgsign", "false")
    (root / "src" / "a.py").write_text("def a(x):\n    return x\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "chore: seed", when="2026-02-18T00:00:00Z")
    seed = _git(root, "rev-parse", "HEAD")
    (root / "tests").mkdir()
    (root / "tests" / "test_a.py").write_text("def test_a():\n    pass\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "test: a (#6)", when="2026-03-07T00:00:00Z")
    (root / "src" / "a.py").write_text("def a(x, y):\n    return x\n", encoding="utf-8")
    (root / "src" / "web.py").write_text("def w():\n    return 3\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "feat: web (#7)", when="2026-03-10T00:00:00Z")
    return root, seed, _git(root, "rev-parse", "HEAD")


def _row(cid: str, sha: str, when: datetime, files: list[dict]) -> dict:
    return {
        "change_id": cid,
        "identity_kind": "pr",
        "identity_value": cid.split("-")[-1],
        "shape": "squash",
        "forge": "github",
        "forge_ref": f"#{cid.split('-')[-1]}",
        "title": f"title of {cid}",
        "merged_at": when,
        "head_sha": sha,
        "author_name": "Ann",
        "author_email": "ann@example.com",
        "commit_shas_json": json.dumps([sha]),
        "files_json": json.dumps(files),
        "files_changed": len(files),
        "category": "feature",
        "metadata_source": "git",
    }


@pytest.fixture
async def seeded(tmp_path, repo):
    """A store with three changes: production code, tests only, and an older one."""
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.crud import upsert_changes
    from repowise.core.persistence.database import get_session
    from repowise.core.persistence.models import GraphNode

    root, seed, head = repo
    newest = datetime(2026, 3, 10, tzinfo=UTC)
    rows = [
        _row(
            "pr-7",
            head,
            newest,
            [
                {"path": "src/a.py", "added": 1, "deleted": 1},
                {"path": "src/web.py", "added": 2, "deleted": 0},
            ],
        ),
        _row(
            "pr-6",
            _git(root, "rev-parse", f"{head}^"),
            newest - timedelta(days=3),
            [{"path": "tests/test_a.py", "added": 9, "deleted": 0}],
        ),
        _row(
            "pr-1",
            seed,
            newest - timedelta(days=20),
            [{"path": "src/a.py", "added": 2, "deleted": 0}],
        ),
    ]
    engine = create_engine(f"sqlite+aiosqlite:///{(tmp_path / 'wiki.db').as_posix()}")
    await init_db(engine)
    factory = create_session_factory(engine)
    async with get_session(factory) as session:
        repo_id = (await upsert_repository(session, name="repo", local_path=str(root))).id
        await upsert_changes(session, repo_id, rows)
        for path in ("src/a.py", "src/web.py", "tests/test_a.py"):
            session.add(GraphNode(repository_id=repo_id, node_id=path, language="python"))
    yield factory, repo_id, root, newest
    await engine.dispose()


@pytest.mark.asyncio
async def test_a_window_is_ranked_and_its_shapes_read_once(seeded, monkeypatch):
    factory, repo_id, root, _newest = seeded
    monkeypatch.setattr(br, "prose_wanted", lambda _root: False)
    first = await br.briefing(factory, repo_id, root, br.Request(), wait=0)
    assert first["window"]["changes"] == 2  # 7 days back from the newest change
    assert first["window"]["production_changes"] == 1
    assert first["prose_status"] == "off"
    done = await br.briefing(factory, repo_id, root, br.Request(), wait=None)
    assert done["coverage"]["structure_pending"] == 0
    assert done["coverage"]["structure_read"] == 1
    theme = done["themes"][0]
    assert theme["highlight"] and [c["id"] for c in theme["changes"]] == ["pr-7"]
    assert theme["signals"]["lines"] == 4 and theme["signals"]["files_added"] == 1
    assert theme["signals"]["breaking"] == 1  # the window's own compare, not a second one
    assert done["shape"]["files"]["added"] == 1
    assert [r["symbol"] for r in done["might_break"]] == ["a"]
    assert done["might_break"][0]["change_id"] == "pr-7"
    assert done["other_changes"] == 1

    import repowise.core.changes.collect as collect

    async def never(*a, **k):
        raise AssertionError("shape read twice")

    monkeypatch.setattr(collect, "change_structure", never)
    wide = await br.briefing(factory, repo_id, root, br.Request(window="30d"), wait=None)
    assert wide["window"]["changes"] == 3 and wide["coverage"]["structure_pending"] == 0


@pytest.mark.asyncio
async def test_prose_is_written_once_per_window_and_depth(seeded, monkeypatch):
    factory, repo_id, root, newest = seeded
    provider = _Provider(
        "## What is different now\n- a b c\n\n## The short version\n- A web entry point [pr-7] [pr-404]"
    )
    monkeypatch.setattr(br, "prose_wanted", lambda _root: True)
    monkeypatch.setattr(
        "repowise.core.changes.summary.build_provider",
        lambda _root, tracker: setattr(provider, "_cost_tracker", tracker) or provider,
    )
    got = await br.briefing(factory, repo_id, root, br.Request(depth="technical"), wait=None)
    assert got["prose_status"] == "ready"
    assert "[pr-7]" in got["prose"] and "[pr-404]" not in got["prose"]
    assert br.MIGHT_BREAK in got["prose"]
    system, material = provider.calls[0]
    assert "engineer" in system
    assert "[pr-7]" in material
    # The model is not handed the break rows: its prose cannot restate or deny them,
    # and the section written from them is in the prose all the same.
    assert "public declaration" not in material
    assert (
        "public declaration a in src/a.py changed incompatibly: added the required `y` [pr-7]"
        in got["prose"]
    )
    assert provider.operations == [br.OPERATION]
    again = await br.briefing(factory, repo_id, root, br.Request(depth="technical"), wait=0)
    assert again["prose"] == got["prose"] and len(provider.calls) == 1
    await br.briefing(factory, repo_id, root, br.Request(depth="plain"), wait=None)
    assert len(provider.calls) == 2
    # A reader's own marker: nothing merged since it is an empty window, and no call.
    later = br.Request(window=br.SINCE, since=newest + timedelta(hours=1))
    empty = await br.briefing(factory, repo_id, root, later, wait=None)
    assert empty["window"]["changes"] == 0 and empty["themes"] == []
    assert empty["prose_status"] == "none" and len(provider.calls) == 2


@pytest.mark.asyncio
async def test_no_changes_is_no_briefing_and_bad_input_is_refused(tmp_path):
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.database import get_session

    engine = create_engine(f"sqlite+aiosqlite:///{(tmp_path / 'wiki.db').as_posix()}")
    await init_db(engine)
    factory = create_session_factory(engine)
    try:
        async with get_session(factory) as session:
            repo_id = (await upsert_repository(session, name="r", local_path=str(tmp_path))).id
        assert await br.briefing(factory, repo_id, tmp_path, br.Request()) is None
        with pytest.raises(ValueError):
            br.Request(depth="deep")
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_prose_waits_for_structure_a_running_index_kept_from_being_kept(seeded, monkeypatch):
    factory, repo_id, root, _newest = seeded
    provider = _Provider("## What is different now\n- a b c\n\n## The short version\n- x [pr-7]")
    monkeypatch.setattr(br, "prose_wanted", lambda _root: True)
    monkeypatch.setattr(
        "repowise.core.changes.summary.build_provider",
        lambda _root, tracker: setattr(provider, "_cost_tracker", tracker) or provider,
    )
    monkeypatch.setattr("repowise.core.pipeline.commit_health_drain._run_active", lambda _p: True)
    busy = await br.briefing(factory, repo_id, root, br.Request(), wait=None)
    # Nothing kept beside the index, and no prose that would say nothing breaks.
    assert busy["coverage"]["structure_pending"] == 2  # the change, and the window's compare
    assert busy["prose"] is None and busy["prose_status"] == "writing"
    assert provider.calls == []


@pytest.mark.asyncio
async def test_a_failed_structure_read_is_kept_as_unknown_and_not_read_again(seeded, monkeypatch):
    factory, repo_id, root, _newest = seeded
    import repowise.core.changes.collect as collect

    calls = []

    async def broken(*a, **k):
        calls.append(1)
        raise OSError("git is gone")

    monkeypatch.setattr(collect, "change_structure", broken)
    monkeypatch.setattr(br, "prose_wanted", lambda _root: False)
    got = await br.briefing(factory, repo_id, root, br.Request(), wait=None)
    assert got["coverage"]["structure_failed"] == 1 and got["coverage"]["structure_read"] == 0
    assert got["coverage"]["structure_pending"] == 0
    assert got["shape"]["read"] == 0 and got["themes"][0]["signals"]["lines"] == 4
    # The interface is read apart, over the window's two ends.
    assert [r["symbol"] for r in got["might_break"]] == ["a"]
    await br.briefing(factory, repo_id, root, br.Request(), wait=None)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_a_deadline_returns_what_was_read_and_the_next_call_goes_on(seeded, monkeypatch):
    import asyncio
    import time

    import repowise.core.changes.collect as collect
    from repowise.core.changes import interface

    factory, repo_id, root, _newest = seeded
    monkeypatch.setattr(br, "prose_wanted", lambda _root: False)
    monkeypatch.setattr("repowise.core.changes.ranking.CONCURRENCY", 1)
    read, real, real_compare = [], collect.change_structure, interface.compare_window
    month = br.Request(window="30d")

    async def second_hangs(session, rid, where, row, **k):
        read.append(row.change_id)
        if len(read) > 1:
            await asyncio.sleep(60)
        return await real(session, rid, where, row, **k)

    async def slow_compare(*a, **k):
        await asyncio.sleep(60)

    # Past already: nothing is read, and the briefing still says so.
    none = await br.window_briefing(factory, repo_id, root, month, deadline=time.monotonic() - 1)
    assert none.briefing["coverage"]["structure_pending"] == 3  # two shapes and the compare
    assert none.briefing["coverage"]["api_pending"] > 0

    # Cut in the second change: the first is kept.
    monkeypatch.setattr(collect, "change_structure", second_hangs)
    began = time.monotonic()
    cut = await br.window_briefing(factory, repo_id, root, month, deadline=began + 3)
    assert time.monotonic() - began < 20
    assert len(read) == 2 and cut.briefing["coverage"]["structure_pending"] == 2
    assert cut.briefing["coverage"]["structure_read"] == 1
    assert await br.prose_from(_Provider("x"), cut) is None  # no prose from half a window

    # Cut in the interface compare: every shape is kept, the breaks are pending.
    monkeypatch.setattr(collect, "change_structure", real)
    monkeypatch.setattr(interface, "compare_window", slow_compare)
    late = await br.window_briefing(
        factory, repo_id, root, month, deadline=time.monotonic() + 5
    )
    assert late.briefing["coverage"]["structure_pending"] == 1
    assert late.briefing["coverage"]["api_pending"] > 0

    # Time enough: whole, and the same as one that never had a deadline.
    monkeypatch.setattr(interface, "compare_window", real_compare)
    whole = await br.window_briefing(
        factory, repo_id, root, month, deadline=time.monotonic() + 600
    )
    assert whole.briefing["coverage"]["complete"]
    assert whole == await br.window_briefing(factory, repo_id, root, month)


@pytest.mark.asyncio
async def test_a_store_that_cannot_be_written_is_tried_once(seeded, monkeypatch):
    from repowise.core.persistence import crud

    factory, repo_id, root, _newest = seeded
    tried = []

    async def locked(*a, **k):
        tried.append(1)
        raise OSError("database is locked")

    monkeypatch.setattr(crud, "keep_change_shapes", locked)
    got = await br.window_briefing(factory, repo_id, root, br.Request(window="30d"))
    # Once for the two shapes, once for the interface compare.
    assert len(tried) == 2 and got.briefing["coverage"]["structure_pending"] == 3


@pytest.mark.asyncio
async def test_coverage_refs_and_certainty_reach_the_briefing(seeded, monkeypatch):
    factory, repo_id, root, _newest = seeded
    monkeypatch.setattr(br, "prose_wanted", lambda _root: False)
    got = await br.briefing(factory, repo_id, root, br.Request(), wait=None)
    cov = got["coverage"]
    assert (cov["api_checked"], cov["api_eligible"], cov["complete"]) == (1, 1, True)
    assert got["themes"][0]["changes"][0]["ref"] == "#7"
    row = got["might_break"][0]
    assert row["ref"] == "#7" and row["qualified"] == "a" and row["certainty"] == MEASURED
    assert got["might_break_measured"] == 1 and got["refs"] == {"pr-7": "#7"}


@pytest.mark.asyncio
async def test_a_failed_or_rejected_reply_keeps_the_facts_and_stops_writing(seeded, monkeypatch):
    factory, repo_id, root, _newest = seeded
    br._RUNS.failures.clear()
    for provider in (
        _Provider(RuntimeError("model down")),
        _Provider("  \n "),
        _Provider(
            "## What is different now\n- a b c\n\n## The short version\n- cut off mid",
            stop_reason="max_tokens",
        ),
    ):
        _use(monkeypatch, provider)
        got = await br.briefing(factory, repo_id, root, br.Request(), wait=None)
        assert got["prose"] is None and got["prose_status"] == "failed"
        assert [r["symbol"] for r in got["might_break"]] == ["a"]  # the measured briefing stays
        # Polling the failed key starts no task, says "failed" and pays nothing.
        again = await br.briefing(factory, repo_id, root, br.Request(), wait=0)
        assert again["prose_status"] == "failed" and len(provider.calls) == 1
        br._RUNS.failures.clear()


@pytest.mark.asyncio
async def test_an_agent_view_never_calls_the_model(seeded, monkeypatch):
    factory, repo_id, root, _newest = seeded
    provider = _Provider("## What is different now\n- a b c\n\n## The short version\n- x [pr-7]")
    _use(monkeypatch, provider)
    got = await br.briefing(
        factory, repo_id, root, br.Request(depth="technical"), wait=None, prose=False
    )
    assert got["prose"] is None and provider.calls == []
    assert got["coverage"]["structure_pending"] == 0


@pytest.mark.asyncio
async def test_prose_waits_for_a_running_summary_run(seeded, monkeypatch):
    factory, repo_id, root, _newest = seeded
    provider = _Provider("## What is different now\n- a b c\n\n## The short version\n- x [pr-7]")
    _use(monkeypatch, provider)
    monkeypatch.setattr("repowise.core.update_lock.read_change_summary_lock", lambda _p: {"pid": 1})
    got = await br.briefing(factory, repo_id, root, br.Request(), wait=None)
    assert got["prose"] is None and got["prose_status"] == "writing" and provider.calls == []


@pytest.mark.asyncio
async def test_prose_under_an_older_prompt_is_dropped_when_a_new_one_is_kept(seeded, monkeypatch):
    from sqlalchemy import select

    from repowise.core.persistence.crud import keep_change_briefing
    from repowise.core.persistence.database import get_session
    from repowise.core.persistence.models import ChangeBriefing

    factory, repo_id, root, _newest = seeded
    async with get_session(factory) as session:
        await keep_change_briefing(
            session, repo_id, "old", "plain", br.PROMPT_VERSION - 1, "x", provider="", model=""
        )
    _use(
        monkeypatch,
        _Provider("## What is different now\n- a b c\n\n## The short version\n- x [pr-7]"),
    )
    got = await br.briefing(factory, repo_id, root, br.Request(), wait=None)
    assert got["prose_status"] == "ready"
    async with get_session(factory) as session:
        versions = (await session.scalars(select(ChangeBriefing.prompt_version))).all()
    assert versions == [br.PROMPT_VERSION]


def test_a_link_lands_in_its_importers_component_and_is_said_as_either_direction():
    from repowise.core.changes.ranking import ChangeFacts, Coverage, Shape, WindowFacts

    when = datetime(2026, 3, 10, tzinfo=UTC)
    links = [
        # An edited file of the CLI importing a file the change added to core.
        {
            "kind": "link",
            "from": "cli/cmd.py",
            "to": "core/new.py",
            "from_component": "cli",
            "to_component": "core",
        },
        # The added file importing another component; its importer left the catalog.
        {
            "kind": "link",
            "from": "core/new.py",
            "to": "web/api.py",
            "from_component": "core-old",
            "to_component": "web",
        },
    ]
    dep = {
        "kind": "dependency",
        "change": "added",
        "name": "app-grammars",
        "ecosystem": "pypi",
        "manifest": "pyproject.toml",
        "dev": False,
    }
    shape = Shape(
        files=[{"kind": "file", "status": "added", "path": "core/new.py"}],
        dependencies=[dep],
        links=links,
    )
    changes = [ChangeFacts("pr-1", "t", when, {"core": 40}, shape=shape)]
    component_of = {"cli/cmd.py": "cli", "web/api.py": "web"}
    facts = WindowFacts(
        [SimpleNamespace(change_id="pr-1")], changes, component_of, {}, {}, Coverage(1, 1, 0)
    )
    shaped = br._shape(facts)
    # Never "(outside components)" for a link whose ends are placed.
    assert [r["component"] for r in shaped["links"]] == ["cli", "core-old"]
    line = br.shape_line(shaped, 1)
    assert "2 current connections between components that involve the files added" in line
    assert "from the files added" not in line
    assert (
        "1 dependency added or removed (version changes and references to folders in this repository are not counted)"
        in line
    )
    assert "1 current connection between components that involves" in br.shape_line(
        {**shaped, "links_total": 1}, 1
    )


def test_the_material_gives_numbers_upgrade_notes_and_the_largest_others():
    from repowise.core.changes.interface import Interface
    from repowise.core.changes.ranking import ChangeFacts, Coverage, Shape, WindowFacts

    when = datetime(2026, 3, 10, tzinfo=UTC)
    rows = [
        SimpleNamespace(
            change_id="pr-1",
            category="fix",
            forge_ref="#1",
            files_json=json.dumps([{"path": "docs/UPGRADING.md"}]),
        ),
        SimpleNamespace(
            change_id="pr-2",
            category="feature",
            forge_ref="#2",
            files_json=json.dumps([{"path": "src/a.py"}]),
        ),
        SimpleNamespace(
            change_id="pr-3",
            category="fix",
            forge_ref="#3",
            files_json=json.dumps([{"path": "src/b.py"}]),
        ),
    ]
    changes = [
        ChangeFacts("pr-1", "notes", when, {}, shape=None),
        ChangeFacts("pr-2", "small", when, {"(outside components)": 3}, shape=Shape()),
        ChangeFacts("pr-3", "big", when, {"(outside components)": 900}, shape=None),
    ]
    facts = WindowFacts(rows, changes, {}, {}, {}, Coverage(3, 1, 0), interface=Interface([]))
    text = br.material(facts, [], "plain")
    assert "Numbers: 3 changes, 2 to production code" in text and "1 of the 2" in text
    assert "Summaries: 0 of 3 changes. A change without one" in text
    assert "Checked all 2 production changes" in text
    # The structural totals the model reads carry their scope.
    assert "totals: In the 1 of 3 changes read for structure:" in text
    assert "[pr-1] (fix) notes | edited docs/UPGRADING.md" in text
    others = text.split("### Other changes", 1)[1]
    assert others.index("[pr-3]") < others.index("[pr-2]")  # largest first, not newest


def test_what_might_break_is_counted_by_component_over_every_row():
    from repowise.core.changes.interface import Interface
    from repowise.core.changes.ranking import Coverage, WindowFacts

    when = datetime(2026, 3, 1, tzinfo=UTC)
    rows = [
        {
            "change_id": "pr-1",
            "symbol_id": f"{path}::f{i}",
            "symbol": f"f{i}",
            "path": path,
            "change": "removed",
            "certainty": "measured",
        }
        for path, n in (("web/a.ts", 1), ("ui/a.ts", 30), ("loose.ts", 2))
        for i in range(n)
    ]
    facts = WindowFacts(
        [SimpleNamespace(change_id="pr-1", forge_ref="#1", merged_at=when, files_json="[]")],
        [],
        {"web/a.ts": "web", "ui/a.ts": "ui"},
        {"ui": {"title": "UI kit", "root": "ui"}},
        {},
        Coverage(1, 0, 0),
        interface=Interface(rows),
    )
    built = br.build_briefing(br.Window("7d", when, anchor=when), facts, [], "plain")
    assert len(built["might_break"]) == br.FACT_ROWS and built["might_break_total"] == 33
    assert Counter(r["component"] for r in built["might_break"]) == {
        "ui": 17,
        "(outside components)": 2,
        "web": 1,
    }
    assert built["might_break_groups"] == [
        {"component": "ui", "title": "UI kit", "count": 30},
        {"component": "(outside components)", "title": None, "count": 2},
        {"component": "web", "title": None, "count": 1},
    ]


def _break(component: str, change_id: str, n: int, certainty: str = "measured") -> list[dict]:
    return [
        {
            "component": component,
            "change_id": change_id,
            "symbol": f"{change_id}-{i}",
            "certainty": certainty,
        }
        for i in range(n)
    ]


def test_one_large_removal_leaves_room_for_the_other_components_and_changes():
    rows = [
        *_break("api", "pr-1", 96),
        *_break("api", "pr-2", 3),
        *_break("web", "pr-3", 2),
        *_break("cli", "pr-4", 9, "uncertain"),
    ]
    listed = br.listed_breaks(rows, 20)
    # Every component has a row to open; then measured ones go before possible ones.
    assert Counter(r["change_id"] for r in listed) == {
        "pr-1": 14,
        "pr-2": 3,
        "pr-3": 2,
        "pr-4": 1,
    }
    assert listed == [r for r in rows if r in listed]  # the order given, measured first
    # A shorter list cut from that one still names every component.
    assert {r["component"] for r in br.listed_breaks(listed, 8)} == {"api", "web", "cli"}


def test_rows_that_all_fit_are_all_listed_in_their_order():
    rows = [*_break("api", "pr-1", 18), *_break("web", "pr-2", 2, "uncertain")]
    assert br.listed_breaks(rows, 20) == rows


def test_measured_rows_take_a_components_places_first():
    rows = [*_break("api", "pr-1", 3), *_break("api", "pr-2", 30, "uncertain")]
    assert br.listed_breaks(rows, 4) == rows[:4]


def test_the_briefing_carries_its_stories_with_every_change_counted():
    from repowise.core.changes.ranking import ChangeFacts, Coverage, WindowFacts

    when = datetime(2026, 3, 1, tzinfo=UTC)
    names = [f"Lang{chr(97 + i)}" for i in range(12)]
    rows = [
        SimpleNamespace(change_id=f"pr-{i}", forge_ref=f"#{i}", merged_at=when, files_json="[]")
        for i in range(12)
    ]
    changes = [
        ChangeFacts(
            f"pr-{i}", f"feat(parser): {n} streams tokens", when, {"core": 50 - i, "web": 1},
            category="feature", files={"core/tokens.py": 50 - i},
        )
        for i, n in enumerate(names)
    ]
    facts = WindowFacts(rows, changes, {}, {}, {}, Coverage(12, 0, 0))
    window = br.Window("7d", when, anchor=when)
    [story] = br.build_briefing(window, facts, [], "plain")["stories"]
    assert story["title"] == "Parser" and story["paths"] == []
    assert story["why"] == "12 of 12 changes (100%), 12 of them on “streams tokens”."
    assert story["change_count"] == 12 and len(story["changes"]) == br.STORY_CHANGES
    assert story["changes"][0] == {"id": "pr-0", "title": changes[0].title, "ref": "#0"}
    assert story["components"] == ["core", "web"]  # most lines first
    # The model reads the story first, and each of its changes once.
    from repowise.core.changes.ranking import RankedComponent

    ranked = [RankedComponent("core", 1.0, True, {"lines": 1, "changes": 1}, ["pr-0", "pr-11"])]
    text = br.material(facts, ranked, "plain")
    assert "12 changes merged from 2026-03-01 to 2026-03-01; 1 component changed." in text
    told = text.index("Parser: 12 of 12 changes")
    core = text.index("### core (rank 1: 1 production line, 1 change)")
    assert told < text.index("- [pr-0]") < core
    assert text.count("feat(parser): Langa streams tokens") == 1
    assert "[pr-11]" in text[core:] and "- also, listed above: [pr-0]" in text[core:]


def test_the_upgrade_notes_a_change_added_are_read_for_the_model(tmp_path):
    root = tmp_path / "r"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "commit.gpgsign", "false")
    (root / "UPGRADING.md").write_text("# Upgrading\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "seed")
    (root / "UPGRADING.md").write_text("# Upgrading\nRun `update` once.\n", encoding="utf-8")
    (root / "migrations").mkdir()
    (root / "migrations" / "0002.py").write_text("op.add_column()\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "docs: upgrade notes")
    head = _git(root, "rev-parse", "HEAD")
    text = br.notice_text(root, head, ["UPGRADING.md", "migrations/0002.py"])
    assert text == "Run `update` once."  # notes only, not migration code
    assert br.notice_text(root, "0" * 40, ["UPGRADING.md"]) == ""  # unreadable: nothing


def test_held_prose_closes_the_remaining_gaps():
    # No measured break: a claim without a citation is still replaced.
    reply = f"## What is different now\n- a b c\n\n## The short version\n- x\n\n{br.MIGHT_BREAK}\n\nSeveral public functions were removed."
    assert _section(br.hold_prose(reply, set()), br.MIGHT_BREAK).strip() == br.NOTHING_BREAKS
    # A second "Might break" the model wrote is dropped.
    twice = f"## What is different now\n- a b c\n\n## The short version\n- x\n\n{br.MIGHT_BREAK}\n\n{br.NOTHING_BREAKS}\n\n{br.MIGHT_BREAK}\n\n- `a` removed [pr-9]"
    assert br.hold_prose(twice, {"pr-9"}).count(br.MIGHT_BREAK) == 1
    # Technical: the shape is the measured line and the files added, whatever the model wrote.
    shape = {
        "files": {"added": 1, "removed": 2},
        "files_added": [{"path": "src/auth.py", "change_id": "pr-7"}],
        "dependencies": [],
        "links_total": 0,
    }
    tech = f"## What is different now\n- a b c\n\n## The short version\n- x\n\n{br.SHAPE}\n\nA new auth layer [pr-7]."
    held = br.hold_prose(tech, {"pr-7"}, shape=shape)
    assert "auth layer" not in held and "1 new production file, 2 removed" in held
    assert "Added: `src/auth.py` [pr-7]." in held


@pytest.mark.parametrize(
    ("path", "notice"),
    [
        ("docs/reference/UPGRADING.md", True),
        ("CHANGELOG.md", True),
        ("CHANGES.rst", True),
        ("NEWS", True),
        ("alembic/versions/0167_x.py", True),
        ("packages/server/routers/changes.py", False),
        ("src/cli/migrate.py", False),
        ("src/history.py", False),
    ],
)
def test_notes_are_told_from_code_by_name(path, notice):
    assert bool(br._NOTICE.search(path)) is notice


def test_a_citation_without_a_ref_keeps_its_id():
    assert show_refs("x [pr-7] y [pr-8]", {"pr-7": "#7"}) == "x (#7) y (pr-8)"


@pytest.mark.parametrize(
    "reply",
    [
        "## The short version\n\n## What is different now\n",
        '{"md": "## The short version\\n- a b c\\n## What is different now\\n- a b c"}',
        "## The short version\n- one two three\n",
    ],
)
def test_a_reply_without_filled_sections_is_rejected(reply):
    assert br.hold_prose(reply, {"pr-7"}) is None


@pytest.mark.asyncio
async def test_a_raising_provider_still_cools_down(seeded, monkeypatch):
    factory, repo_id, root, _newest = seeded
    br._RUNS.failures.clear()
    monkeypatch.setattr(br, "prose_wanted", lambda _root: True)
    calls = []

    def broken(_root, _tracker):
        calls.append(1)
        raise RuntimeError("bad config")

    monkeypatch.setattr("repowise.core.changes.summary.build_provider", broken)
    got = await br.briefing(factory, repo_id, root, br.Request(), wait=None)
    assert got["prose_status"] == "failed"
    again = await br.briefing(factory, repo_id, root, br.Request(), wait=0)
    assert again["prose_status"] == "failed" and len(calls) == 1
    br._RUNS.failures.clear()


def test_a_file_that_could_not_be_compared_leaves_coverage_incomplete():
    from repowise.core.changes.interface import Ends, Interface
    from repowise.core.changes.ranking import ChangeFacts, Coverage, WindowFacts

    when = datetime(2026, 3, 10, tzinfo=UTC)
    ends = Ends("a", "b")

    def facts(interface: Interface | None) -> WindowFacts:
        rows = [
            SimpleNamespace(
                change_id=cid, category="fix", forge_ref="#1", files_json=json.dumps([{"path": path}])
            )
            for cid, path in (("pr-1", "src/a.py"), ("pr-2", "src/b.py"))
        ]
        changes = [ChangeFacts(r.change_id, "t", when, {"core": 5}) for r in rows]
        return WindowFacts(
            rows, changes, {}, {}, {}, Coverage(2, 0, 0), ends=ends, interface=interface
        )

    def checked(cov: dict) -> tuple:
        return cov["api_checked"], cov["api_eligible"], cov["api_partial"], cov["complete"]

    partly, whole = facts(Interface([], unparsed=["src/a.py"])), facts(Interface([]))
    cov = br.coverage(partly)
    assert checked(cov) == (2, 2, 1, False)
    assert "some files could not be compared" in br.coverage_line(cov)
    assert checked(br.coverage(whole)) == (2, 2, 0, True)
    # Kept prose is keyed by it: a window compared in full later is a new briefing.
    assert br.window_key(partly, "plain") != br.window_key(whole, "plain")

    # A compare that could not be made checked nothing; one still to make is pending.
    assert checked(br.coverage(facts(Interface(reason="too many files")))) == (0, 2, 0, False)
    waiting = br.coverage(facts(None))
    assert checked(waiting) == (0, 2, 0, False) and waiting["structure_pending"] == 1


def test_a_summary_run_just_spawned_counts_as_running(tmp_path, monkeypatch):
    from repowise.core.changes import summary_job

    monkeypatch.setattr(summary_job, "background_enabled", lambda: True)
    monkeypatch.setattr("repowise.core.spawn.spawn_detached", lambda *a, **k: None)
    assert not summary_job.just_started(tmp_path)
    assert summary_job.start(tmp_path, "r")
    assert summary_job.just_started(tmp_path) and br.prose_held(tmp_path)


@pytest.mark.asyncio
async def test_an_agent_view_never_waits_on_a_readers_model_call(seeded, monkeypatch):
    import asyncio

    factory, repo_id, root, _newest = seeded
    monkeypatch.setattr(br, "prose_wanted", lambda _root: False)
    await br.briefing(factory, repo_id, root, br.Request(), wait=None)  # structure kept
    never = asyncio.get_running_loop().create_future()
    task = asyncio.ensure_future(never)
    br._RUNS.tasks[br._key(repo_id, br.Request(depth="technical"))] = task
    try:
        got = await br.briefing(
            factory, repo_id, root, br.Request(depth="technical"), wait=5, prose=False
        )
        assert got["coverage"]["structure_pending"] == 0  # answered, not stuck on the prose task
    finally:
        never.cancel()
        br._RUNS.tasks.clear()


@pytest.mark.asyncio
async def test_a_window_briefing_is_what_a_request_serves_and_its_prose_is_the_one_path(
    seeded, monkeypatch
):
    factory, repo_id, root, _newest = seeded
    monkeypatch.setattr(br, "prose_wanted", lambda _root: False)
    built = await br.window_briefing(factory, repo_id, root, br.Request(depth="technical"))
    assert built.briefing["coverage"]["structure_pending"] == 0  # structure read and kept
    served = await br.briefing(
        factory, repo_id, root, br.Request(depth="technical"), wait=None, prose=False
    )
    assert {**served, "prose_status": "none"} == built.briefing
    assert built.ids == {"pr-7", "pr-6"} and [r["change_id"] for r in built.breaks] == ["pr-7"]

    provider = _Provider("## What is different now\n- a b c\n\n## The short version\n- web [pr-7]")
    provider._cost_tracker = SimpleNamespace(
        _operation=None,
        record_as=br.contextlib.contextmanager(
            lambda op: (yield setattr(provider._cost_tracker, "_operation", op))
        ),
    )
    text = await br.prose_from(provider, built)
    assert "[pr-7]" in text and br.MIGHT_BREAK in text
    assert provider.operations == [br.OPERATION]
    cut = _Provider(
        "## What is different now\n- a b c\n\n## The short version\n- x", stop_reason="max_tokens"
    )
    assert await br.prose_from(cut, built) is None and len(cut.calls) == 1  # called, then refused
    # Stored as JSON and read back elsewhere, it writes the same prose.
    import json as _json

    again = br.WindowBriefing.from_dict(_json.loads(_json.dumps(built.to_dict())))
    assert again == built and again.refs == {"pr-7": "#7", "pr-6": "#6"}
    assert await br.prose_from(_Provider(provider.reply), again) == text
    # Pending structure or another prompt version: no call at all.
    pending = br.WindowBriefing.from_dict(
        {
            **built.to_dict(),
            "briefing": {
                **built.briefing,
                "coverage": {**built.briefing["coverage"], "structure_pending": 1},
            },
        }
    )
    stale = br.WindowBriefing.from_dict(
        {**built.to_dict(), "prompt_version": br.PROMPT_VERSION - 1}
    )
    idle = _Provider(provider.reply)
    assert await br.prose_from(idle, pending) is None and await br.prose_from(idle, stale) is None
    assert idle.calls == []
    # No changes in the window: nothing to build.
    later = br.Request(window=br.SINCE, since=_newest + timedelta(hours=1))
    assert await br.window_briefing(factory, repo_id, root, later) is None
