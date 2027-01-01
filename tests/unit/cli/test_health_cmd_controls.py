"""``repowise health`` offers the same two controls the API and MCP do.

An agent or a script that can ask "is this repo's code getting better" through
one surface and not another gets a different answer depending on where it
asked, which is the drift these two options exist to remove.
"""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from click.testing import CliRunner
from rich.console import Console

from repowise.cli.commands.health_cmd import command as health_module
from repowise.cli.commands.health_cmd.command import health_command
from repowise.cli.main import cli
from repowise.core.analysis.health.counts import COUNTS, DEFAULT_COUNTS
from repowise.core.analysis.health.scope import DEFAULT_SCOPE, SCOPES


def _option(name: str):
    return next(p for p in health_command.params if p.name == name)


def test_both_controls_offer_the_shared_vocabulary() -> None:
    scope, counts = _option("scope"), _option("counts")
    assert tuple(scope.type.choices) == SCOPES
    assert scope.default == DEFAULT_SCOPE
    assert tuple(counts.type.choices) == COUNTS
    assert counts.default == DEFAULT_COUNTS


def test_an_unknown_value_is_refused_rather_than_silently_defaulted() -> None:
    # Falling back to the default would report the calibrated number under a
    # flag that asked for the other one. Assert on click's rejection and not
    # just a non-zero exit: a missing index exits non-zero too.
    result = CliRunner().invoke(cli, ["health", "--counts", "code-shape"])
    assert result.exit_code != 0
    assert "Invalid value for '--counts'" in result.output
    assert "code-shape" in result.output


def test_production_scope_leaves_out_tooling_vendored_and_generated_files() -> None:
    """``--scope production`` reads the file set ``production_average`` does."""

    def row(path: str, score: float, origin: str) -> SimpleNamespace:
        return SimpleNamespace(
            file_path=path, score=score, nloc=100, is_test=False, code_origin=origin
        )

    rows = [
        row("src/a.py", 4.0, "production"),
        row("scripts/release.py", 10.0, "tooling"),
        row("vendor/lib.js", 10.0, "vendored"),
        row("src/gen/api_pb2.py", 10.0, "generated"),
    ]
    report = SimpleNamespace(metrics=rows, findings=[], kpis={})
    opts = SimpleNamespace(scope="production", counts=DEFAULT_COUNTS, keeps=lambda _p: True)
    metrics, _, _ = health_module._scope_report(report, set(), opts)
    assert [m.file_path for m in metrics] == ["src/a.py"]
    assert report.kpis["average_health"] == report.kpis["production_average"] == 4.0


def test_the_distribution_line_names_every_band() -> None:
    """Three segments on a five-band scale reads as a scale that has three."""
    import re

    from repowise.cli.commands.health_cmd.summary import _render_distribution_line
    from repowise.core.analysis.health.grading import BAND_LABEL, BAND_ORDER

    console = Console(file=io.StringIO(), width=400, force_terminal=False)
    with patch("repowise.cli.commands.health_cmd.summary.console", console):
        _render_distribution_line(
            {
                "total_files": 5,
                "total_nloc": 500,
                "bands": {b: {"files": 1, "nloc": 100, "pct": 20.0} for b in BAND_ORDER},
            }
        )
    out = re.sub(r"\s+", " ", console.file.getvalue())
    for band in BAND_ORDER:
        assert f"{BAND_LABEL[band].lower()} (1 files)" in out


def test_the_trend_says_the_controls_do_not_reach_it() -> None:
    """The trend reads calibrated snapshots, so a flag on it would be a lie."""
    runner = CliRunner()
    with runner.isolated_filesystem():
        Path(".repowise").mkdir()
        with (
            patch.object(health_module, "_render_trend") as render,
            patch.object(health_module, "resolve_command_target") as resolve,
        ):
            resolve.return_value = SimpleNamespace(
                is_workspace=False,
                repo_path=Path("."),
                narrow=lambda *a, **k: Path("."),
            )
            result = runner.invoke(cli, ["health", "--trend", "--counts", "code_shape"])
        render.assert_called_once()
    assert "do not apply to it" in result.output


def test_the_trend_stays_quiet_when_no_control_was_passed() -> None:
    runner = CliRunner()
    with runner.isolated_filesystem():
        Path(".repowise").mkdir()
        with (
            patch.object(health_module, "_render_trend"),
            patch.object(health_module, "resolve_command_target") as resolve,
        ):
            resolve.return_value = SimpleNamespace(
                is_workspace=False,
                repo_path=Path("."),
                narrow=lambda *a, **k: Path("."),
            )
            result = runner.invoke(cli, ["health", "--trend"])
    assert "do not apply to it" not in result.output


