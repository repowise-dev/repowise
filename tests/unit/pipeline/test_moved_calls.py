"""Which unedited functions an update judges again because their calls go elsewhere now."""

from __future__ import annotations

from itertools import pairwise
from types import SimpleNamespace

import networkx as nx
import pytest

from repowise.core.analysis.execution_graph import ExecutionGraphIndex
from repowise.core.pipeline.incremental.analysis import _callers_of_moved_calls
from repowise.core.pipeline.incremental.changes import (
    NO_SNAPSHOT,
    REPAIR,
    SHORT_GRAPH,
    GraphDelta,
    MovedEdge,
    Unknown,
)

_CALL = {"edge_type": "calls", "call_lines": [4]}


def _moved(source: str, before: dict | None, after: dict | None) -> MovedEdge:
    return MovedEdge(f"{source}::run", "net.py::send", before, after, source, "net.py")


def _callers(delta: object) -> set[str] | None:
    return _callers_of_moved_calls(SimpleNamespace(graph_delta=delta), {"edited.py"})


def test_a_call_that_appears_goes_or_moves_lines_names_its_caller() -> None:
    delta = GraphDelta(
        edges=(
            _moved("new.py", None, _CALL),
            _moved("gone.py", _CALL, None),
            _moved("lines.py", _CALL, {**_CALL, "call_lines": [9]}),
            _moved("spawned.py", _CALL, {**_CALL, "spawn_lines": [4]}),
            _moved("edited.py", None, _CALL),
        )
    )
    assert _callers(delta) == {
        f"{path}::run" for path in ("new.py", "gone.py", "lines.py", "spawned.py")
    }


def test_an_edge_no_performance_finding_reads_names_nobody() -> None:
    delta = GraphDelta(
        edges=(
            _moved("a.py", None, {"edge_type": "imports"}),
            _moved("b.py", _CALL, {**_CALL, "confidence": 0.7}),
        )
    )
    assert _callers(delta) == set()


@pytest.mark.parametrize(
    "reason", [NO_SNAPSHOT, REPAIR], ids=["first-update", "after-a-failure"]
)
def test_what_cannot_be_told_judges_every_file(reason) -> None:
    assert _callers(Unknown(reason)) is None


def test_an_update_that_never_knows_judges_nothing_more(monkeypatch) -> None:
    assert _callers(Unknown(SHORT_GRAPH)) == set()
    assert _callers(None) == set()
    monkeypatch.setenv("REPOWISE_INCREMENTAL_GRAPH", "0")
    assert _callers(Unknown(NO_SNAPSHOT)) == set()


def test_the_files_around_a_caller_stop_at_the_given_depth() -> None:
    graph = nx.DiGraph()
    names = ["a.py::a", "b.py::b", "c.py::c", "d.py::d"]
    for name in names:
        graph.add_node(name, node_type="symbol", kind="function", file_path=name.split("::")[0])
    for source, target in pairwise(names):
        graph.add_edge(source, target, edge_type="calls", confidence=1.0, call_lines=[1])
    index = ExecutionGraphIndex(graph)
    assert index.files_around({"c.py::c"}, forward_depth=0, reverse_depth=1) == {"b.py", "c.py"}
    assert index.files_around({"c.py::c"}, forward_depth=1, reverse_depth=0) == {"c.py", "d.py"}
