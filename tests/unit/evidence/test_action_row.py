"""``evidence.action_row``: one measured function as one row, with one verify command."""

from __future__ import annotations

import json
from types import SimpleNamespace as NS  # noqa: N814

from repowise.core.evidence.action_row import (
    action_row,
    row_check,
    row_compact,
    row_slower,
    row_step,
    row_text,
    row_verify,
    row_why_drivers,
    run_verify,
)
from repowise.core.evidence.compare import Cause, ChangedCommit, Comparison, Slower
from repowise.core.evidence.function_tests import RowTests
from repowise.core.ingestion.resolution_basis import GUESS_PHRASE

FN = "packages/cli/status_cmd.py::_index_storage_bytes"
DRIVER = "packages/cli/status_cmd.py::_workspace_rows"
BENCH = "pytest benches/test_status.py::test_storage --benchmark-only"
#: A run's ``inside`` for ``FN``: stat calls per entry of a directory walk.
INSIDE = [
    {
        "name": "is_file",
        "kind": "library",
        "share": 0.569,
        "leaf": {"name": "stat", "kind": "native", "share": 0.569},
    },
    {"name": "select_recursive", "kind": "library", "share": 0.249},
    {"name": "stat", "kind": "library", "share": 0.146},
]
DRIVERS = [{"name": "_workspace_rows", "share": 1.0, "symbol": DRIVER}]


def _measured(**over) -> NS:
    fields = {
        "symbol_id": FN,
        "run_id": "r1",
        "rank": 1,
        "self_share": 0.09,
        "share_low": 0.07,
        "share_high": 0.11,
        "total_share": 0.12,
        "samples": 63,
        "freshness": "current",
    }
    return NS(**{**fields, **over})


def _row(**over):
    kw = {
        "lines": (54, 63),
        "workload_name": "repowise status",
        "workload_class": "entry_point",
        "next_step": row_step(FN, INSIDE, DRIVERS, "repowise status", "entry_point"),
        "callers": ["packages/cli/status_cmd.py::status_command", DRIVER],
        "callers_total": 2,
        "drivers_json": json.dumps(DRIVERS),
        "tests": RowTests(["tests/unit/cli/test_status_storage.py::test_sums"], "per_test_map"),
        "history": {
            "owner": {"name": "Ada", "line_pct": 0.8},
            "last_change": {"sha": "abcdef1234", "date": "2026-10-03", "subject": "x", "pr": 42},
        },
    }
    return action_row(_measured(), **{**kw, **over})


def test_a_measured_share_under_one_percent_reads_as_less_than_one_percent() -> None:
    statement = row_text(
        {"share": 0.0006, "statements": {"calls": 1200, "mean_ms": 0.42, "statements": 1}}
    )
    assert statement[-1].startswith("<1% of the window's statement time")
    route = row_text(
        {
            "share": 0.004,
            "routes": {"routes": ["GET /users/{id}"], "requests": 90, "mean_ms": 3.1},
        }
    )
    assert "<1% of the window's request time" in route[-1]
    zero = row_text(
        {"share": 0.0, "statements": {"calls": 1200, "mean_ms": 0.42, "statements": 1}}
    )
    assert zero[-1].startswith("0% of the window's statement time")


def test_a_benchmark_measuring_the_function_beats_the_workload_rerun() -> None:
    assert row_verify(BENCH, "repowise status", "entry_point") == (BENCH, "benchmark")
    command, basis = row_verify(None, "repowise status", "entry_point")
    assert basis == "workload"
    assert command.startswith("repowise perf measure --save before -- repowise status")
    assert row_verify(None, "api", "load_test")[1] == "workload"
    # A unit-test run has no rerun that times one function: no command.
    assert row_verify(None, "pytest", "unit_test") == (None, None)
    assert run_verify({"workload_name": "pytest", "workload_class": "unit_test"}) is None


def test_a_unit_test_run_a_question_names_reruns_its_tests_under_perf_measure() -> None:
    run = {"workload_name": "pytest tests/test_x.py", "workload_class": "unit_test"}
    assert run_verify(run) is None
    assert run_verify(run, tests_lead=True) == (
        "repowise perf measure --save before -- pytest tests/test_x.py\n"
        "repowise perf measure --against before -- pytest tests/test_x.py"
    )
    # The stored command is what reran; a name that is no command gets none.
    stored = {**run, "workload_name": "unit tests", "workload_command": "python -m pytest -q"}
    assert run_verify(stored, tests_lead=True) == (
        "repowise perf measure --save before -- python -m pytest -q\n"
        "repowise perf measure --against before -- python -m pytest -q"
    )
    assert run_verify({**run, "workload_name": "unit tests"}, tests_lead=True) is None
    # Every other class reads as it did.
    entry = {"workload_name": "repowise status", "workload_class": "entry_point"}
    assert run_verify(entry, tests_lead=True) == run_verify(entry)


