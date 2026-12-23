"""The component ranking over a window of changes: relative, production-only, bounded."""

from __future__ import annotations

import json
from types import SimpleNamespace

from repowise.core.changes import ranking as rk


def _change(cid: str, lines: dict[str, int], **kw) -> rk.ChangeFacts:
    return rk.ChangeFacts(change_id=cid, title=cid, merged_at=None, lines=lines, **kw)


def test_production_lines_count_production_files_only():
    files = [
        {"path": "src/a.py", "added": 10, "deleted": 2},
        {"path": "tests/test_a.py", "added": 50, "deleted": 0},
        {"path": "docs/a.md", "added": 9, "deleted": 9},
        {"path": "src/b.py", "added": 1, "deleted": 0},
    ]
    origins = {"src/a.py": "production", "src/b.py": "production", "tests/test_a.py": "test", "docs/a.md": "docs_example"}
    owner = {"src/a.py": "core", "src/b.py": "api", "tests/test_a.py": "core", "docs/a.md": "core"}
    assert rk.production_lines(files, origins, owner) == {"core": 12, "api": 1}


def test_the_largest_production_change_ranks_first_and_a_test_only_change_never_counts():
    ranked = rk.rank_components(
        [
            _change("pr-1", {"core": 400}),
            _change("pr-2", {"api": 40}),
            _change("pr-3", {}),  # tests and docs only
        ],
        {},
    )
    assert [r.name for r in ranked] == ["core", "api"]
    assert ranked[0].changes == ["pr-1"]
    assert ranked[0].signals == {"lines": 400, "changes": 1, "visible": 0}


def test_a_breaking_or_structural_fact_lifts_a_small_component():
    owner = {"api/routes.py": "api", "api/new.py": "api"}
    plain = [_change("pr-1", {"core": 400}), _change("pr-2", {"api": 40}), _change("pr-3", {"ui": 60})]
    before = {r.name: r.score for r in rk.rank_components(plain, owner)}
    shape = rk.Shape(
        files=[{"kind": "file", "status": "added", "path": "api/new.py"}],
        api=[{"kind": "api", "change": "removed", "path": "api/routes.py", "symbol": "get"}],
    )
    lifted = [*plain[:1], _change("pr-2", {"api": 40}, shape=shape), plain[2]]
    after = rk.rank_components(lifted, owner)
    assert after[0].name == "api"
    assert after[0].score > before["api"]
    assert after[0].signals["breaking"] == 1 and after[0].signals["files_added"] == 1


def test_a_link_counts_for_both_ends_and_a_dependency_for_its_manifest():
    shape = rk.Shape(
        links=[{"kind": "link", "from_component": "web", "to_component": "core", "from": "w.py", "to": "c.py"}],
        dependencies=[{"kind": "dependency", "change": "added", "name": "httpx", "ecosystem": "pypi", "manifest": "web/pyproject.toml"}],
    )
    ranked = rk.rank_components([_change("pr-1", {}, shape=shape)], {"web/pyproject.toml": "web"})
    signals = {r.name: r.signals for r in ranked}
    assert signals == {"web": {"links": 1, "dependencies": 1}, "core": {"links": 1}}
    assert all(r.changes == ["pr-1"] for r in ranked)


def test_a_summary_a_user_would_notice_counts_and_a_quiet_one_does_not():
    assert rk.is_visible({"headline": "Downloads resume"}) is True
    assert rk.is_visible({"headline": "Docs: the guide covers ranges"}) is False
    assert rk.is_visible({"headline": "Internal: a helper moved"}) is False
    assert rk.is_visible(None) is None
    ranked = rk.rank_components(
        [_change("pr-1", {"a": 10}, visible=True), _change("pr-2", {"b": 10}, visible=False)], {}
    )
    assert ranked[0].name == "a" and ranked[0].signals["visible"] == 1


def test_a_busy_window_never_lights_everything_it_touched():
    assert rk.highlight_count(0) == 0
    assert rk.highlight_count(1) == 1
    assert rk.highlight_count(4) == 2
    assert rk.highlight_count(60) == rk.HIGHLIGHT_MAX
    changes = [_change(f"pr-{i}", {f"c{i}": i * 10}) for i in range(1, 21)]
    ranked = rk.rank_components(changes, {})
    assert sum(r.highlight for r in ranked) == rk.HIGHLIGHT_MAX
    assert [r.highlight for r in ranked] == sorted((r.highlight for r in ranked), reverse=True)


def test_the_rank_is_relative_so_one_huge_change_does_not_drown_the_rest():
    shares = rk._rank_share({"a": 100_000, "b": 20, "c": 10, "d": 0})
    assert shares["a"] == 1.0
    assert shares["b"] == 0.75 and shares["c"] == 0.5
    assert shares["d"] == 0.0


