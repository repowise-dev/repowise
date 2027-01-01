"""Fixture-driven tests for the seven output filters.

Every fixture under tests/fixtures/distill/ is real output captured from this
repository (git/pytest/npm/find/ls) or a hand-written but format-faithful
sample for toolchains not present here (go, cargo, jest, tsc).

Two invariants run across the board:
- **zero error-line loss** on test/build output: every raw line classified by
  ``is_error_line`` appears verbatim in the distilled rendering;
- **savings assertions** per fixture, plus a >=60% median over the
  test/build bench set.
"""

from __future__ import annotations

import re
import statistics

import pytest

from repowise.core.distill.budget import estimate_tokens, savings_pct
from repowise.core.distill.diagnostics import parse_diagnostics
from repowise.core.distill.filters.base import is_error_line
from repowise.core.distill.registry import filter_registry


def _distill(load_fixture, fixture: str, filter_name: str, command: str) -> tuple[str, str]:
    raw = load_fixture(fixture)
    f = filter_registry.get(filter_name)
    assert f is not None
    return raw, f.distill(raw, command=command)


def _pct(raw: str, distilled: str) -> float:
    return savings_pct(estimate_tokens(raw), estimate_tokens(distilled))


def _assert_no_error_line_lost(raw: str, distilled: str) -> None:
    for line in raw.splitlines():
        if is_error_line(line):
            assert line in distilled, f"error line dropped: {line!r}"


# -- test_output ---------------------------------------------------------------

#: (fixture, command) pairs for the test/build savings bench.
BENCH_CASES = [
    ("pytest_fail.txt", "test_output", "pytest"),
    ("pytest_pass_verbose.txt", "test_output", "pytest tests/unit"),
    ("go_test_fail.txt", "test_output", "go test ./..."),
    ("cargo_test_fail.txt", "test_output", "cargo test"),
    ("jest_fail.txt", "test_output", "npm test"),
    ("npm_build.txt", "build_output", "npm run build"),
]


@pytest.mark.parametrize(("fixture", "filter_name", "command"), BENCH_CASES)
def test_no_error_line_lost(load_fixture, fixture, filter_name, command) -> None:
    raw, distilled = _distill(load_fixture, fixture, filter_name, command)
    _assert_no_error_line_lost(raw, distilled)


@pytest.mark.parametrize(("fixture", "filter_name", "command"), BENCH_CASES)
def test_individual_savings_floor(load_fixture, fixture, filter_name, command) -> None:
    raw, distilled = _distill(load_fixture, fixture, filter_name, command)
    assert _pct(raw, distilled) >= 40.0, f"{fixture} saved less than 40%"


def test_bench_median_savings_at_least_60pct(load_fixture) -> None:
    """Plan exit criterion: >=60% median token reduction on test/build fixtures.

    tsc_errors.txt participates as 0%: it is all signal, the filter keeps
    everything, and the engine correctly passes it through — that behavior is
    asserted separately below.
    """
    pcts = []
    for fixture, filter_name, command in BENCH_CASES:
        raw, distilled = _distill(load_fixture, fixture, filter_name, command)
        pcts.append(_pct(raw, distilled))
    pcts.append(0.0)  # tsc_errors.txt: all-error output, no savings possible
    assert statistics.median(pcts) >= 60.0, f"median savings {pcts}"


def test_pytest_failures_and_summary_survive(load_fixture) -> None:
    raw, distilled = _distill(load_fixture, "pytest_fail.txt", "test_output", "pytest")
    assert "FAILURES" in distilled
    assert "short test summary info" in distilled
    assert "test_assertion_failure" in distilled
    # The final counts line is the single most useful line of a test run.
    assert "4 failed" in distilled
    # The pass parade is gone.
    assert "[ 55%]" not in distilled or distilled.count("%]") < raw.count("%]")


def test_pytest_pass_run_collapses_to_header_and_summary(load_fixture) -> None:
    _raw, distilled = _distill(
        load_fixture, "pytest_pass_verbose.txt", "test_output", "pytest tests/unit"
    )
    assert "test session starts" in distilled
    assert "passed" in distilled
    assert len(distilled.splitlines()) < 20


def test_go_panic_traceback_survives(load_fixture) -> None:
    _raw, distilled = _distill(load_fixture, "go_test_fail.txt", "test_output", "go test ./...")
    assert "--- FAIL: TestResolveImports" in distilled
    assert "panic: runtime error: index out of range" in distilled
    assert "blame_test.go:57" in distilled
    assert "exit status 2" in distilled
    # Passing subtests are summarized away.
    assert "TestParserPython3/basic" not in distilled


def test_go_build_errors_survive_beside_passing_packages() -> None:
    raw = "\n".join(
        [
            "# example.com/m/store [example.com/m/store.test]",
            "store/store.go:12:9: undefined: missing",
            "store/store.go:20:14: not enough arguments in call to open",
            "\thave (string)",
            "\twant (string, int)",
            "ok  \texample.com/m/api\t0.419s",
            "FAIL\texample.com/m/store [build failed]",
            "FAIL",
        ]
    )
    distilled = filter_registry.get("test_output").distill(raw, command="go test ./...")
    assert distilled == raw


