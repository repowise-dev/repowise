"""``repowise health`` lists advisory findings apart from the counted ones."""

from __future__ import annotations

import io
from unittest.mock import patch

from rich.console import Console

from repowise.cli.commands.health_cmd import command as health_module
from repowise.core.analysis.health.models import HealthFindingData, Severity


def _finding(marker: str, impact: float, dimension: str) -> HealthFindingData:
    return HealthFindingData(
        biomarker_type=marker,
        severity=Severity.MEDIUM,
        file_path="src/app.py",
        function_name="run",
        line_start=1,
        line_end=9,
        details={},
        health_impact=impact,
        dimension=dimension,
    )


def test_header_counts_the_scored_rows_and_advisory_rows_are_marked_last() -> None:
    findings = [
        _finding("brain_method", 0.0, "advisory"),
        _finding("complex_method", 1.2, "defect"),
        _finding("repeated_nesting", 0.0, "advisory"),
        _finding("large_method", 0.4, "defect"),
    ]
    console = Console(file=io.StringIO(), width=400, force_terminal=False)
    with patch.object(health_module, "console", console):
        health_module._render_findings_table(findings)
    out = console.file.getvalue()

    assert "2 open findings (+2 advisory, not scored):" in out
    rows = [line for line in out.splitlines() if "src/app.py" in line]
    order = ["complex_method", "large_method", "brain_method", "repeated_nesting"]
    assert all(marker in row for marker, row in zip(order, rows, strict=True))
    assert all("advisory" in r and "-0.00" not in r for r in rows[2:])
    assert "-1.20" in rows[0] and "advisory" not in rows[0]


def test_history_markers_are_context_beside_the_list_never_rows_in_it() -> None:
    findings = [
        _finding("change_entropy", 0.9, "defect"),
        _finding("complex_method", 0.4, "defect"),
        _finding("co_change_scatter", 0.8, "defect"),
        _finding("hidden_coupling", 0.0, "advisory"),
    ]
    console = Console(file=io.StringIO(), width=400, force_terminal=False)
    with patch.object(health_module, "console", console):
        health_module._render_findings_table(findings)
    out = console.file.getvalue()

    # The total still counts every scored finding, as get_overview does.
    assert (
        "3 open findings (+1 advisory, not scored; 3 from git history, kept as context below):"
        in out
    )
    rows = [line for line in out.splitlines() if "src/app.py" in line]
    assert len(rows) == 1 and "complex_method" in rows[0]
    assert "History context, not ranked: 3 markers on 1 file (" in out
    assert "Change entropy 1" in out and "Co-change scatter 1" in out
    # Only a narrowed run names the rows.
    assert "  Change entropy: src/app.py run" not in out

    console = Console(file=io.StringIO(), width=400, force_terminal=False)
    with patch.object(health_module, "console", console):
        health_module._render_findings_table(findings, narrowed=True)
    assert "  Change entropy: src/app.py run" in console.file.getvalue()


def test_a_file_with_only_history_markers_prints_no_empty_table() -> None:
    console = Console(file=io.StringIO(), width=400, force_terminal=False)
    with patch.object(health_module, "console", console):
        health_module._render_findings_table([_finding("prior_defect", 0.7, "defect")])
    out = console.file.getvalue()
    assert "Severity" not in out and "History context, not ranked: 1 markers" not in out
    assert "History context, not ranked: 1 marker" in out


def test_no_advisory_note_without_advisory_rows() -> None:
    console = Console(file=io.StringIO(), width=400, force_terminal=False)
    with patch.object(health_module, "console", console):
        health_module._render_findings_table([_finding("complex_method", 1.2, "defect")])
    out = console.file.getvalue()
    assert "1 open findings:" in out and "advisory" not in out


def test_narrowed_history_rows_keep_bracketed_paths_and_say_when_cut() -> None:
    from dataclasses import replace

    row = replace(_finding("change_entropy", 0.5, "defect"), file_path="app/[slug]/page.tsx")
    findings = [row] * (health_module.HISTORY_CONTEXT_ROWS + 3)
    console = Console(file=io.StringIO(), width=400, force_terminal=False)
    with patch.object(health_module, "console", console):
        health_module._render_findings_table(findings, narrowed=True)
    out = console.file.getvalue()
    assert "  Change entropy: app/[slug]/page.tsx run" in out
    assert "  +3 more not named" in out