def test_only_production_files_a_change_added_are_new_parts():
    shape = rk.Shape(
        files=[
            {"kind": "file", "status": "added", "path": "src/new.py"},
            {"kind": "file", "status": "added", "path": "tests/test_new.py"},
        ]
    )
    got = rk.production_shape(shape, {"src/new.py": "production", "tests/test_new.py": "test"})
    assert [r["path"] for r in got.files] == ["src/new.py"]
    assert rk.production_shape(None, {}) is None


def test_a_link_lands_in_the_component_its_ends_belong_to_now():
    shape = rk.Shape(
        links=[{"kind": "link", "from_component": "old-web", "to_component": "core", "from": "w.py", "to": "c.py"}]
    )
    ranked = rk.rank_components([_change("pr-1", {}, shape=shape)], {"w.py": "web", "c.py": "core"})
    assert {r.name for r in ranked} == {"web", "core"}


def test_structure_is_read_for_the_largest_changes_and_every_manifest_edit(monkeypatch):
    monkeypatch.setattr(rk, "STRUCTURE_CHANGES", 2)

    def row(cid, path):
        return SimpleNamespace(change_id=cid, files_json=json.dumps([{"path": path}]))

    rows = [row("a", "x.py"), row("b", "y.py"), row("c", "z.py"), row("d", "pyproject.toml")]
    lines = {"a": 5, "b": 50, "c": 500, "d": 0}
    assert [r.change_id for r in rk.structure_targets(rows, lines, {})] == ["c", "b", "d"]
    # A read shape is never read again, and the target set does not slide down.
    known = {"c": rk.Shape(), "b": rk.Shape()}
    assert [r.change_id for r in rk.structure_targets(rows, lines, known)] == ["d"]


def test_one_added_file_does_not_outrank_the_work_users_will_notice():
    owner = {"it/new_test.py": "itests"}
    shape = rk.Shape(files=[{"kind": "file", "status": "added", "path": "it/new_test.py"}])
    changes = [
        _change("pr-1", {"itests": 21}, shape=shape, visible=True),
        *[_change(f"pr-c{i}", {"cli": 20}, visible=True) for i in range(4)],
        *[_change(f"pr-o{i}", {f"other{i}": 10 * (i + 1)}) for i in range(8)],
    ]
    ranked = rk.rank_components(changes, owner)
    assert ranked[0].name == "cli"


def test_production_code_no_component_covers_still_ranks():
    files = [{"path": "db.go", "added": 900, "deleted": 100}, {"path": "cmd/x/main.go", "added": 5}]
    origins = {"db.go": "production", "cmd/x/main.go": "production"}
    lines = rk.production_lines(files, origins, {"cmd/x/main.go": "x"})
    assert lines == {rk.OUTSIDE: 1000, "x": 5}
    ranked = rk.rank_components([_change("pr-1", lines)], {})
    assert ranked[0].name == rk.OUTSIDE


def test_only_a_measured_break_lifts_a_component():
    owner = {"api/routes.py": "api"}
    plain = [_change("pr-1", {"core": 400}), _change("pr-2", {"api": 40})]
    unsure = rk.Shape(
        api=[
            {"kind": "api", "change": "removed", "path": "api/routes.py", "certainty": "uncertain"},
            {"kind": "api", "change": "signature", "effect": "unknown", "path": "api/routes.py"},
        ]
    )
    ranked = {
        r.name: r
        for r in rk.rank_components([plain[0], _change("pr-2", {"api": 40}, shape=unsure)], owner)
    }
    assert "breaking" not in ranked["api"].signals
    sure = rk.Shape(
        api=[{"kind": "api", "change": "removed", "path": "api/routes.py", "certainty": "measured"}]
    )
    lifted = {
        r.name: r
        for r in rk.rank_components([plain[0], _change("pr-2", {"api": 40}, shape=sure)], owner)
    }
    assert lifted["api"].signals["breaking"] == 1 and lifted["api"].score > ranked["api"].score
    # A row kept before certainty was written derives it: a removal is measured.
    old = rk.Shape(api=[{"kind": "api", "change": "removed", "path": "api/routes.py"}])
    kept = {r.name: r for r in rk.rank_components([plain[0], _change("pr-2", {"api": 40}, shape=old)], owner)}
    assert kept["api"].signals["breaking"] == 1


def test_a_partly_compared_api_is_kept_as_partial():
    from repowise.core.changes.structure import StructureFacts

    partial = rk.shape_from_facts(StructureFacts(api=[], api_reason="1 production file(s) could not be parsed"))
    assert partial.api_partial and rk.shape_of(rk.shape_dict(partial)).api_partial
    assert not rk.shape_from_facts(StructureFacts(api=[])).api_partial
    # Not compared at all is unknown, not partial.
    assert not rk.shape_from_facts(StructureFacts(api=None, api_reason="no index")).api_partial
    assert rk.production_shape(partial, {}).api_partial


