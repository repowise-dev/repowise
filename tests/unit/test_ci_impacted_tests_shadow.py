"""The CI script that compares a recorded test selection with the full run."""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
_path = ROOT / "scripts" / "impacted_tests_shadow.py"
_spec = importlib.util.spec_from_file_location("impacted_tests_shadow", _path)
shadow = importlib.util.module_from_spec(_spec)
sys.modules["impacted_tests_shadow"] = shadow
_spec.loader.exec_module(shadow)

JUNIT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest">
  <testcase classname="tests.unit.test_a" name="test_ok" file="tests/unit/test_a.py" line="3" time="1.5"/>
  <testcase classname="tests.unit.test_b.TestB" name="test_bad" file="tests/unit/test_b.py" time="2">
    <failure message="boom">trace</failure>
  </testcase>
  <testcase classname="tests.unit.sub.test_c.TestC" name="test_err" time="6.5"><error message="x"/></testcase>
  <testcase classname="" name="tests.unit.test_d"><error message="collection"/></testcase>
  <testcase classname="tests.unit.test_e" name="test_skip" file="tests/unit/test_e.py">
    <skipped message="no"/>
  </testcase>
</testsuite></testsuites>
"""

SELECTION = {
    "run_all": False,
    "reasons": [],
    "indexed_commit": "abc",
    "selected": {
        # The files behind ``tests``: test_b is picked by one node id only.
        "test_files": ["tests/unit/test_a.py", "tests/unit/test_b.py"],
        "tests": ["tests/unit/test_b.py::TestB::test_bad"],
        "always_run": ["tests/unit/test_e.py"],
    },
    "args": [
        "tests/unit/test_b.py::TestB::test_bad",
        "tests/unit/test_a.py",
        "tests/unit/test_e.py",
        "tests/unit/test_b.py::TestB::test_other",
        "tests/unit/sub/test_c.py",
        "tests/unit/test_d.py",
    ],
}


def test_split_classname_drops_class_parts() -> None:
    assert shadow.split_classname("tests.unit.sub.test_c.TestC") == (
        "tests/unit/sub/test_c.py",
        ["TestC"],
    )
    assert shadow.split_classname("tests.unit.test_d") == ("tests/unit/test_d.py", [])


def test_read_junit_maps_cases_to_files() -> None:
    ran, failing = shadow.read_junit(JUNIT)
    # Seconds per file; a case with no time attribute counts zero.
    assert ran == {
        "tests/unit/test_a.py": 1.5,
        "tests/unit/test_b.py": 2.0,
        "tests/unit/sub/test_c.py": 6.5,
        "tests/unit/test_d.py": 0.0,
        "tests/unit/test_e.py": 0.0,
    }
    # A skipped case is not a failure; a collection error is, for the whole file.
    assert failing == {
        "tests/unit/test_b.py::TestB::test_bad",
        "tests/unit/sub/test_c.py::TestC::test_err",
        "tests/unit/test_d.py",
    }


def test_run_order_and_first_rank() -> None:
    order = shadow.run_order(SELECTION["args"])
    assert order == [
        "tests/unit/test_b.py",
        "tests/unit/test_a.py",
        "tests/unit/test_e.py",
        "tests/unit/sub/test_c.py",
        "tests/unit/test_d.py",
    ]
    assert shadow.first_rank(order, {"tests/unit/test_d.py", "tests/unit/sub/test_c.py"}) == 4
    assert shadow.first_rank(order, {"tests/unit/other.py"}) is None


def test_record_lists_failures_outside_the_selection() -> None:
    meta = {"base": "b0", "selector_exit": 0, "selector_seconds": 12.5, "index_cache": "full"}
    rec = shadow.build_record(SELECTION, meta, shadow.read_junit(JUNIT), {"pr": 7})
    assert rec["missed"] == ["tests/unit/sub/test_c.py", "tests/unit/test_d.py"]
    assert rec["selected_ran_files"] == 3
    assert rec["ran_files"] == 5
    # test_a, test_b and test_e ran 3.5 of 10 s; test_c's 6.5 s is the saving.
    assert (rec["total_seconds"], rec["selected_seconds"]) == (10.0, 3.5)
    assert rec["estimated_seconds_saved"] == 6.5
    assert rec["first_failing_rank"] == 1
    assert rec["order_length"] == 5
    assert rec["pr"] == 7 and rec["base"] == "b0" and rec["index_cache"] == "full"
    # One JSON line per run, for aggregation.
    assert "\n" not in json.dumps(rec)
    text = shadow.render_summary(rec)
    assert "`tests/unit/test_d.py`" in text
    assert "recorded, not judged" in text
    assert "Estimated test time saved: 6 of 10 s summed over tests (65%)" in text


def test_shard_reports_merge_into_one_run() -> None:
    one = """<testsuites><testsuite>
      <testcase classname="tests.unit.test_a" name="t1" time="1"/>
      <testcase classname="tests.unit.test_b" name="t2" time="2"><failure/></testcase>
    </testsuite></testsuites>"""
    two = """<testsuites><testsuite>
      <testcase classname="tests.unit.test_c" name="t3" time="4"/>
    </testsuite></testsuites>"""
    ran, failing = shadow.merge_junit([shadow.read_junit(one), shadow.read_junit(two)])
    assert ran == {
        "tests/unit/test_a.py": 1.0,
        "tests/unit/test_b.py": 2.0,
        "tests/unit/test_c.py": 4.0,
    }
    assert failing == {"tests/unit/test_b.py::t2"}
    assert shadow.merge_junit([]) is None


def test_run_all_misses_nothing() -> None:
    selection = {**SELECTION, "run_all": True, "reasons": ["A CI file changed."]}
    rec = shadow.build_record(selection, {}, shadow.read_junit(JUNIT), {})
    assert rec["missed"] == [] and rec["selected_ran_files"] == 5
    assert rec["estimated_seconds_saved"] == 0.0
    assert "run everything (1 reason)" in shadow.render_summary(rec)


def test_missing_inputs_still_make_a_record() -> None:
    rec = shadow.build_record(None, {"selector_exit": 2}, None, {})
    assert rec["has_selection"] is False and rec["has_junit"] is False
    text = shadow.render_summary(rec)
    assert "No selection was recorded (selector exit 2)" in text
    assert "No test report was found" in text


def test_main_never_fails(tmp_path, monkeypatch) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    bad = tmp_path / "selection.json"
    bad.write_text('{"selected": ["not", "a", "mapping"]}', encoding="utf-8")
    out = tmp_path / "r.json"
    assert shadow.main(["--selection", str(bad), "--out", str(out)]) == 0
    assert "could not run" in summary.read_text(encoding="utf-8")
    assert "error" in json.loads(out.read_text(encoding="utf-8"))


def test_main_writes_record(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    sel = tmp_path / "selection.json"
    sel.write_text(json.dumps(SELECTION), encoding="utf-8")
    junit = tmp_path / "junit.xml"
    junit.write_text(JUNIT, encoding="utf-8")
    out = tmp_path / "impacted-shadow.json"
    meta = tmp_path / "selector.json"
    meta.write_text(json.dumps(OLDER_MAP), encoding="utf-8")
    from_map = tmp_path / "selection-from-map.json"
    from_map.write_text(json.dumps(FROM_MAP), encoding="utf-8")
    args = ["--selection", str(sel), "--junit", str(junit), "--expect-junit", "1"]
    args += ["--meta", str(meta), "--selection-from-map", str(from_map)]
    assert shadow.main([*args, "--out", str(out)]) == 0
    rec = json.loads(out.read_text(encoding="utf-8"))
    assert rec["from_map"]["selected_ran_files"] == 2
    assert rec["missed"] == ["tests/unit/sub/test_c.py", "tests/unit/test_d.py"]
    assert rec["ran_files"] == 5
    assert rec["complete"] is True and rec["junit_lost"] == []


def test_a_lost_shard_marks_the_comparison_incomplete(tmp_path, monkeypatch) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    sel = tmp_path / "selection.json"
    sel.write_text(json.dumps(SELECTION), encoding="utf-8")
    passing = tmp_path / "shard-1.xml"
    passing.write_text(
        '<testsuites><testsuite><testcase classname="tests.unit.test_a" name="t"/>'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    broken = tmp_path / "shard-2.xml"
    broken.write_text("<not xml", encoding="utf-8")
    out = tmp_path / "impacted-shadow.json"
    # Three shards expected: one read, one unreadable, one never uploaded.
    args = ["--selection", str(sel), "--junit", str(passing), "--junit", str(broken)]
    assert shadow.main([*args, "--expect-junit", "3", "--out", str(out)]) == 0
    rec = json.loads(out.read_text(encoding="utf-8"))
    assert rec["complete"] is False
    assert (rec["junit_expected"], rec["junit_read"]) == (3, 1)
    assert rec["junit_lost"] == [str(broken), "(not uploaded)"]
    text = summary.read_text(encoding="utf-8")
    assert "**Incomplete:** read 1 of 3 shard reports" in text
    # Never a bare "none" on partial data.
    assert "Failing outside the selection in the reports read: none." in text
    assert "Failing outside the selection: none" not in text


def test_every_shard_lost_is_never_complete() -> None:
    rec = shadow.build_record(SELECTION, {}, None, {}, junit_expected=2, junit_lost=["a", "b"])
    assert rec["complete"] is False and rec["junit_read"] == 0
    assert "No test report was found" in shadow.render_summary(rec)


def test_a_node_pick_misses_the_other_failing_nodes_of_its_file() -> None:
    junit = """<testsuites><testsuite>
      <testcase classname="tests.unit.test_b.TestB" name="test_bad"><failure/></testcase>
      <testcase classname="tests.unit.test_b.TestB" name="test_other[1]"><failure/></testcase>
      <testcase classname="tests.unit.test_a" name="test_x[2]"><failure/></testcase>
    </testsuite></testsuites>"""
    rec = shadow.build_record(SELECTION, {}, shadow.read_junit(junit), {})
    # test_a is picked whole; test_b only through test_bad.
    assert rec["missed_tests"] == ["tests/unit/test_b.py::TestB::test_other[1]"]
    assert rec["missed"] == ["tests/unit/test_b.py"]


def test_selected_by_matches_parameters_and_classes() -> None:
    nodes = {"t.py::TestK", "u.py::test_p"}
    assert shadow.selected_by("t.py::TestK::test_any", set(), nodes)
    assert shadow.selected_by("u.py::test_p[3]", set(), nodes)
    assert shadow.selected_by("u.py", set(), nodes)  # a collection error in a picked file
    assert not shadow.selected_by("u.py::test_q", set(), nodes)
    assert shadow.selected_by("w.py::test_q", {"w.py"}, nodes)


def test_bad_selection_output_keeps_the_selector_facts(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    sel = tmp_path / "selection.json"
    sel.write_text("Traceback (most recent call last):", encoding="utf-8")
    meta = tmp_path / "selector.json"
    meta.write_text('{"base": "b0", "selector_exit": 1, "selector_seconds": 3}', encoding="utf-8")
    junit = tmp_path / "junit.xml"
    junit.write_text("<not xml", encoding="utf-8")
    out = tmp_path / "record.json"
    args = ["--selection", str(sel), "--meta", str(meta), "--junit", str(junit), "--out", str(out)]
    assert shadow.main(args) == 0
    rec = json.loads(out.read_text(encoding="utf-8"))
    assert rec["has_selection"] is False and rec["has_junit"] is False
    assert (rec["base"], rec["selector_exit"], rec["selector_seconds"]) == ("b0", 1, 3)


def test_an_older_index_is_noted() -> None:
    rec = shadow.build_record(SELECTION, {"index_cache": "older"}, None, {})
    assert "index predates the base" in shadow.render_summary(rec)
    rec = shadow.build_record(SELECTION, {"index_cache": "full"}, None, {})
    assert "predates" not in shadow.render_summary(rec)
    assert "per-test map" not in shadow.render_summary(rec)


def test_an_early_index_is_noted() -> None:
    rec = shadow.build_record(SELECTION, {"index_cache": "early"}, None, {})
    summary = shadow.render_summary(rec)
    assert "saved before its per-test map" in summary and "predates" not in summary


def test_context_reads_the_change_number_from_the_ci() -> None:
    env = {"GITHUB_ACTIONS": "true", "GITHUB_REF": "refs/pull/42/merge", "HEAD_SHA": "abc"}
    assert shadow._context(env)["pr"] == 42
    assert shadow._context(env)["sha"] == "abc"
    assert shadow._context({})["pr"] is None


def test_the_record_says_whether_the_map_was_measured_at_the_base() -> None:
    fresh = shadow.build_record(SELECTION, {"base": "b0", "map_commit": "b0"}, None, {})
    assert (fresh["map_commit"], fresh["map_at_base"]) == ("b0", True)
    assert "measured at the base" in shadow.render_summary(fresh)
    stale = shadow.build_record(SELECTION, {"base": "b0", "map_commit": "a9"}, None, {})
    assert stale["map_at_base"] is False
    assert "not the base `b0`" in shadow.render_summary(stale)
    # An index without a map is stale too; without a base nothing is known.
    none = shadow.build_record(SELECTION, {"base": "b0", "map_commit": ""}, None, {})
    assert (none["map_commit"], none["map_at_base"]) == (None, False)
    assert shadow.build_record(SELECTION, {}, None, {})["map_at_base"] is None


def test_an_ancestor_index_is_noted() -> None:
    rec = shadow.build_record(SELECTION, {"index_cache": "ancestor"}, None, {})
    assert "nearest earlier commit" in shadow.render_summary(rec)


def test_map_commit_reads_the_newest_map_in_the_index(tmp_path, capsys) -> None:
    import sqlite3

    db = tmp_path / "wiki.db"
    assert shadow.map_commit(str(db)) is None  # no index
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE test_coverage_sources (ingested_at TEXT, ingested_commit_sha TEXT)")
    con.commit()
    assert shadow.map_commit(str(db)) is None  # no map
    con.executemany(
        "INSERT INTO test_coverage_sources VALUES (?, ?)",
        [("2026-11-25T10:00:00", "old"), ("2026-11-26T10:00:00", "new")],
    )
    con.commit()
    con.close()
    assert shadow.map_commit(str(db)) == "new"
    assert shadow.main(["--map-commit", str(db)]) == 0
    assert capsys.readouterr().out.strip() == "new"


FROM_MAP = {
    "run_all": False,
    "map_current": True,
    "reasons": ["why"],
    "selected": {"tests": ["tests/unit/test_a.py", "tests/unit/test_b.py"]},
}
OLDER_MAP = {"base": "b0", "map_commit": "a9", "map_in_history": True, "map_distance": 3}


def test_the_record_keeps_the_answer_from_the_maps_commit_beside_the_bases() -> None:
    junit = shadow.read_junit(JUNIT)
    rec = shadow.build_record(SELECTION, OLDER_MAP, junit, {}, from_map=FROM_MAP)
    # The answer for the change alone is what it is without the second one.
    alone = shadow.build_record(SELECTION, OLDER_MAP, junit, {})
    assert {**rec, "from_map": None} == {**alone, "from_map": None}
    assert rec["map_distance"] == 3
    assert rec["from_map"] == {
        "run_all": False,
        "reasons": ["why"],
        "selected_ran_files": 2,
        "selected_seconds": 3.5,
        "estimated_seconds_saved": 6.5,
        "missed": ["tests/unit/sub/test_c.py", "tests/unit/test_d.py"],
        "missed_tests": ["tests/unit/sub/test_c.py::TestC::test_err", "tests/unit/test_d.py"],
    }
    text = shadow.render_summary(rec)
    assert "since the map's commit: 2 of 5 test files, saving 65% of test time" in text
    assert "Selection reasons, from the map's commit" in text


def test_a_map_at_the_base_answers_both_ranges_once() -> None:
    meta = {"base": "b0", "map_commit": "b0", "map_in_history": True}
    rec = shadow.build_record(SELECTION, meta, shadow.read_junit(JUNIT), {})
    assert rec["from_map"] == {k: rec[k] for k in rec["from_map"]}
    assert "since the map's commit" not in shadow.render_summary(rec)


def test_an_answer_from_the_maps_commit_that_cannot_be_trusted_is_a_full_run() -> None:
    def reason(meta, from_map=FROM_MAP) -> str:
        rec = shadow.build_record(SELECTION, meta, shadow.read_junit(JUNIT), {}, from_map=from_map)
        found = rec["from_map"]
        assert (found["run_all"], found["missed"], found["estimated_seconds_saved"]) == (
            True,
            [],
            0,
        )
        assert found["selected_ran_files"] == rec["ran_files"]
        return found["reasons"][0]

    assert "no per-test map" in reason({**OLDER_MAP, "map_commit": ""})
    # Rewritten history, another branch's map, or a clone without that commit.
    assert "not an ancestor" in reason({**OLDER_MAP, "map_in_history": False})
    assert "gave no answer" in reason(OLDER_MAP, None)
    assert "did not match the map" in reason(OLDER_MAP, {**FROM_MAP, "map_current": False})
    assert (
        reason(OLDER_MAP, {"run_all": True, "reasons": ["The map was cut."]}) == "The map was cut."
    )


def test_the_selectors_error_document_is_no_selection(tmp_path, monkeypatch) -> None:
    # Read as a selection it would pick no test and save the whole run.
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    error = tmp_path / "selection.json"
    error.write_text('{"error": "bad_range", "message": "unknown revision"}', encoding="utf-8")
    meta = tmp_path / "selector.json"
    meta.write_text(json.dumps(OLDER_MAP), encoding="utf-8")
    out = tmp_path / "record.json"
    args = ["--selection", str(error), "--selection-from-map", str(error), "--meta", str(meta)]
    assert shadow.main([*args, "--out", str(out)]) == 0
    rec = json.loads(out.read_text(encoding="utf-8"))
    assert rec["has_selection"] is False
    assert rec["from_map"]["run_all"] is True
    assert "gave no answer" in rec["from_map"]["reasons"][0]