def test_go_heading_printed_by_a_program_opens_no_failure_block() -> None:
    raw = "\n".join(["# Seeding the database", "row 1", "row 2", "PASS", "ok  \tex.com/a\t0.4s"])
    distilled = filter_registry.get("test_output").distill(raw, command="go test ./...")
    assert distilled == "PASS\nok  \tex.com/a\t0.4s"


def test_go_one_word_heading_keeps_a_bounded_block() -> None:
    rows = [f"row {i}" for i in range(60)]
    raw = "\n".join(["# Seeding", *rows, "ok  \tex.com/a\t0.4s", *rows, "ok  \tex.com/b\t0.4s"])
    distilled = filter_registry.get("test_output").distill(raw, command="go test ./...")
    assert distilled.count("row ") == 20


def test_go_verbose_failure_messages_survive(load_fixture) -> None:
    _raw, distilled = _distill(
        load_fixture, "go_test_verbose_fail.txt", "test_output", "go test -v ./..."
    )
    assert "(13 passing tests omitted)" in distilled
    assert "--- FAIL: TestPick" in distilled
    assert "pick_test.go:10: unexpected value" in distilled
    pick_fail_idx = distilled.index("--- FAIL: TestPick")
    pick_msg_idx = distilled.index("pick_test.go:10: unexpected value")
    assert pick_fail_idx < pick_msg_idx

    assert "--- FAIL: TestSub/upper" in distilled
    assert "pick_test.go:16: subtest broke: 3" in distilled
    sub_fail_idx = distilled.index("--- FAIL: TestSub/upper")
    sub_msg_idx = distilled.index("pick_test.go:16: subtest broke: 3")
    assert sub_fail_idx < sub_msg_idx

    assert "TestMany/case" not in distilled
    assert "FAIL" in distilled


def test_go_parallel_interleaved_distill() -> None:
    raw = "\n".join(
        [
            "=== RUN   TestA",
            "=== PAUSE TestA",
            "=== RUN   TestB",
            "=== PAUSE TestB",
            "=== CONT  TestA",
            "=== CONT  TestB",
            "    test_b.go:42: info message from passing TestB",
            "--- PASS: TestB (0.01s)",
            "    test_a.go:10: failure reason for TestA",
            "--- FAIL: TestA (0.02s)",
            "FAIL",
        ]
    )
    f = filter_registry.get("test_output")
    distilled = f.distill(raw, command="go test -v ./...")
    assert "--- FAIL: TestA (0.02s)" in distilled
    assert "test_a.go:10: failure reason for TestA" in distilled
    assert "test_b.go:42: info message from passing TestB" not in distilled
    assert "(1 passing tests omitted)" in distilled


def test_go_chatty_test_buffer_capped_to_20() -> None:
    lines = ["=== RUN   TestChattyFail"]
    for i in range(35):
        lines.append(f"    chatty_test.go:{i}: log output line {i}")
    lines.extend(
        [
            "--- FAIL: TestChattyFail (0.05s)",
            "FAIL",
        ]
    )
    raw = "\n".join(lines)
    f = filter_registry.get("test_output")
    distilled = f.distill(raw, command="go test -v ./...")
    assert "--- FAIL: TestChattyFail (0.05s)" in distilled
    assert "log output line 0" in distilled
    assert "log output line 9" in distilled
    assert "log output line 14" not in distilled
    assert "log output line 25" in distilled
    assert "log output line 34" in distilled


def test_go_passing_test_preserves_error_lines() -> None:
    raw = "\n".join(
        [
            "=== RUN   TestPassingWithError",
            "    pass_test.go:10: warning: failed connection attempt 1, retrying",
            "    pass_test.go:11: connection established successfully",
            "--- PASS: TestPassingWithError (0.01s)",
            "PASS",
        ]
    )
    f = filter_registry.get("test_output")
    distilled = f.distill(raw, command="go test -v ./...")
    assert "failed connection attempt 1" in distilled
    assert "connection established successfully" not in distilled
    assert "(1 passing tests omitted)" in distilled


def test_go_failed_test_is_not_counted_as_passing() -> None:
    raw = "\n".join(
        [
            "=== RUN   TestOnly",
            "    only_test.go:9: boom",
            "--- FAIL: TestOnly (0.00s)",
            "FAIL",
        ]
    )
    distilled = filter_registry.get("test_output").distill(raw, command="go test -v ./...")
    assert "--- FAIL: TestOnly" in distilled
    assert "passing" not in distilled


def test_go_run_without_results_is_left_raw() -> None:
    raw = "\n".join(["=== RUN   TestSlow", "    slow_test.go:5: waiting"])
    with pytest.raises(ValueError, match="not go test output"):
        filter_registry.get("test_output").distill(raw, command="go test -v ./...")