def _window_change(cid: str, day: int, files: tuple[str, ...] = (), changed: int | None = None):
    from datetime import datetime

    listed = json.dumps([{"path": p} for p in files])
    return SimpleNamespace(
        change_id=cid,
        merged_at=datetime(2026, 1, day),
        files_json=listed,
        files_changed=len(files) if changed is None else changed,
    )


def _api_row(sid: str, change: str = "removed") -> dict:
    return {"kind": "api", "change": change, "path": sid.split("::")[0], "symbol_id": sid}


def _sure(shapes: dict, rows: list) -> dict[str, list[tuple[str, str]]]:
    marked = rk.mark_born(shapes, rows)
    return {c: [(r["symbol_id"], rk.certainty_of(r)) for r in s.api] for c, s in marked.items()}


def test_a_symbol_born_inside_the_window_is_no_measured_break_for_its_reader():
    row = _api_row
    shapes = {
        "pr-1": rk.Shape(api=[row("a.py::old")], api_added=["a.py::fresh", "m2m.py::Capped"]),
        "pr-2": rk.Shape(api=[row("a.py::fresh"), row("m2m.py::Capped"), row("a.py::keep")]),
        "pr-5": rk.Shape(api=[], api_added=["b.py::later"]),
        "pr-6": rk.Shape(api=[{**row("b.py::later", "signature"), "effect": "breaking"}]),
        # Same second: no order between them, so pr-7's add proves nothing to pr-8.
        "pr-7": rk.Shape(api=[], api_added=["d.py::tie"]),
        "pr-8": rk.Shape(api=[row("d.py::tie")]),
    }
    rows = [
        _window_change("pr-8", 8),
        _window_change("pr-7", 8),
        _window_change("pr-6", 6),
        _window_change("pr-5", 5),
        _window_change("pr-4", 4, ("b.py",)),  # unread: it may have removed `later` first
        _window_change("pr-2", 2),
        _window_change("pr-1", 1),
    ]
    sure = _sure(shapes, rows)
    assert sure["pr-1"] == [("a.py::old", "measured")]  # there before the window
    assert sure["pr-2"] == [
        ("a.py::fresh", "uncertain"),  # born in pr-1: still shown, never counted
        ("m2m.py::Capped", "uncertain"),
        ("a.py::keep", "measured"),
    ]
    assert sure["pr-6"] == [("b.py::later", "measured")]
    assert sure["pr-8"] == [("d.py::tie", "measured")]
    marked = rk.mark_born(shapes, rows)["pr-2"].api[0]
    assert marked["reason"] == rk.BORN_REASON


def test_a_birth_needs_a_full_read_of_what_came_before():
    row = _api_row
    gone = row("a.py::f")
    shapes = {
        "pr-1": rk.Shape(api=[gone]),
        "pr-2": rk.Shape(api=[], api_added=["a.py::f"]),  # restored after pr-1 removed it
        "pr-3": rk.Shape(api=[{**gone, "change": "signature", "effect": "breaking"}]),
        "pr-4": rk.Shape(api=[], api_partial=True),  # partly compared: z.py unknown
        "pr-5": rk.Shape(api=[], api_added=["z.py::g"]),
        "pr-6": rk.Shape(api=[row("z.py::g")]),
    }
    rows = [
        _window_change("pr-6", 6),
        _window_change("pr-5", 5),
        _window_change("pr-4", 4, ("z.py",)),
        _window_change("pr-3", 3),
        _window_change("pr-2", 2),
        _window_change("pr-1", 1),
    ]
    sure = _sure(shapes, rows)
    assert sure["pr-3"] == [("a.py::f", "measured")]
    assert sure["pr-6"] == [("z.py::g", "measured")]
    # A change whose file list was cut short leaves no add trusted after it.
    shapes = {
        "pr-2": rk.Shape(api=[], api_added=["c.py::h"]),
        "pr-3": rk.Shape(api=[row("c.py::h")]),
    }
    rows = [_window_change("pr-3", 3), _window_change("pr-2", 2), _window_change("pr-1", 1, ("x.py",), 5000)]
    assert _sure(shapes, rows)["pr-3"] == [("c.py::h", "measured")]
    # A shape kept before `api_added` was recorded says nothing was born: the
    # later row stays measured until the shape is read again.
    old = rk.shape_of({"api": []})
    assert old.api_added is None
    shapes = {"pr-1": old, "pr-2": rk.Shape(api=[row("e.py::k")])}
    rows = [_window_change("pr-2", 2), _window_change("pr-1", 1)]
    assert _sure(shapes, rows)["pr-2"] == [("e.py::k", "measured")]


