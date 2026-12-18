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


def test_a_kept_checklist_supplies_the_shape():
    evidence = {
        "schema_version": 0,
        "change_id": "pr-1",
        "revspec": None,
        "generated_at": "2026-01-01T00:00:00+00:00",
        "items": [
            {
                "kind": "structure",
                "label": "Shape of the change",
                "status": "attention",
                "basis": "measured",
                "value": {"files": {"added": 1}, "dependencies": None, "links": 0, "api": 1},
                "details": [
                    {"kind": "file", "status": "added", "path": "a.py"},
                    {"kind": "api", "change": "removed", "path": "b.py", "symbol": "f"},
                    {"kind": "note", "fact": "dependencies", "reason": "could not be read"},
                ],
                "source": "git",
            }
        ],
    }
    from repowise.core.changes.evidence import EVIDENCE_SCHEMA_VERSION

    evidence["schema_version"] = EVIDENCE_SCHEMA_VERSION
    shape = rk.kept_shape(SimpleNamespace(evidence_json=json.dumps(evidence)))
    assert shape is not None
    assert shape.files == [{"kind": "file", "status": "added", "path": "a.py"}]
    assert shape.dependencies is None and shape.links == []
    assert shape.api == [{"kind": "api", "change": "removed", "path": "b.py", "symbol": "f"}]
    assert rk.kept_shape(SimpleNamespace(evidence_json=None)) is None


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