def test_the_json_form_holds_every_field_with_its_source() -> None:
    row = _row(benchmark=BENCH).as_dict()

    assert row["share"] == 0.09 and row["inclusive"] == 0.12 and row["lines"] == [54, 63]
    # The run measured the driver: it leads, with the share it drove.
    assert row["callers"] == [DRIVER, "packages/cli/status_cmd.py::status_command"]
    assert row["caller_shares"] == {DRIVER: 1.0}
    assert row["next_step"]["rule"] == "filesystem" and "os.scandir" in row["next_step"]["next"]
    # One verify command on the row; the step carries none of its own.
    assert "verify" not in row["next_step"]
    assert (row["verify"], row["verify_basis"]) == (BENCH, "benchmark")
    assert row["sources"] == {
        "share": "workload_hotness",
        "lines": "symbols",
        "callers": "call_graph",
        "caller_shares": "run_drivers",
        "owner": "function_blame",
        "last_change": "function_blame",
        "tests": "per_test_map",
        "next_step": "run_inside",
        "verify": "benchmark",
    }
    assert "slower" not in row and "on_static_findings" not in row


def test_wait_owner_reports_its_share_of_the_run_without_self_interval_or_samples() -> None:
    for share, percent, samples in [(0.6534, 65, 0), (0.656, 66, 1)]:
        measured = _measured(wait_share=share, self_share=0, total_share=0.66, samples=samples)
        row = action_row(measured, workload_name="w", workload_class="entry_point").as_dict()
        assert (row["wait_share"], row["share"], row["samples"]) == (share, 0, samples)
        assert row["sources"]["wait_share"] == "workload_hotness"
        assert f"waits {percent}% of the run · with callees 66% · tests not mapped" in row_text(row)


def test_missing_or_null_wait_share_keeps_the_self_measurement() -> None:
    for measured in (
        _measured(),
        _measured(wait_share=None),
        _measured(repo_self_share=0.2, wait_share=0.7),  # SymbolHotness: run split
    ):
        row = action_row(measured, workload_name="w", workload_class="entry_point").as_dict()
        assert "wait_share" not in row and "wait_share" not in row["sources"]
        assert (
            "self with libraries 9% of the run (7% to 11%) · with callees 12% · 63 samples · tests not mapped"
            in row_text(row)
        )


def test_silence_without_a_source() -> None:
    row = action_row(_measured(), workload_name="pytest", workload_class="unit_test").as_dict()

    # No blame row: no owner, no last change, never a file's; no step, no verify.
    assert (row["owner"], row["last_change"], row["next_step"]) == (None, None, None)
    assert (row["tests"], row["tests_basis"], row["verify"], row["verify_basis"]) == (
        None,
        None,
        None,
        None,
    )
    assert row["callers_total"] is None and row["callers"] == []
    assert row["sources"] == {"share": "workload_hotness"}


def _comparison(verdict: str = "slower", **over) -> Comparison:
    fields = {
        "kind": "profile",
        "workload": "repowise status",
        "environment": "local",
        "verdict": verdict,
        "band_runs": 4,
        "head_run_id": "r9",
        "current_runs": 1,
        "base_commit": "a" * 40,
        "head_commit": "b" * 40,
    }
    return Comparison(**{**fields, **over})


