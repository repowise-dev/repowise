"""Unit tests for ``repowise health`` split-line rendering (#7662)."""

from __future__ import annotations

import io
from unittest.mock import patch

from rich.console import Console


def _render_split(**kpis: float | None) -> str:
    from repowise.cli.commands.health_cmd.summary import _render_split_line

    console = Console(file=io.StringIO(), width=400, force_terminal=False)
    with patch("repowise.cli.commands.health_cmd.summary.console", console):
        _render_split_line(kpis)
    return console.file.getvalue()


def test_split_line_is_self_contained_and_sums_displayed_halves() -> None:
    """Split line states the total deduction rather than referring to an unstated one."""
    out = _render_split(structure_average=0.02, history_average=0.03)
    assert "0.05 points off: 0.02 from code shape, 0.03 from history." in out
    assert "History answers to time, not to editing." in out
    assert "Of that deduction" not in out


def test_split_line_total_matches_rounded_halves() -> None:
    """Displayed total is the sum of the rounded halves so the parts always add up."""
    out = _render_split(structure_average=0.004, history_average=0.006)
    assert "0.01 points off: 0.00 from code shape, 0.01 from history." in out


def test_split_line_prints_nothing_when_missing_or_rounds_to_zero() -> None:
    """Zero, sub-cent, and missing halves produce no split line."""
    assert _render_split(structure_average=0.0, history_average=0.0) == ""
    assert _render_split(structure_average=0.001, history_average=0.002) == ""
    assert _render_split(structure_average=None, history_average=0.03) == ""
    assert _render_split(structure_average=0.02, history_average=None) == ""


def test_split_line_handles_single_sided_deductions() -> None:
    """Single-sided deductions show cleanly and omit the history note when history is zero."""
    structure_only = _render_split(structure_average=0.05, history_average=0.0)
    assert "0.05 points off: 0.05 from code shape, 0.00 from history." in structure_only
    assert "History answers to time, not to editing." not in structure_only

    history_only = _render_split(structure_average=0.0, history_average=0.05)
    assert "0.05 points off: 0.00 from code shape, 0.05 from history." in history_only
    assert "History answers to time, not to editing." in history_only
