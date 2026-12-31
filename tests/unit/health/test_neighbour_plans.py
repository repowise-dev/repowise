"""The clone plans of files nobody edited, made again in an update."""

from __future__ import annotations

from pathlib import Path

import networkx as nx
import pytest

from repowise.core.analysis.health import file_evaluator
from repowise.core.analysis.health.engine import HealthAnalyzer
from repowise.core.analysis.health.neighbours import StoredFile, StoredSignals
from repowise.core.ingestion import ASTParser, FileTraverser
from tests.integration.test_update_plan_values import _cloned

_NAMES = ("a", "b", "c")


def _update(root: Path, **stored):
    """The report and the clone plans of an update that edited c.py, one of three files with
    the same block."""
    for name in _NAMES:
        (root / f"{name}.py").write_text(_cloned(name), encoding="utf-8")
    parser = ASTParser()
    parsed = [
        parser.parse_file(fi, Path(fi.abs_path).read_bytes())
        for fi in FileTraverser(root).traverse()
    ]
    analyzer = HealthAnalyzer(nx.DiGraph(), git_meta_map={}, parsed_files=parsed, repo_root=root)
    idle = {f"{name}.py": StoredFile(False) for name in _NAMES[:2]}
    report = analyzer.analyze(
        None,
        changed_files={"c.py"},
        duplication_files={"c.py"},
        stored=StoredSignals(idle, **stored),
    )
    return report, [k for k in report.neighbour_plans if k.refactoring_type == "extract_helper"]


@pytest.mark.parametrize("known", [True, False])
def test_unknown_history_changes_no_clone_plan(tmp_path: Path, known: bool) -> None:
    _, made = _update(tmp_path, co_change_known=known)
    kept = [(p.file_path, len(p.plan["occurrences"])) for kind in made for p in kind.plans]
    assert kept == ([("a.py", 3)] if known else [])
    assert [kind.file_paths for kind in made] == ([["a.py", "b.py"]] if known else [])


def test_a_file_whose_plans_fail_keeps_them_and_the_pass_goes_on(tmp_path: Path, monkeypatch) -> None:
    real = file_evaluator.detect_refactorings

    def fails(ctx, **kwargs):
        if ctx.file_path == "a.py":
            raise OSError("gone")
        return real(ctx, **kwargs)

    monkeypatch.setattr(file_evaluator, "detect_refactorings", fails)
    report, made = _update(tmp_path, co_change_known=True)
    assert [(kind.file_paths, kind.plans) for kind in made] == [(["b.py"], [])]
    assert [metric.file_path for metric in report.metrics] == ["c.py"]
    assert report.incomplete == {"a.py"}