def test_a_slower_comparison_names_the_function_and_the_commit_that_changed_it() -> None:
    cause = Cause("a" * 40, "b" * 40, 3, (ChangedCommit("c" * 40, "speed", 12, (FN,)),))
    own = Slower("self_seconds", FN, 0.2, 0.28, 1.4, "s", symbol_id=FN)
    found = _comparison(slower=(own,), cause=cause)

    assert row_slower(FN, [_comparison("within_noise"), found]) == {
        "workload": "repowise status",
        "base_commit": "a" * 40,
        "metric": "self_seconds",
        "before": 0.2,
        "after": 0.28,
        "ratio": 1.4,
        "unit": "s",
        "changed_in": [{"sha": "c" * 40, "pr": 12}],
    }
    # Only a commit in the range changed it: named, with no ratio of its own.
    only_commit = row_slower(FN, [_comparison(slower=(), cause=cause)])
    assert only_commit["changed_in"] == [{"sha": "c" * 40, "pr": 12}] and "ratio" not in only_commit
    # A comparison that names other functions says nothing about this one.
    assert (
        row_slower(FN, [_comparison(slower=(Slower("self_seconds", "x.py::y", 1, 2, 2),))]) is None
    )

    # Another workload's comparison never marks this row's run slower.
    assert row_slower(FN, [found], workload="api replay") is None
    assert "slower" not in _row(compare=[found], workload_name="api replay").as_dict()

    row = _row(compare=[found]).as_dict()
    assert row["sources"]["slower"] == "compare"
    assert (
        'slower: 1.40x self_seconds in "repowise status" (0.2 to 0.28 s); changed in ccccccc (#12)'
        in (row_text(row))
    )


def test_the_text_form_leads_with_the_step_and_ends_with_verify() -> None:
    lines = row_text(_row().as_dict())

    assert lines[0].startswith("next: walk with os.scandir")
    assert lines[1].startswith("why: ") and "directory walk" in lines[1]
    assert lines[2] == "driven by: status_cmd.py::_workspace_rows 100%"
    assert lines[3] == (
        "self with libraries 9% of the run (7% to 11%) · with callees 12% · 63 samples · 2 callers · "
        "owner Ada · last changed 2026-10-03 (abcdef1, #42) · "
        "test that ran it tests/unit/cli/test_status_storage.py::test_sums"
    )
    assert lines[4] == (
        "verify: repowise perf measure --save before "
        '--check "pytest tests/unit/cli/test_status_storage.py::test_sums" -- repowise status'
    )
    assert lines[5] == "        repowise perf measure --against before -- repowise status"
    assert len(lines) == 6


def test_the_mcp_form_is_the_action_with_no_bookkeeping() -> None:
    row = _row().as_dict()
    compact = row_compact(row)

    assert set(compact) == {"symbol_id", "run_id", "share", "next"}
    assert compact["next"] == row["next_step"]["next"]
    # A benchmark's command is the row's own; a workload rerun sits on the run.
    assert row_compact(_row(benchmark=BENCH).as_dict())["verify"] == BENCH
    silent = row_compact(action_row(_measured(), static_causes={"perf3_b", "perf3_a"}).as_dict())
    assert silent == {
        "symbol_id": FN,
        "run_id": "r1",
        "share": 0.09,
        "on_static_findings": ["perf3_a", "perf3_b"],
    }


def test_a_verdict_that_does_not_act_says_why_in_text_and_mcp_forms() -> None:
    from repowise.core.evidence.verdict import Verdict

    acts = _row(verdict=Verdict("act")).as_dict()
    waits = action_row(
        _measured(),
        verdict=Verdict("waits", "80% of its time is in flush: it writes the response", DRIVER),
    ).as_dict()

    # A row that acts: its step says so; the text and MCP forms are as before.
    assert acts["verdict"] == {"kind": "act"}
    assert row_text(acts) == row_text(_row().as_dict())
    assert row_compact(acts) == row_compact(_row().as_dict())
    assert waits["verdict"]["symbol"] == DRIVER and waits["sources"]["verdict"] == "run_inside"
    assert row_text(waits)[0] == "waits: 80% of its time is in flush: it writes the response"
    assert row_compact(waits)["verdict"] == row_text(waits)[0]
    assert row_compact(waits)["via"] == DRIVER


def test_why_and_drivers_for_get_context_name_full_ids_and_only_what_is_held() -> None:
    parts = row_why_drivers(_row().as_dict())
    assert parts[0].startswith("why: ") and "directory walk" in parts[0]
    # A full symbol id, so the caller opens as a get_context target.
    assert parts[1] == f"driven by: {DRIVER} 100%"
    # No step and no measured caller: nothing at all, never a placeholder.
    assert row_why_drivers(_row(next_step=None, drivers_json=None).as_dict()) == []
    assert row_why_drivers(_row(next_step=None).as_dict()) == [f"driven by: {DRIVER} 100%"]
    # The CLI text keeps its short names.
    assert "driven by: status_cmd.py::_workspace_rows 100%" in row_text(_row().as_dict())


