"""The clone plans of files nobody edited, made again in an update."""

from __future__ import annotations

from pathlib import Path

import networkx as nx
import pytest

from repowise.core.analysis.health import engine, file_evaluator
from repowise.core.analysis.health.engine import HealthAnalyzer
from repowise.core.analysis.health.neighbours import StoredFile, StoredSignals
from repowise.core.analysis.health.refactoring.split_file import SplitFileDetector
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


def _judged(root: Path, graph: nx.DiGraph, gone: str | None = None):
    """The report of an update that edited c.py and judges a.py and b.py."""
    for name in _NAMES:
        (root / f"{name}.py").write_text(f"def {name}():\n    return 1\n", encoding="utf-8")
    parser = ASTParser()
    parsed = [
        parser.parse_file(fi, Path(fi.abs_path).read_bytes())
        for fi in FileTraverser(root).traverse()
    ]
    if gone:
        (root / gone).unlink()
    analyzer = HealthAnalyzer(graph, git_meta_map={}, parsed_files=parsed, repo_root=root)
    idle = {name: StoredFile(False) for name in ("a.py", "b.py")}
    stored = StoredSignals(idle, graph_reads={name: "before" for name in idle})
    return analyzer.analyze(None, changed_files={"c.py"}, stored=stored)


def test_a_file_that_cannot_be_read_keeps_its_cycle_plan(tmp_path: Path) -> None:
    graph = nx.DiGraph()
    for name in _NAMES:
        graph.add_node(f"{name}.py", node_type="file", language="python")
    graph.add_edge("a.py", "b.py", edge_type="imports")
    graph.add_edge("b.py", "a.py", edge_type="imports")
    made = _judged(tmp_path, graph, gone="a.py").neighbour_plans
    assert [k.file_paths for k in made if k.refactoring_type == "break_cycle"] == [["b.py"]]


def test_a_file_whose_graph_reads_fail_is_judged_every_time(tmp_path: Path, monkeypatch) -> None:
    def reads(ctx, *_args):
        if ctx.file_path == "a.py":
            raise ValueError("odd graph")
        return "before"

    monkeypatch.setattr(engine, "graph_reads", reads)
    released: list[str] = []
    monkeypatch.setattr(
        engine.FileDataflowCache, "release", lambda _self, path: released.append(Path(path).name)
    )
    graph = nx.DiGraph()
    graph.add_node("a.py", node_type="file", language="python")
    report = _judged(tmp_path, graph)
    assert report.usage.graph_reads == {"a.py": "unread", "b.py": "before", "c.py": "before"}
    kinds = {k.refactoring_type: k.file_paths for k in report.neighbour_plans}
    assert kinds["split_file"] == kinds["extract_class"] == ["a.py"]
    # No parse tree stays behind: the edited file's, then the one judged again.
    assert released == ["c.py", "a.py"]


def test_a_file_whose_detector_fails_keeps_its_plans_and_is_judged_again(
    tmp_path: Path, monkeypatch
) -> None:
    def fails(_self, _ctx):
        raise MemoryError

    monkeypatch.setattr(SplitFileDetector, "detect", fails)
    monkeypatch.setattr(engine, "graph_reads", lambda *_args: "now")
    report = _judged(tmp_path, nx.DiGraph([("a.py", "b.py")]))
    assert report.usage.graph_reads == dict.fromkeys(["a.py", "b.py", "c.py"], "unread")
    kinds = {k.refactoring_type: k.file_paths for k in report.neighbour_plans}
    assert kinds["split_file"] == []