def test_go_crash_diagnostics_survive_exit_status() -> None:
    raw = "\n".join(
        [
            "=== RUN   TestCrash",
            "panic: runtime error: index out of range",
            "goroutine 1 [running]:",
            "repowise/internal/crash.TestCrash(0x0)",
            "exit status 2",
            "FAIL\texample.com/crash\t0.01s",
        ]
    )
    f = filter_registry.get("test_output")
    distilled = f.distill(raw, command="go test -v ./...")
    assert "panic: runtime error: index out of range" in distilled
    assert "goroutine 1 [running]:" in distilled
    assert "exit status 2" in distilled


def test_go_failure_message_not_evicted_by_many_logs() -> None:
    lines = [
        "=== RUN   TestEviction",
        "    fail_test.go:5: assertion error: expected 1 got 2",
    ]
    for i in range(30):
        lines.append(f"    fail_test.go:{10 + i}: debug message {i}")
    lines.extend(
        [
            "--- FAIL: TestEviction (0.05s)",
            "FAIL",
        ]
    )
    raw = "\n".join(lines)
    f = filter_registry.get("test_output")
    distilled = f.distill(raw, command="go test -v ./...")
    assert "assertion error: expected 1 got 2" in distilled
    assert "debug message 29" in distilled
    assert "debug message 15" not in distilled


def test_go_parent_diagnostics_survive_subtests() -> None:
    raw = "\n".join(
        [
            "=== RUN   TestParent",
            "=== RUN   TestParent/sub",
            "--- PASS: TestParent/sub (0.01s)",
            "    parent_test.go:25: got 1, want 2",
            "--- FAIL: TestParent (0.02s)",
            "FAIL",
        ]
    )
    f = filter_registry.get("test_output")
    distilled = f.distill(raw, command="go test -v ./...")
    assert "--- FAIL: TestParent (0.02s)" in distilled
    assert "parent_test.go:25: got 1, want 2" in distilled


def test_go_error_heavy_test_strictly_bounded_to_20() -> None:
    lines = ["=== RUN   TestManyErrors"]
    for i in range(35):
        lines.append(f"    fail_test.go:{i}: error message {i}")
    lines.extend(
        [
            "--- FAIL: TestManyErrors (0.05s)",
            "FAIL",
        ]
    )
    raw = "\n".join(lines)
    f = filter_registry.get("test_output")
    distilled = f.distill(raw, command="go test -v ./...")
    assert "--- FAIL: TestManyErrors (0.05s)" in distilled
    assert "error message 0" in distilled
    assert "error message 9" in distilled
    assert "error message 14" not in distilled
    assert "error message 15" in distilled
    assert "error message 34" in distilled


def test_go_failure_diagnostic_survives_many_subsequent_logs() -> None:
    lines = [
        "=== RUN   TestPick",
        "    pick_test.go:10: got \"alpha\" want \"beta\"",
    ]
    for i in range(30):
        lines.append(f"    pick_test.go:{20 + i}: debug output line {i}")
    lines.extend(
        [
            "--- FAIL: TestPick (0.05s)",
            "FAIL",
        ]
    )
    raw = "\n".join(lines)
    f = filter_registry.get("test_output")
    distilled = f.distill(raw, command="go test -v ./...")
    assert "--- FAIL: TestPick (0.05s)" in distilled
    assert "got \"alpha\" want \"beta\"" in distilled
    assert "debug output line 29" in distilled
    assert "debug output line 15" not in distilled


def test_cargo_counts_doctests_and_should_panic_tests() -> None:
    raw = "\n".join(
        [
            "running 3 tests",
            "test tests::adds ... ok",
            "test tests::overflows - should panic ... ok",
            "test src/lib.rs - add (line 3) ... ok",
            "",
            "test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out",
        ]
    )
    distilled = filter_registry.get("test_output").distill(raw, command="cargo test")
    assert distilled.splitlines()[0] == "(3 passing tests omitted)"
    assert "should panic" not in distilled


def test_cargo_output_of_a_failed_test_is_not_counted_as_passing() -> None:
    raw = "\n".join(
        [
            "running 2 tests",
            "test adds ... ok",
            "test probes ... FAILED",
            "",
            "failures:",
            "",
            "---- probes stdout ----",
            "test connection to db ... ok",
            "test result: FAILED. 1 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out",
        ]
    )
    distilled = filter_registry.get("test_output").distill(raw, command="cargo test")
    assert distilled.splitlines()[0] == "(1 passing tests omitted)"
    assert "test connection to db ... ok" in distilled


def test_cargo_counts_passes_after_a_printed_failures_line() -> None:
    raw = "\n".join(
        [
            "running 2 tests",
            "failures:",
            "test adds ... ok",
            "test subtracts ... ok",
            "test result: ok. 2 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out",
        ]
    )
    distilled = filter_registry.get("test_output").distill(raw, command="cargo test -- --nocapture")
    assert distilled.splitlines()[0] == "(2 passing tests omitted)"
    assert "adds" not in distilled


def test_cargo_failures_section_survives(load_fixture) -> None:
    _raw, distilled = _distill(load_fixture, "cargo_test_fail.txt", "test_output", "cargo test")
    assert "store::tests::test_ttl_prune" in distilled
    assert "test result: FAILED. 22 passed; 2 failed" in distilled
    assert "test graph::tests::test_pagerank_sums_to_one ... ok" not in distilled