def test_a_member_of_a_class_removed_earlier_in_the_window_is_no_birth():
    # pr-1 removed the class (its members fold into that one row); pr-2 brings
    # it back; pr-3 breaks a member the window's starting reader already had.
    shapes = {
        "pr-1": rk.Shape(api=[_api_row("a.py::Foo")]),
        "pr-2": rk.Shape(api=[], api_added=["a.py::Foo", "a.py::Foo::bar"]),
        "pr-3": rk.Shape(api=[_api_row("a.py::Foo::bar")]),
    }
    rows = [_window_change("pr-3", 3), _window_change("pr-2", 2), _window_change("pr-1", 1)]
    assert _sure(shapes, rows)["pr-3"] == [("a.py::Foo::bar", "measured")]


def test_a_symbol_the_main_line_gained_inside_the_window_is_no_measured_break():
    # The shape of #7569 then #7607: a small change outside the read set adds
    # a function to a file other unread changes also touched, then a large
    # read change removes it. Only the row's own main-line history knows.
    from datetime import UTC, datetime

    def at(day: int) -> int:  # the window holds Jan 1 to Jan 3
        return int(datetime(2026, 1, 1, tzinfo=UTC).timestamp()) + (day - 1) * 86400

    def gain(commit: str, day: int, since: int) -> dict:
        return {"commit": commit, "gained": at(day), "since": since}

    history = {
        "t.py::fresh": gain("c2", 2, 0),  # gained by unread pr-2, never there before
        "t.py::old": gain("c0", -90, 0),  # gained long before the window
        "t.py::first": gain("c1", 1, at(-5)),  # gained by the oldest change
        "t.py::unsure": gain("c2", 2, at(2)),  # absence checked only since inside it
        "t.py::seen": gain("c9", 2, 0),  # a gain that is no change of this window
    }
    shapes = {
        "pr-3": rk.Shape(
            api=[_api_row(s) for s in [*history, "t.py::unknown"]],
            api_added=[],
            api_history=history,
        )
    }
    rows = [
        _window_change("pr-3", 3),
        _window_change("pr-2", 2, ("t.py",)),
        _window_change("pr-1", 1, ("t.py",)),
    ]
    for row, head in zip(rows, ("c3", "c2", "c1"), strict=True):
        row.head_sha = head
    assert _sure(shapes, rows)["pr-3"] == [
        ("t.py::fresh", "uncertain"),
        ("t.py::old", "measured"),
        ("t.py::first", "uncertain"),
        ("t.py::unsure", "measured"),  # not shown absent at the start
        ("t.py::seen", "measured"),  # the reader saw it land (a cursor window)
        ("t.py::unknown", "measured"),  # no history read: as before
    ]
    marked = rk.mark_born(shapes, rows)["pr-3"].api[0]
    assert marked["reason"] == rk.BORN_REASON
    # Kept and read back with the shape; a shape kept before it reads not known.
    assert rk.shape_of(rk.shape_dict(shapes["pr-3"])).api_history == history
    assert rk.shape_of({"api": []}).api_history is None


def test_a_history_the_reader_saw_overrules_a_birth_read_from_the_window():
    # pr-2 adds `f` by its own account, but the row's history says the gain
    # the main line knows came before the window: the reader had it.
    shapes = {
        "pr-2": rk.Shape(api=[], api_added=["a.py::f"]),
        "pr-3": rk.Shape(
            api=[_api_row("a.py::f")],
            api_history={"a.py::f": {"commit": "old", "gained": 0, "since": 0}},
        ),
    }
    rows = [_window_change("pr-3", 3), _window_change("pr-2", 2), _window_change("pr-1", 1)]
    assert _sure(shapes, rows)["pr-3"] == [("a.py::f", "measured")]
    # A gain inside the window that no change of it names (a commit inside a
    # merged branch) proves neither way: the window's own reading stands.
    later = rk.Shape(
        api=[_api_row("a.py::f")],
        api_history={"a.py::f": {"commit": "branch", "gained": 10**10, "since": 0}},
    )
    shapes["pr-3"] = later
    assert _sure(shapes, rows)["pr-3"] == [("a.py::f", "uncertain")]
    # A history that read the gain but found the symbol reachable just before
    # it (a wildcard import, a class that inherited) keeps the row measured,
    # whatever the window's own changes say they added.
    shapes["pr-3"] = rk.Shape(
        api=[_api_row("a.py::f")],
        api_history={"a.py::f": {"commit": "c2", "gained": 10**10, "since": 10**10}},
    )
    rows[1].head_sha = "c2"
    assert _sure(shapes, rows)["pr-3"] == [("a.py::f", "measured")]
    # A record kept in another shape (not a mapping) is ignored.
    shapes["pr-3"] = rk.Shape(api=[_api_row("a.py::f")], api_history={"a.py::f": [1]})
    assert _sure(shapes, rows)["pr-3"] == [("a.py::f", "uncertain")]