def test_the_trend_without_an_index_says_so_and_creates_none(tmp_path: Path) -> None:
    result = CliRunner().invoke(cli, ["health", str(tmp_path), "--trend"])
    assert result.exit_code == 1
    assert "has no repowise index" in result.output
    assert "repowise init" in result.output
    assert "--recompute" not in result.output
    assert not (tmp_path / ".repowise").exists()


def test_the_report_leads_with_fix_first() -> None:
    """Title, where, why, effort and the verify command, from the shared queue."""
    from repowise.cli.commands.health_cmd.summary import _render_fix_first
    from repowise.core.analysis.health.fix_first import build_fix_first
    from tests.unit.health.fix_first_rows import (
        FINDINGS,
        METRICS,
        PERFORMANCE,
        PLANS,
        REFACTORING,
    )

    queue = build_fix_first(
        metrics=METRICS,
        findings=FINDINGS,
        refactoring=REFACTORING,
        performance=PERFORMANCE,
        plans=PLANS,
        limit=3,
    )
    console = Console(file=io.StringIO(), width=400, force_terminal=False)
    with patch("repowise.cli.commands.health_cmd.summary.console", console):
        due = queue.part("queue")
        _render_fix_first((due, queue.counts(len(due.items))))
        _render_fix_first(None)
    out = console.file.getvalue()
    assert out.startswith("\nFix first (2 of 2 due")
    # The growing, reachable database loop leads; the refactor follows.
    assert " 1. Batch the database calls loops make through load_all " in out
    assert " 2. Start breaking up run (CCN 44, 50 lines): first lift lines 20-35 " in out
    # The later item is counted as backlog, never listed among the queue's items.
    assert " 3. " not in out
    assert "Backlog: 1 lower-priority item, kept apart from the queue" in out
    assert "src/core.py:10" in out
    assert "verify: pytest tests/test_core_0.py" in out
    # No item here carries a timing, so no measure line is printed.
    assert "measure before" not in out


def test_a_performance_item_says_how_to_re_measure() -> None:
    """``verify.measure`` reaches the Fix-first lead: the baseline, then the comparison."""
    from dataclasses import replace

    from repowise.cli.commands.health_cmd.summary import _render_fix_first
    from repowise.core.analysis.health.fix_first import build_fix_first
    from repowise.core.perf_measure import verify_measure
    from tests.unit.health.fix_first_rows import (
        FINDINGS,
        METRICS,
        PERFORMANCE,
        PLANS,
        REFACTORING,
    )

    queue = build_fix_first(
        metrics=METRICS,
        findings=FINDINGS,
        refactoring=REFACTORING,
        performance=PERFORMANCE,
        plans=PLANS,
        limit=1,
    )
    target = {
        "command": "python -m app build",
        "workload": "app",
        "class": "entry_point",
        "cwd": "svc",
    }
    item = queue.items[0]
    timed = replace(item, verify=replace(item.verify, measure=verify_measure(target, "load_all")))
    console = Console(file=io.StringIO(), width=400, force_terminal=False)
    with patch("repowise.cli.commands.health_cmd.summary.console", console):
        _render_fix_first((replace(queue, items=(timed,)), queue.counts(1)))
    out = console.file.getvalue()
    assert (
        "measure before: repowise perf measure --save before-load_all -- python -m app build "
        "(from svc)" in out
    )
    assert (
        "measure after: repowise perf measure --against before-load_all -- python -m app build "
        "(from svc)" in out
    )

    from repowise.cli.commands.health_cmd.summary import _measure_lines

    at_root = _measure_lines(verify_measure({**target, "cwd": ""}, "load_all"))
    assert all(line.endswith("[dim](from the repository root)[/dim]") for line in at_root)


