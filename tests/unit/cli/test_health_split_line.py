"""The health split line must name its own deduction and skip a zero split."""

from __future__ import annotations

from unittest.mock import patch

from repowise.cli.commands.health_cmd import summary


def test_split_line_is_self_contained():
    with patch.object(summary.console, "print") as printed:
        summary._render_split_line(
            {"structure_average": 0.02, "history_average": 0.03}
        )

    printed.assert_called_once()
    text = printed.call_args.args[0]
    assert "0.05 points off" in text
    assert "code shape" in text
    assert "history" in text
    assert "Of that deduction" not in text


def test_split_line_silent_when_both_round_to_zero():
    with patch.object(summary.console, "print") as printed:
        summary._render_split_line({"structure_average": 0.0, "history_average": 0.0})

    printed.assert_not_called()