def test_jest_failure_blocks_survive(load_fixture) -> None:
    _raw, distilled = _distill(load_fixture, "jest_fail.txt", "test_output", "npm test")
    assert "● ChatInterface › renders streaming tokens incrementally" in distilled
    assert "chat-interface.test.tsx:47:20" in distilled
    assert "Tests:       2 failed, 117 passed, 119 total" in distilled
    assert "✓ renders without crashing" not in distilled


# -- build_output ----------------------------------------------------------------


def test_build_errors_survive_and_spam_collapses(load_fixture) -> None:
    raw, distilled = _distill(load_fixture, "npm_build.txt", "build_output", "npm run build")
    _assert_no_error_line_lost(raw, distilled)
    assert len(distilled.splitlines()) < len(raw.splitlines())


def test_tsc_all_error_output_is_kept_whole(load_fixture) -> None:
    """All-signal build output: the filter must not beat the raw by dropping errors."""
    raw = load_fixture("tsc_errors.txt")
    f = filter_registry.get("build_output")
    distilled = f.distill(raw, command="npm run type-check")
    _assert_no_error_line_lost(raw, distilled)
    assert "Found 6 errors in 4 files." in distilled


# -- lint_output ---------------------------------------------------------------

#: (fixture, command) pairs for the lint savings bench. ruff fixtures are real
#: output from this repo (`--select ALL` over core/persistence); eslint is real
#: output from packages/web; clippy/golangci/mypy are format-faithful samples
#: for toolchains not installed here. eslint and mypy are error-heavy by
#: construction — they participate in the median as the all-signal end.
LINT_BENCH_CASES = [
    ("ruff_check_full.txt", "ruff check packages"),
    ("ruff_check_concise.txt", "ruff check --output-format=concise packages"),
    ("eslint_fail.txt", "npm run lint"),
    ("clippy_warnings.txt", "cargo clippy"),
    ("golangci_lint.txt", "golangci-lint run ./..."),
    ("mypy_errors.txt", "mypy packages"),
]


@pytest.mark.parametrize(("fixture", "command"), LINT_BENCH_CASES)
def test_lint_no_error_line_lost(load_fixture, fixture, command) -> None:
    raw, distilled = _distill(load_fixture, fixture, "lint_output", command)
    _assert_no_error_line_lost(raw, distilled)


def test_lint_bench_median_savings_at_least_60pct(load_fixture) -> None:
    """Exit criterion: >=60% median token reduction across the lint fixtures."""
    pcts = []
    for fixture, command in LINT_BENCH_CASES:
        raw, distilled = _distill(load_fixture, fixture, "lint_output", command)
        pcts.append(_pct(raw, distilled))
    assert statistics.median(pcts) >= 60.0, f"median savings {pcts}"


def test_ruff_full_groups_by_rule_and_keeps_summary(load_fixture) -> None:
    raw, distilled = _distill(load_fixture, "ruff_check_full.txt", "lint_output", "ruff check")
    # Rule groups carry counts and file:line anchors.
    assert re.search(r"D\d{3} ×\d+", distilled)
    assert re.search(r"coordinator\.py:\d+", distilled)
    # The tool's own totals and fixable summary survive verbatim.
    assert re.search(r"^Found \d+ errors\.$", distilled, re.MULTILINE)
    assert "fixable with the `--fix` option" in distilled
    assert _pct(raw, distilled) >= 75.0


def test_ruff_concise_groups_by_rule(load_fixture) -> None:
    raw, distilled = _distill(load_fixture, "ruff_check_concise.txt", "lint_output", "ruff check")
    assert re.search(r"[A-Z]+\d+ ×\d+, \d+ fixable", distilled)
    assert _pct(raw, distilled) >= 70.0


def test_eslint_errors_verbatim_warnings_grouped(load_fixture) -> None:
    raw, distilled = _distill(load_fixture, "eslint_fail.txt", "lint_output", "npm run lint")
    # Every error row survives verbatim (the hooks error among them).
    assert 'React Hook "useEffect" is called conditionally' in distilled
    # Identical repeated error rows collapse to one annotated copy.
    assert distilled.count("no-html-link-for-pages") < raw.count("no-html-link-for-pages")
    assert "(×5)" in distilled
    # Warnings are grouped by rule.
    assert re.search(r"@next/next/no-img-element ×\d+", distilled)
    # The problems summary survives.
    assert "✖ 19 problems (9 errors, 10 warnings)" in distilled


def test_clippy_error_block_survives_warnings_group(load_fixture) -> None:
    raw, distilled = _distill(load_fixture, "clippy_warnings.txt", "lint_output", "cargo clippy")
    # The compile error block is verbatim, frame included.
    assert "error[E0308]: mismatched types" in distilled
    assert "expected `usize`, found `Option<usize>`" in distilled
    # Warning blocks collapse into clippy rule groups.
    assert re.search(r"clippy::redundant_clone ×\d+", distilled)
    assert "error: could not compile `gitscan`" in distilled
    assert _pct(raw, distilled) >= 60.0


