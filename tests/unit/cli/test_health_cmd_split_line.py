"""The split line states its deduction, and skips it when there is none."""

from __future__ import annotations

from io import StringIO

from rich.console import Console

from repowise.cli.commands.health_cmd import summary


def test_split_line_states_the_deduction(monkeypatch):
    buffer = StringIO()
    monkeypatch.setattr(summary, "console", Console(file=buffer, width=200))
    summary._render_split_line({"structure_average": 1.5, "history_average": 0.5})
    out = buffer.getvalue()
    assert "Deduction of 2.00 points" in out
    assert "1.50" in out and "0.50" in out
    assert "Of that deduction" not in out


def test_split_line_skips_zero_deduction(monkeypatch):
    buffer = StringIO()
    monkeypatch.setattr(summary, "console", Console(file=buffer, width=200))
    summary._render_split_line({"structure_average": 0.0, "history_average": 0.0})
    assert buffer.getvalue() == ""


def test_split_line_skips_missing_halves(monkeypatch):
    buffer = StringIO()
    monkeypatch.setattr(summary, "console", Console(file=buffer, width=200))
    summary._render_split_line({"structure_average": 1.0})
    assert buffer.getvalue() == ""


def test_split_line_skips_deduction_that_rounds_to_zero(monkeypatch):
    buffer = StringIO()
    monkeypatch.setattr(summary, "console", Console(file=buffer, width=200))
    summary._render_split_line({"structure_average": 0.002, "history_average": 0.002})
    assert buffer.getvalue() == ""