def _mostly_unanalysed_output(*args: str) -> str:
    """``repowise health`` over 4 scored files beside 431 it cannot analyse."""
    from repowise.core.analysis.health.models import HealthFileMetricData
    from repowise.core.analysis.health.scoring import compute_kpis

    def row(path: str, score: float | None) -> HealthFileMetricData:
        return HealthFileMetricData(
            file_path=path,
            score=score,
            max_ccn=None if score is None else 1,
            max_nesting=None if score is None else 1,
            nloc=10,
            has_test_file=False,
            defect_score=score,
        )

    metrics = [row(f"s{i}.swift", 10.0) for i in range(4)]
    metrics += [row(f"u{i}.swift", None) for i in range(431)]
    report = SimpleNamespace(metrics=metrics, findings=[], kpis=compute_kpis(metrics, set()))
    console = Console(file=io.StringIO(), width=400, force_terminal=False)
    runner = CliRunner()
    with runner.isolated_filesystem():
        Path(".repowise").mkdir()
        with (
            patch.object(health_module, "resolve_command_target") as resolve,
            patch.object(health_module, "_load_stored_report", return_value=(report, set(), {})),
            patch.object(health_module, "_load_fix_first", return_value=None),
            patch.object(health_module, "_render_defect_accuracy_line"),
            patch.object(health_module, "_render_performance_section"),
            patch.object(health_module, "console", console),
        ):
            resolve.return_value = SimpleNamespace(
                is_workspace=False,
                repo_path=Path("."),
                narrow=lambda *a, **k: Path("."),
            )
            result = runner.invoke(cli, ["health", *args])
    assert result.exit_code == 0, result.output
    return console.file.getvalue()


def test_a_mostly_unanalysed_repo_gets_no_band_in_any_scope() -> None:
    """A narrowed recompute keeps the unanalysed files in the share."""
    for args in ((), ("--scope", "production")):
        out = _mostly_unanalysed_output(*args)
        # Never a bare score: coverage sits on the headline itself.
        assert "Code health: 10.0/10 across 4 of 435 code files ·" in out, args
        # No band anywhere on the line, the worst file's included.
        assert "Excellent" not in out, args


def test_the_headline_names_production_code_while_tests_are_in_it() -> None:
    def headline(**kpis) -> str:
        console = Console(file=io.StringIO(), width=400, force_terminal=False)
        with patch.object(health_module, "console", console):
            health_module._render_headline(kpis, False, 0)
        return console.file.getvalue()

    base = {"average_health": 8.0, "production_average": 6.0, "file_count": 2}
    # Every score carries its band: 6.0 is Fair beside a Good headline.
    assert "[Good] · Production code: 6.0/10 [Fair] · Worst:" in headline(
        **base, production_file_count=1
    )
    # Narrowed to production, the two figures are one.
    narrowed = headline(**base, production_file_count=2)
    assert "Production code" not in narrowed and "[Good] · Worst:" in narrowed


def test_the_headline_names_hotspot_health_only_when_there_is_one() -> None:
    def headline(**kpis) -> str:
        console = Console(file=io.StringIO(), width=400, force_terminal=False)
        with patch.object(health_module, "console", console):
            health_module._render_headline(kpis, False, 0)
        return console.file.getvalue()

    out = headline(average_health=8.0, hotspot_health=6.5, worst_performer_score=1.0)
    assert "Hotspot: 6.5/10 [Fair] · Worst: 1.0/10 [At risk]" in out
    assert "Hotspot" not in headline(average_health=8.0, hotspot_health=None)


def test_the_performance_line_leads_with_the_causes_worth_fixing_now() -> None:
    """The stored headline every surface prints, not a raw finding count."""
    from repowise.cli.commands.health_cmd.summary import _render_performance_section
    from repowise.core.analysis.health.perf.coverage import PerfCoverage
    from repowise.core.persistence.crud.analysis.performance import PerformanceHeadline

    coverage = PerfCoverage(
        analyzed_files=10, covered_files=9, covered_nloc=9000, total_nloc=10000
    )
    report = SimpleNamespace(kpis={"performance_average": 9.7})
    console = Console(file=io.StringIO(), width=400, force_terminal=False)
    with patch("repowise.cli.commands.health_cmd.summary.console", console):
        _render_performance_section(report, coverage, PerformanceHeadline(4, 415, 926, 9.03))
    out = console.file.getvalue()
    assert (
        "4 causes worth fixing now · 415 open in production code · 926 overall · "
        "9.03/10K covered LOC · avg score 9.7/10" in out
    )
    assert "to investigate" not in out


def test_the_performance_line_names_the_causes_to_investigate() -> None:
    """Measured hotspots with no next step are not counted as worth fixing now."""
    from repowise.cli.commands.health_cmd.summary import _render_performance_section
    from repowise.core.analysis.health.perf.coverage import PerfCoverage
    from repowise.core.persistence.crud.analysis.performance import PerformanceHeadline

    coverage = PerfCoverage(analyzed_files=10, covered_files=9, covered_nloc=9000, total_nloc=10000)
    report = SimpleNamespace(kpis={"performance_average": 10.0})
    console = Console(file=io.StringIO(), width=400, force_terminal=False)
    with patch("repowise.cli.commands.health_cmd.summary.console", console):
        _render_performance_section(report, coverage, PerformanceHeadline(0, 7, 7, 3.02, 3))
    assert (
        "0 causes worth fixing now · 3 to investigate · 7 open in production code · 7 overall"
        in console.file.getvalue()
    )