def test_golangci_errcheck_lines_survive(load_fixture) -> None:
    raw, distilled = _distill(load_fixture, "golangci_lint.txt", "lint_output", "golangci-lint run")
    # Error-classified messages survive verbatim, not as a lossy group.
    for line in raw.splitlines():
        if "Error return value" in line:
            assert line in distilled
    assert re.search(r"wsl ×8", distilled)


def test_mypy_all_signal_output_keeps_every_error(load_fixture) -> None:
    """mypy output is mostly errors — nothing to win, nothing to lose."""
    raw, distilled = _distill(load_fixture, "mypy_errors.txt", "lint_output", "mypy packages")
    _assert_no_error_line_lost(raw, distilled)
    assert "Found 7 errors in 3 files" in distilled


def test_lint_unrecognized_raises() -> None:
    f = filter_registry.get("lint_output")
    with pytest.raises(ValueError, match="lint"):
        f.distill("random text\n" * 50, command="npm run lint")


# -- distill --format json: structured diagnostics -------------------------------


@pytest.mark.parametrize(
    ("fixture", "count", "first", "source"),
    [
        ("tsc_errors.txt", 6, ("src/components/chat/chat-interface.tsx", 112, 18, "error", "TS2345"), "tsc"),
        ("mypy_errors.txt", 8, ("packages/core/src/repowise/core/distill/markers.py", 31, None, "error", "assignment"), "mypy"),
        ("eslint_fail.txt", 19, (None, 9, 5, "error", "react-hooks/rules-of-hooks"), "eslint"),
        ("ruff_check_concise.txt", 671, (None, 14, 22, "warning", "TC003"), "concise"),
        ("ruff_check_full.txt", 67, (None, 33, 1, "warning", "I001"), "ruff_full"),
        ("clippy_warnings.txt", 15, ("src/walker.rs", 42, 9, "warning", "unused_variables"), "clippy"),
        ("golangci_lint.txt", 24, ("internal/scan/walker.go", 42, 2, "warning", "ineffassign"), "golangci"),
    ],
)  # fmt: skip
def test_parse_diagnostics_fixtures(load_fixture, fixture, count, first, source) -> None:
    result = parse_diagnostics(load_fixture(fixture), 1)
    assert result["status"] == "errors"
    assert result["source"] == source
    assert len(result["diagnostics"]) == count
    d = result["diagnostics"][0]
    file, line, col, severity, code = first
    if file is not None:  # Windows-captured fixtures: only check the path is filled
        assert d["file"] == file
    assert d["file"]
    assert (d["line"], d["col"], d["severity"], d["code"]) == (line, col, severity, code)


@pytest.mark.parametrize(
    ("output", "record"),
    [
        (
            "Program.cs(10,5): error CS1002: ; expected [/src/app.csproj]",
            ("Program.cs", 10, 5, "error", "CS1002", "msbuild"),
        ),
        (
            "main.c:3:5: error: unknown type name 'foo' [-Wfoo]",
            ("main.c", 3, 5, "error", "-Wfoo", "gnu"),
        ),
        (
            "Main.java:7: error: ';' expected",
            ("Main.java", 7, None, "error", None, "gnu"),
        ),
        (
            "./main.go:12:2: undefined: x",
            ("./main.go", 12, 2, "error", None, "gnu"),
        ),
        (
            'app.py:4: error: Name "x" is not defined  [name-defined]',
            ("app.py", 4, None, "error", "name-defined", "mypy"),
        ),
        (
            "app/(auth)/page.tsx(3,7): error TS2322: Type 'string' is not assignable.",
            ("app/(auth)/page.tsx", 3, 7, "error", "TS2322", "tsc"),
        ),
    ],
)
def test_parse_diagnostics_single_lines(output, record) -> None:
    result = parse_diagnostics(output + "\n", 1)
    assert result["status"] == "errors"
    [d] = result["diagnostics"]
    assert (d["file"], d["line"], d["col"], d["severity"], d["code"], d["source"]) == record


def test_parse_diagnostics_windows_drive_path() -> None:
    [d] = parse_diagnostics("C:\\src\\main.c:3:5: error: bad\n", 1)["diagnostics"]
    assert (d["file"], d["line"], d["col"]) == ("C:\\src\\main.c", 3, 5)


def test_parse_diagnostics_gcc_fatal_error_not_lost_beside_errors() -> None:
    out = (
        "main.c:3:5: error: unknown type name 'foo'\n"
        "main.c:1:10: fatal error: missing.h: No such file or directory\n"
    )
    result = parse_diagnostics(out, 1)
    assert result["source"] == "gnu"
    assert [d["severity"] for d in result["diagnostics"]] == ["error", "error"]
    assert "missing.h" in result["diagnostics"][1]["message"]


def test_parse_diagnostics_dotnet_summary_duplicates_collapse() -> None:
    line = "Program.cs(10,5): error CS1002: ; expected [/src/app.csproj]\n"
    out = line + "\nBuild FAILED.\n\n" + line + "    0 Warning(s)\n    1 Error(s)\n"
    [d] = parse_diagnostics(out, 1)["diagnostics"]
    assert d["message"] == "; expected"


