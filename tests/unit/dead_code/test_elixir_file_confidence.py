"""Elixir unreachable-file findings are capped: modules are wired by name.

A Phoenix controller is named in ``router.ex``, a supervision child in a
``children`` list, a plug in a pipeline: none of it is a file import, so
``in_degree=0`` is a property of the language, not evidence of deadness.
"""

from __future__ import annotations

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer, DeadCodeKind
from repowise.core.analysis.dead_code.risk_factors import RISK_CAP_CONFIDENCE
from tests.unit.dead_code._helpers import _build_graph, _old_date

_STALE = {"commit_count_90d": 0, "last_commit_at": _old_date(800), "age_days": 900}


def _fn(name: str) -> dict:
    return {
        "name": name,
        "kind": "function",
        "visibility": "public",
        "decorators": [],
        "start_line": 3,
        "end_line": 9,
        "language": "elixir",
    }


def _analyze(nodes: dict, source_map: dict[str, bytes]):
    graph = _build_graph(nodes)
    analyzer = DeadCodeAnalyzer(
        graph, git_meta_map={path: dict(_STALE) for path in nodes}, source_map=source_map
    )
    return analyzer.analyze({"detect_zombie_packages": False, "min_confidence": 0.0})


def _file_finding(report, path):
    return next(
        (f for f in report.findings if f.kind is DeadCodeKind.UNREACHABLE_FILE and f.file_path == path),
        None,
    )


def test_elixir_file_is_capped_whatever_its_age():
    path = "lib/app/telemetry.ex"
    report = _analyze(
        {path: {"language": "elixir", "symbols": [_fn("init")]}},
        {path: b"defmodule App.Telemetry do\n  def init(_) do\n  end\nend\n"},
    )
    finding = _file_finding(report, path)
    assert finding is not None
    assert finding.confidence == pytest.approx(RISK_CAP_CONFIDENCE)
    assert any("Reached by name" in line for line in finding.evidence)