def test_the_report_names_the_measured_hotspots_get_health_leaves_out() -> None:
    """The CLI counts them and get_health does not, so the gap is labelled."""
    from repowise.cli.commands.health_cmd.summary import _render_agent_hidden_line

    console = Console(file=io.StringIO(), width=400, force_terminal=False)
    with patch("repowise.cli.commands.health_cmd.summary.console", console):
        _render_agent_hidden_line(0)
        assert console.file.getvalue() == ""
        _render_agent_hidden_line(2)
    assert "count 2 measured hotspots with no next step" in console.file.getvalue()
    assert "get_health leaves those out" in console.file.getvalue()


def test_the_headline_floors_every_score_as_status_and_the_web_do() -> None:
    """8.07 prints 8.0, the figure ``repowise status``, the badge and every page show."""
    console = Console(file=io.StringIO(), width=400, force_terminal=False)
    with patch.object(health_module, "console", console):
        health_module._render_headline(
            {"average_health": 8.07, "hotspot_health": 6.99, "worst_performer_score": 3.17},
            False,
            0,
        )
    out = console.file.getvalue()
    assert "Code health: 8.0/10" in out
    assert "Hotspot: 6.9/10" in out and "Worst: 3.1/10" in out


def test_fix_first_verify_line_discloses_capped_test_count() -> None:
    """A capped verify command says how many of the reaching tests it runs;
    an untruncated item stays unchanged (#7322)."""
    from dataclasses import replace

    from repowise.cli.commands.health_cmd.summary import _render_fix_first
    from repowise.core.analysis.health.fix_first import build_fix_first
    from repowise.core.analysis.health.fix_first._parts import _verify
    from tests.unit.health.fix_first_rows import (
        FINDINGS,
        METRICS,
        PERFORMANCE,
        PLANS,
        REFACTORING,
    )

    queue = build_fix_first(
        metrics=METRICS,
        findings=FINDINGS,
        refactoring=REFACTORING,
        performance=PERFORMANCE,
        plans=PLANS,
        limit=1,
    )
    item = queue.items[0]

    capped_tests = [f"tests/test_mod_{i:02d}.py" for i in range(12)]
    capped_cmd = "pytest " + " ".join(capped_tests)
    capped_verify = _verify(
        {"tests": capped_tests, "total": 186, "commands": [capped_cmd], "basis": "inferred"}
    )
    assert capped_verify.command_tests == 12

    console = Console(file=io.StringIO(), width=600, force_terminal=False)
    with patch("repowise.cli.commands.health_cmd.summary.console", console):
        _render_fix_first((replace(queue, items=(replace(item, verify=capped_verify),)), queue.counts(1)))
    out = console.file.getvalue()
    assert f"verify: {capped_cmd} (runs 12 of 186 tests that reach it)" in out

    # Stored snapshots written before command_tests existed still count the pytest file targets.
    legacy_verify = replace(capped_verify, command_tests=None)
    console_legacy = Console(file=io.StringIO(), width=600, force_terminal=False)
    with patch("repowise.cli.commands.health_cmd.summary.console", console_legacy):
        _render_fix_first((replace(queue, items=(replace(item, verify=legacy_verify),)), queue.counts(1)))
    assert "(runs 12 of 186 tests that reach it)" in console_legacy.file.getvalue()

    # Selector-level tests widened to their containing files disclose the widening instead of
    # understating the run count (both with command_tests and on pre-field snapshots).
    selector_tests = [f"tests/test_grp_{i % 3}.py::test_case_{i}" for i in range(12)]
    widened_cmd = "pytest tests/test_grp_0.py tests/test_grp_1.py tests/test_grp_2.py"
    widened_verify = _verify(
        {"tests": selector_tests, "total": 30, "commands": [widened_cmd], "basis": "measured"}
    )
    assert widened_verify.command_tests == 12
    assert widened_verify.command_widened is True
    console_widened = Console(file=io.StringIO(), width=600, force_terminal=False)
    with patch("repowise.cli.commands.health_cmd.summary.console", console_widened):
        _render_fix_first((replace(queue, items=(replace(item, verify=widened_verify),)), queue.counts(1)))
    assert "(runs containing files; 12+ of 30 tests that reach it)" in console_widened.file.getvalue()

    legacy_widened = replace(widened_verify, command_tests=None, command_widened=False)
    console_legacy_widened = Console(file=io.StringIO(), width=600, force_terminal=False)
    with patch("repowise.cli.commands.health_cmd.summary.console", console_legacy_widened):
        _render_fix_first(
            (replace(queue, items=(replace(item, verify=legacy_widened),)), queue.counts(1))
        )
    assert (
        "(runs containing files; 5+ of 30 tests that reach it)"
        in console_legacy_widened.file.getvalue()
    )

    # Untruncated items (even when total exceeds MAX_TESTS=5 but fits in command) show no suffix.
    full_tests = [f"tests/test_mod_{i:02d}.py" for i in range(8)]
    full_cmd = "pytest " + " ".join(full_tests)
    full_verify = _verify(
        {"tests": full_tests, "total": 8, "commands": [full_cmd], "basis": "inferred"}
    )
    assert full_verify.command_tests is None
    console_full = Console(file=io.StringIO(), width=600, force_terminal=False)
    with patch("repowise.cli.commands.health_cmd.summary.console", console_full):
        _render_fix_first((replace(queue, items=(replace(item, verify=full_verify),)), queue.counts(1)))
    full_out = console_full.file.getvalue()
    assert f"verify: {full_cmd}" in full_out
    assert "tests that reach it" not in full_out