def test_parse_diagnostics_gnu_note_attaches_to_previous() -> None:
    out = "./a.go:1:1: undefined: x\n./a.go:1:1: note: declared here\n"
    [d] = parse_diagnostics(out, 1)["diagnostics"]
    assert "declared here" in d["message"]


@pytest.mark.parametrize(
    ("output", "exit_code", "status"),
    [
        ("", 0, "clean"),
        ("bash: tsc: command not found\n", 127, "unavailable"),
        ("bash: tsc: command not found\nhint: install typescript\n", 1, "unavailable"),
        ("sh: 1: tsc: not found\n", 1, "unavailable"),
        ("something went sideways\nno idea\n", 1, "unparsed"),
        ("E   AssertionError: 'command not found' not in output\n", 1, "unparsed"),
        # severity-less path:line lines that are not diagnostics
        ("x.py:12: DeprecationWarning: old\n12:30:45: starting\nserver.go:42: listening\n", 0, "clean"),
        ("x.py:3: note: Revealed type is 'int'\nSuccess: no issues found in 1 source file\n", 0, "clean"),
    ],
)  # fmt: skip
def test_parse_diagnostics_status(output, exit_code, status) -> None:
    result = parse_diagnostics(output, exit_code)
    assert result["status"] == status
    assert result["exit_code"] == exit_code
    assert result["diagnostics"] == []
    if status == "unavailable":
        assert result["reason"] in ("bash: tsc: command not found", "sh: 1: tsc: not found")


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        (  # npm run check: tsc then eslint
            "src/a.ts(3,7): error TS2322: Type 'string' is not assignable.\n"
            "/repo/src/b.ts\n  9:5  error  Bad hook  react-hooks/rules-of-hooks\n",
            [("/repo/src/b.ts", "eslint"), ("src/a.ts", "tsc")],
        ),
        (  # mypy then gcc, including a fatal error
            "app.py:4: error: Name \"x\" is not defined  [name-defined]\n"
            "main.c:3:5: error: unknown type name 'foo'\n"
            "main.c:1:10: fatal error: missing.h: No such file or directory\n",
            [("app.py", "mypy"), ("main.c", "gnu"), ("main.c", "gnu")],
        ),
        (  # ruff then mypy
            "app.py:1:8: F401 [*] `os` imported but unused\n"
            "app.py:4: error: Name \"x\" is not defined  [name-defined]\n",
            [("app.py", "mypy"), ("app.py", "concise")],
        ),
        (  # tsc and eslint on the same line
            "/repo/src/a.ts(3,7): error TS2322: Type 'string' is not assignable.\n"
            "/repo/src/a.ts\n  3:7  error  Bad hook  react-hooks/rules-of-hooks\n",
            [("/repo/src/a.ts", "eslint"), ("/repo/src/a.ts", "tsc")],
        ),
    ],
)  # fmt: skip
def test_parse_diagnostics_mixed_tools_keeps_both(output, expected) -> None:
    result = parse_diagnostics(output, 1)
    assert [(d["file"], d["source"]) for d in result["diagnostics"]] == expected


def test_parse_diagnostics_records_beat_exit_127() -> None:
    out = "src/a.ts(3,7): error TS2322: bad.\nsh: 1: missingtool: not found\n"
    result = parse_diagnostics(out, 127)
    assert result["status"] == "errors"
    assert "reason" not in result


# -- git family -------------------------------------------------------------------


def test_git_status_compact(load_fixture) -> None:
    raw, distilled = _distill(load_fixture, "git_status_dirty.txt", "git_status", "git status")
    assert distilled.splitlines()[0].startswith("## feat/distill")
    # Every path in the raw status survives, with porcelain-style codes.
    assert "A  packages/core/src/repowise/core/distill/store.py" in distilled
    assert " M README.md" in distilled
    assert "?? tests/fixtures/distill/" in distilled
    # The hint boilerplate is gone.
    assert "git restore" not in distilled
    assert _pct(raw, distilled) >= 15.0


def test_git_status_clean_tree() -> None:
    raw = (
        "On branch main\n"
        "Your branch is up to date with 'origin/main'.\n\n"
        "nothing to commit, working tree clean\n"
        "and some\nmore lines\nto pass min_lines\n"
    )
    f = filter_registry.get("git_status")
    distilled = f.distill(raw, command="git status")
    assert "## main...origin/main" in distilled
    assert "clean" in distilled


def test_git_log_subject_and_author(load_fixture) -> None:
    raw, distilled = _distill(load_fixture, "git_log_full.txt", "git_log", "git log -40")
    lines = distilled.splitlines()
    assert lines[0] == "40 commits (subject and author)"
    # Most recent commit is present with its short sha and author, no email.
    first = next(ln for ln in lines if "2ef3f76c" in ln)
    assert "Raghav Chamadiya" in first
    assert "@" not in distilled
    assert _pct(raw, distilled) >= 80.0