def test_a_workload_rerun_runs_the_rows_tests_as_its_behaviour_check() -> None:
    tests = ["tests/unit/test_status.py::test_sums", "tests/unit/test_status.py::test_empty"]
    command, basis = row_verify(None, "repowise status", "entry_point", tests)
    assert basis == "workload"
    assert command == (
        "repowise perf measure --save before --check "
        '"pytest tests/unit/test_status.py::test_empty tests/unit/test_status.py::test_sums" '
        "-- repowise status\n"
        "repowise perf measure --against before -- repowise status"
    )
    # No tests, or tests no single command runs: the text is as it always was.
    plain = row_verify(None, "repowise status", "entry_point")
    assert row_verify(None, "repowise status", "entry_point", []) == plain
    assert (
        row_verify(None, "repowise status", "entry_point", ["pkg/serve_test.go::TestServe"])
        == plain
    )
    # A benchmark and a load test never take a check.
    assert row_verify(BENCH, "repowise status", "entry_point", tests) == (BENCH, "benchmark")
    assert "--check" not in row_verify(None, "api", "load_test", tests)[0]


def test_a_check_a_shell_would_change_or_cut_short_is_left_out() -> None:
    assert row_check(["tests/test_a.py::test_x"]) == "pytest tests/test_a.py::test_x"
    for odd in (
        'tests/a "b".py::test_x',
        "tests/test_a.py::test_$x",
        "tests/a&b.py::t",
        "tests/t.py::t%P%",
    ):
        assert row_check([odd]) is None
    # A space inside one test id would split it in two once the shell runs it.
    assert row_check(["tests/test_fmt.py::test_fmt[hello world]"]) is None
    # A Go test the pytest command would leave out: no check at all.
    assert row_check(["tests/test_a.py::test_x", "pkg/serve_test.go::TestServe"]) is None


def test_a_caller_on_one_path_names_the_callers_driving_it() -> None:
    top = "packages/cli/status_cmd.py::status_command"
    main = "packages/cli/main.py::run"
    through = {
        DRIVER: {"drivers": {top: 0.8, main: 0.2}, "via": {top: ["packages/cli/status_cmd.py::rows"]}},
        "other.py::f": {"drivers": {"a.py::g": 1.0}},
    }
    row = _row(driven_through=through).as_dict()
    # Only a listed caller's are kept.
    assert row["driven_through"] == {DRIVER: through[DRIVER]}
    assert row["sources"]["driven_through"] == "run_drivers"
    assert row_why_drivers(row)[1] == (
        f"driven by: {DRIVER} 100% (in turn driven by {top} 80% through "
        f"packages/cli/status_cmd.py::rows, {main} 20%)"
    )
    assert (
        "driven by: status_cmd.py::_workspace_rows 100% (in turn driven by "
        "status_cmd.py::status_command 80% through status_cmd.py::rows, main.py::run 20%)"
    ) in row_text(row)
    # No such caller: the row and its JSON are as before.
    plain = _row(driven_through={}).as_dict()
    assert "driven_through" not in plain and "driven_through" not in plain["sources"]
    assert plain == _row().as_dict()


def test_a_caller_constructing_the_class_is_labelled_on_its_constructor() -> None:
    init = "awscli/formatter.py::OutputStreamFactory::__init__"
    maker = "awscli/clidriver.py::CLIOperationCaller::__init__"
    drivers = [{"name": "__init__", "share": 0.98, "symbol": maker}]
    row = action_row(
        _measured(symbol_id=init),
        callers=[maker],
        callers_total=1,
        drivers_json=json.dumps(drivers),
        constructors={maker},
    ).as_dict()
    assert row["constructed_by"] == [maker]
    assert row["sources"]["constructed_by"] == "call_graph"
    assert row_why_drivers(row) == [f"driven by: {maker} 98% (constructs OutputStreamFactory)"]
    # No constructing caller: the row and its JSON are as before.
    plain = _row(constructors=()).as_dict()
    assert "constructed_by" not in plain and plain == _row().as_dict()


def _closure_inside(*shares: float) -> str:
    closures = [{"line": 66, "name": "setState", "share": s} for s in shares]
    return json.dumps(
        [{"name": f"c{i}", "kind": "library", "share": 0.3, "closure": c} for i, c in enumerate(closures)]
    )