def test_health_badge_supports_json_format() -> None:
    """``--badge --format json`` emits JSON with score and badges; plain ``--badge`` stays Markdown."""
    import json

    from repowise.core.analysis.health.models import HealthFileMetricData
    from repowise.core.analysis.health.scoring import compute_kpis

    metrics = [
        HealthFileMetricData(
            file_path="app.py",
            score=9.5,
            max_ccn=1,
            max_nesting=1,
            nloc=10,
            has_test_file=True,
            defect_score=9.5,
        )
    ]
    report = SimpleNamespace(metrics=metrics, findings=[], kpis=compute_kpis(metrics, set()))
    runner = CliRunner()
    with runner.isolated_filesystem():
        Path(".repowise").mkdir()
        with (
            patch.object(health_module, "resolve_command_target") as resolve,
            patch.object(health_module, "_load_stored_report", return_value=(report, set(), {})),
            patch.object(health_module, "_render_defect_accuracy_line"),
            patch.object(health_module, "err_console", Console(file=io.StringIO())),
        ):
            resolve.return_value = SimpleNamespace(
                is_workspace=False,
                repo_path=Path("."),
                narrow=lambda *a, **k: Path("."),
            )
            json_res = runner.invoke(health_command, ["--badge", "--format", "json"])
            assert json_res.exit_code == 0, json_res.output
            data = json.loads(json_res.stdout)
            assert data["score"] == 9.5
            assert data["static_badge"].startswith("![code health](https://img.shields.io/badge/health-")
            assert data["live_badge"].startswith("![code health](https://img.shields.io/endpoint?")

            console_md = Console(file=io.StringIO(), width=400, force_terminal=False)
            with patch("repowise.cli.commands.health_cmd.summary.console", console_md):
                md_res = runner.invoke(health_command, ["--badge"])
                assert md_res.exit_code == 0, md_res.output
            md_out = console_md.file.getvalue()
            assert "Static badge (current score):" in md_out
            assert "Live badge" in md_out


def test_health_badge_json_empty_report_includes_null_badges() -> None:
    import json

    from repowise.core.analysis.health.scoring import compute_kpis

    report = SimpleNamespace(metrics=[], findings=[], kpis=compute_kpis([], set()))
    runner = CliRunner()
    with runner.isolated_filesystem():
        Path(".repowise").mkdir()
        with (
            patch.object(health_module, "resolve_command_target") as resolve,
            patch.object(health_module, "_load_stored_report", return_value=(report, set(), {})),
            patch.object(health_module, "_render_defect_accuracy_line"),
            patch.object(health_module, "err_console", Console(file=io.StringIO())),
        ):
            resolve.return_value = SimpleNamespace(
                is_workspace=False,
                repo_path=Path("."),
                narrow=lambda *a, **k: Path("."),
            )
            json_res = runner.invoke(health_command, ["--badge", "--format", "json"])
            assert json_res.exit_code == 0, json_res.output
            data = json.loads(json_res.stdout)
            assert data["score"] is None
            assert data["static_badge"] is None
            assert data["live_badge"] is None
            assert "error" in data