@pytest.mark.parametrize(
    ("command", "kept"),
    [
        ("git log", 20),
        ("git log -n 30", 30),
        ("git log -n30", 30),
        ("git log --max-count=25", 25),
        ("git log --max-count 25 --no-merges", 25),
        ("git log -35", 35),
        ("git log -n 5 -n 33", 33),
    ],
)
def test_git_log_honours_an_explicit_count(load_fixture, command: str, kept: int) -> None:
    _raw, distilled = _distill(load_fixture, "git_log_full.txt", "git_log", command)
    assert len(distilled.splitlines()) == kept + 1


def test_git_log_caps_an_explicit_count_at_the_ceiling() -> None:
    from repowise.core.distill.filters import git_log

    total = git_log.MAX_REQUESTED + 50
    commit = "commit {:040x}\nAuthor: A <a@x>\nDate:   Thu Jun 5 10:12:01 2026 +0530\n\n    s\n"
    raw = "\n".join(commit.format(i) for i in range(total))
    distilled = filter_registry.get("git_log").distill(raw, command="git log -n 500")
    lines = distilled.splitlines()
    assert lines[0] == f"{total} commits (showing 100 most recent; subject and author)"
    assert len(lines) == git_log.MAX_REQUESTED + 1


def test_git_log_oneline_honours_an_explicit_count() -> None:
    raw = "\n".join(f"{i:07x}a subject {i}" for i in range(60))
    distilled = filter_registry.get("git_log").distill(raw, command="git log --oneline -n 50")
    lines = distilled.splitlines()
    assert lines[0] == "60 commits (showing 50 most recent; oneline)"
    assert len(lines) == 51


def test_git_diff_keeps_structure(load_fixture) -> None:
    raw, distilled = _distill(
        load_fixture, "git_diff_large.txt", "git_diff", "git diff HEAD~6..HEAD"
    )
    assert distilled.splitlines()[0].startswith("diff:")
    # Every changed file is accounted for: full hunks or a +/- summary line.
    import re

    for m in re.finditer(r"^diff --git a/(?P<a>.+?) b/(?P<b>.+)$", raw, re.MULTILINE):
        assert m.group("b") in distilled, f"file {m.group('b')} unaccounted for"
    assert _pct(raw, distilled) >= 50.0


def test_git_diff_unrecognized_raises() -> None:
    f = filter_registry.get("git_diff")
    with pytest.raises(ValueError):
        f.distill("random text\n" * 50, command="git diff")


# -- git_diff_stat ------------------------------------------------------------------


def _stat_output(n_files: int = 100) -> str:
    lines = []
    for i in range(n_files):
        churn = (i * 7) % 250 + 1
        bars = "+" * min(churn, 20)
        lines.append(f" pkg/module_{i:03d}.py | {churn:4d} {bars}")
    lines.append(" img/logo.png | Bin 1024 -> 2048 bytes")
    lines.append(f" {n_files + 1} files changed, 12345 insertions(+), 6789 deletions(-)")
    return "\n".join(lines) + "\n"


def test_git_diff_stat_keeps_top_by_churn() -> None:
    f = filter_registry.get("git_diff_stat")
    assert f is not None
    raw = _stat_output(100)
    distilled = f.distill(raw, command="git diff --stat HEAD~50..HEAD")
    head = distilled.splitlines()
    assert head[0].startswith("diff --stat: 101 files changed")
    assert "81 more files omitted" in head[1]  # 101 rows - 20 kept
    # The highest-churn row survives; a tiny row does not.
    max_line = max(
        (ln for ln in raw.splitlines() if "|" in ln and "Bin" not in ln and "changed" not in ln),
        key=lambda ln: int(ln.split("|")[1].strip().split()[0]),
    )
    assert max_line in distilled
    assert _pct(raw, distilled) >= 50.0


def test_git_diff_stat_command_routing() -> None:
    stat = filter_registry.get("git_diff_stat")
    hunks = filter_registry.get("git_diff")
    assert stat.matches_command("git diff --stat HEAD~5")
    assert not stat.matches_command("git diff HEAD~5")
    assert not hunks.matches_command("git diff --stat HEAD~5")


def test_git_diff_stat_content_sniff() -> None:
    stat = filter_registry.get("git_diff_stat")
    assert stat.matches_content(_stat_output(50))
    assert not stat.matches_content("random text\n" * 50)


def test_git_diff_stat_mixed_with_hunks_raises() -> None:
    f = filter_registry.get("git_diff_stat")
    mixed = _stat_output(60) + "diff --git a/x.py b/x.py\n+++ b/x.py\n+new line\n"
    with pytest.raises(ValueError):
        f.distill(mixed, command="git diff --stat -p")


def test_git_diff_stat_small_diff_raises() -> None:
    # <= KEEP_STAT_FILES rows: nothing to save, fall back to raw.
    f = filter_registry.get("git_diff_stat")
    with pytest.raises(ValueError):
        f.distill(_stat_output(10), command="git diff --stat")


# -- file_listing -------------------------------------------------------------------