def test_a_row_whose_time_ran_in_its_closure_is_named_as_that_closure() -> None:
    row = _row(inside_json=_closure_inside(0.3, 0.25)).as_dict()

    assert row["closure"] == {"share": 0.55, "line": 66, "name": "setState"}
    assert row["label"] == "setState, a closure defined in _index_storage_bytes (line 66)"
    assert row["sources"]["closure"] == "run_inside"
    text = row_text(row)
    assert text[2].startswith("closure: 55% of its time runs in the closure while the function")
    assert row_compact(row)["label"] == row["label"]
    assert any(p.startswith("closure: 55%") and p.endswith(f" - {row['label']}") for p in row_why_drivers(row))


def test_a_row_mostly_its_own_function_keeps_its_name() -> None:
    row = _row(inside_json=_closure_inside(0.3, 0.1)).as_dict()

    assert "closure" not in row
    assert "label" not in row
    assert not any(line.startswith("closure:") for line in row_text(row))


def test_a_closure_with_no_line_or_name_is_named_by_its_method() -> None:
    inside = json.dumps([{"name": "a", "kind": "own", "share": 0.9, "closure": {"share": 0.7}},
                         {"name": "b", "kind": "own", "share": 0.4, "closure": {"share": 0.4}}])
    row = action_row(
        _measured(symbol_id="src/jobs.py::Runner::deco"), inside_json=inside
    ).as_dict()

    assert row["closure"] == {"share": 1.0}
    assert row["label"] == "a closure defined in Runner.deco"


def test_several_closures_are_never_named_as_one() -> None:
    inside = json.dumps([
        {"name": "a", "kind": "own", "share": 0.3, "closure": {"share": 0.26, "line": 3, "name": "a"}},
        {"name": "b", "kind": "own", "share": 0.3, "closure": {"share": 0.25, "line": 9, "name": "b"}},
    ])
    row = _row(inside_json=inside).as_dict()

    assert row["closure"] == {"share": 0.51, "several": True}
    assert row["label"] == "closures defined in _index_storage_bytes"
    assert row_text(row)[2].startswith("closure: 51% of its time runs in closures while")


def test_exactly_half_in_closures_is_not_most() -> None:
    assert "closure" not in _row(inside_json=_closure_inside(0.3, 0.2)).as_dict()


def test_a_profile_rows_database_time_reads_as_its_own_line_and_never_in_mcp() -> None:
    """A profile row's ``database`` is one text line beside its self share; the
    MCP form leaves it out (the statement group lists the same function)."""
    measured = NS(
        symbol_id=FN, run_id="r1", rank=3, self_share=0.05, share_low=0.05, share_high=0.05,
        total_share=0.05, samples=756, freshness="current",
    )
    database = {
        "run_id": "s1", "workload_name": "db", "share": 0.87, "calls": 1,
        "total_ms": 41.8, "mean_ms": None, "statements": 1,
    }
    row = action_row(measured, database=database).as_dict()
    assert row["database"] == database and row["sources"]["database"] == "statement_stats"
    assert row_text(row)[0] == (
        "database: its statements took 87% of the \"db\" window's statement time "
        "(1 statement, 1 call)"
    )
    assert "database" not in row_compact(row)
    plain = action_row(measured).as_dict()
    assert "database" not in plain and not any(t.startswith("database") for t in row_text(plain))


def test_a_measured_items_why_puts_its_database_time_before_the_missing_rule() -> None:
    from repowise.core.analysis.health.fix_first.perf_units import _row_fields

    row = {"share": 0.05, "database": {"workload_name": "db", "share": 0.004}}
    out = _row_fields(row, "api")
    assert out["why"] == (
        '5% of the "api" run is self time here, with the libraries it calls; its statements took under 1% of the "db" '
        "window's statement time; no rule names what it repeats."
    )
    # A window that stored no statement time says nothing.
    none = _row_fields({"share": 0.05, "database": {"workload_name": "db", "share": None}}, "api")
    assert none["why"] == (
        '5% of the "api" run is self time here, with the libraries it calls; '
        "no rule names what it repeats."
    )
    assert [f.label for f in none["facts"]] == ["self time with libraries"]


def test_callers_only_a_guess_joins_are_counted_apart_in_the_row_and_its_text() -> None:
    known = "packages/cli/status_cmd.py::status_command"
    plain = _row().as_dict()
    row = _row(guessed={known}).as_dict()
    assert row["guessed_callers"] == 1
    assert f"(1 {GUESS_PHRASE})" in " ".join(row_text(row))
    # Nothing else moves, and a caller the run measured is no guess.
    assert {k: v for k, v in row.items() if k != "guessed_callers"} == plain
    assert _row(guessed={DRIVER}).as_dict() == plain
