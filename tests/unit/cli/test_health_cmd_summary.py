"""The health split line names what it splits without outside help.

`repowise health` used to print "Of that deduction, ..." right under the
headline, but no line before it stated a deduction. The line now carries
the total itself and stays quiet when there is nothing to split.
"""

from __future__ import annotations

import io
import re
from unittest.mock import patch

from rich.console import Console

from repowise.cli.commands.health_cmd.summary import _render_split_line


def _split_line(kpis: dict) -> str:
    console = Console(file=io.StringIO(), width=400, force_terminal=False)
    with patch("repowise.cli.commands.health_cmd.summary.console", console):
        _render_split_line(kpis)
    return re.sub(r"\s+", " ", console.file.getvalue()).strip()


def test_the_split_line_names_the_total_it_splits() -> None:
    """A reader sees the points off and the two halves in one line."""
    out = _split_line({"structure_average": 0.02, "history_average": 0.03})
    assert "0.05 points off" in out
    assert "0.02 from code shape" in out
    assert "0.03 from history" in out


def test_the_split_line_stays_quiet_when_nothing_is_deducted() -> None:
    """A clean repo gets no split of nothing."""
    assert _split_line({"structure_average": 0.0, "history_average": 0.0}) == ""


def test_the_split_line_stays_quiet_when_both_halves_round_to_zero() -> None:
    """Halves below the printed precision are not a deduction worth a line."""
    assert _split_line({"structure_average": 0.004, "history_average": 0.003}) == ""


def test_the_split_line_prints_when_one_half_rounds_to_zero() -> None:
    """One real half is enough: the line still names the total and both halves."""
    out = _split_line({"structure_average": 0.0, "history_average": 0.03})
    assert "0.03 points off" in out
    assert "0.00 from code shape" in out
    assert "0.03 from history" in out


def test_the_split_line_stays_quiet_when_a_half_is_missing() -> None:
    """A half the report did not compute is not split (existing behavior)."""
    assert _split_line({"structure_average": 0.02}) == ""
    assert _split_line({"history_average": 0.03}) == ""
    assert _split_line({}) == ""