def test_find_paths_grouped_by_directory(load_fixture) -> None:
    raw, distilled = _distill(
        load_fixture, "find_paths.txt", "file_listing", "find packages/core/src -name *.py"
    )
    assert "directories:" in distilled.splitlines()[0]
    assert "packages/core/src/repowise/core/distill/" in distilled
    assert _pct(raw, distilled) >= 60.0


def test_ls_long_compacts_columns(load_fixture) -> None:
    raw, distilled = _distill(load_fixture, "ls_la.txt", "file_listing", "ls -la")
    assert "entries:" in distilled.splitlines()[0]
    assert _pct(raw, distilled) >= 60.0


# -- logs ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "levels"),
    [
        ('time=2026-12-28T00:00:01Z level={} msg="{}" took=3ms', ("info", "warn", "error")),
        ('{{"level":"{}","time":"2026-12-28T00:00:01Z","msg":"{}"}}', ("info", "warn", "error")),
        ('{{"level":{},"time":1766880001,"msg":"{}"}}', ("30", "40", "50")),  # pino
        ('time=2026-12-28T00:00:01Z log_level={} msg="{}"', ("info", "warn", "error")),
        ('msg="{1}" note="set level=debug" level={0}', ("info", "warn", "error")),
    ],
)
def test_logs_keep_the_level_of_structured_lines(line: str, levels: tuple[str, ...]) -> None:
    info, warn, error = levels
    raw = [line.format(info, f"served {i}") for i in range(60)]
    raw[30:30] = [line.format(error, "disk full"), line.format(warn, "retrying")]
    raw[50:50] = [line.format(error, "disk still full")]
    distilled = filter_registry.get("logs").distill("\n".join(raw), command="docker logs api")
    assert "disk full" in distilled
    assert "disk still full" in distilled
    assert "retrying" in distilled
    assert "(x60 similar)" in distilled


def test_logs_collapse_templates_keep_errors(load_fixture) -> None:
    raw, distilled = _distill(load_fixture, "generic_logs.txt", "logs", "tail -200 server.log")
    # Every severe line survives verbatim.
    for line in raw.splitlines():
        if "ERROR" in line:
            assert line in distilled
    # Repeated event templates collapse with a count annotation.
    assert "similar)" in distilled
    assert _pct(raw, distilled) >= 50.0


# -- registry/meta -----------------------------------------------------------------


def test_all_core_filters_registered() -> None:
    names = {f.name for f in filter_registry.filters()}
    assert names >= {
        "test_output",
        "build_output",
        "lint_output",
        "git_status",
        "git_log",
        "git_diff",
        "file_listing",
        "logs",
    }


def test_git_log_zero_count_renders_only_the_header(load_fixture) -> None:
    _raw, distilled = _distill(load_fixture, "git_log_full.txt", "git_log", "git log -n 0")
    assert distilled == "40 commits (showing 0 most recent; subject and author)"


def test_a_small_listing_keeps_every_name() -> None:
    """A 94-entry ``ls`` sampled to four names forced a second call; small ones stay whole."""
    from repowise.core.distill.filters.file_listing import _LOSSLESS_ENTRIES

    f = filter_registry.get("file_listing")
    assert f is not None
    flat = [f"module_{i:03d}.py" for i in range(94)]
    tree = [f"pkg/sub{i % 7}/file_{i:03d}.py" for i in range(_LOSSLESS_ENTRIES)]
    for names in (flat, tree):
        distilled = f.distill("\n".join(names) + "\n", command="ls")
        for name in names:
            assert name.rsplit("/", 1)[-1] in distilled
        assert "more" not in distilled


def test_a_flood_is_still_sampled() -> None:
    from repowise.core.distill.filters.file_listing import _LOSSLESS_ENTRIES

    f = filter_registry.get("file_listing")
    assert f is not None
    names = [f"pkg/file_{i:04d}.py" for i in range(_LOSSLESS_ENTRIES + 1)]
    distilled = f.distill("\n".join(names) + "\n", command="find pkg")
    assert "more" in distilled
    assert names[-1].rsplit("/", 1)[-1] not in distilled


def test_ls_long_keeps_every_entry_when_small(load_fixture) -> None:
    raw, distilled = _distill(load_fixture, "ls_la.txt", "file_listing", "ls -la")
    entries = [ln.split()[-1] for ln in raw.splitlines() if ln[:1] in "-dl" and len(ln.split()) >= 9]
    assert entries
    assert "more entries" not in distilled
    for name in entries:
        assert name in distilled


def test_parse_diagnostics_rustc_abort_summary_is_not_a_record() -> None:
    out = (
        "error[E0308]: mismatched types\n"
        " --> src/main.rs:2:18\n"
        "  |\n"
        '2 |     let x: i32 = "a";\n'
        "  |                  ^^^ expected `i32`, found `&str`\n"
        "\n"
        "error: aborting due to 1 previous error\n"
    )
    [d] = parse_diagnostics(out, 1)["diagnostics"]
    assert (d["file"], d["line"], d["source"]) == ("src/main.rs", 2, "clippy")
