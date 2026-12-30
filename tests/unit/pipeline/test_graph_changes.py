"""What an update moved in the graph: the comparison, and when it cannot be told."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import networkx as nx
import pytest

from repowise.core.ingestion.graph._resolvers import _with_line
from repowise.core.pipeline.incremental.changes import (
    FAILED,
    NO_SNAPSHOT,
    REPAIR,
    SHORT_GRAPH,
    GraphDelta,
    Unknown,
    compare_graphs,
)
from repowise.core.pipeline.incremental.graph import _graph_delta


def _graph() -> nx.DiGraph:
    graph = nx.DiGraph()
    for path in ("a.py", "b.py"):
        graph.add_node(path, node_type="file")
        graph.add_node(f"{path}::f", node_type="symbol", file_path=path, start_line=1)
    graph.add_edge("a.py", "b.py", edge_type="imports", imported_names=["f"])
    graph.add_edge("a.py::f", "b.py::f", edge_type="calls", call_lines=[2])
    graph.add_edge("b.py", "a.py", edge_type="co_changes", weight=1.0)
    return graph


def _snapshot(graph: nx.DiGraph) -> dict[str, list]:
    return {
        "nodes": [(n, dict(d)) for n, d in graph.nodes(data=True)],
        "edges": [(u, v, dict(d)) for u, v, d in graph.edges(data=True)],
    }


def test_an_equal_graph_moved_nothing_whatever_its_co_changes() -> None:
    graph = _graph()
    before = _snapshot(graph)
    graph.remove_edge("b.py", "a.py")
    assert compare_graphs(graph, before) == GraphDelta()


def test_an_edge_names_the_files_of_its_ends_on_the_side_that_has_it() -> None:
    graph = _graph()
    before = _snapshot(graph)
    graph.remove_node("b.py::f")
    graph.add_node("c.py::g", node_type="symbol", file_path="c.py")
    graph.add_edge("a.py::f", "c.py::g", edge_type="calls", call_lines=[2])

    delta = compare_graphs(graph, before)

    assert {(n.node_id, n.before is None, n.after is None) for n in delta.nodes} == {
        ("c.py::g", True, False),
        ("b.py::f", False, True),
    }
    assert {(e.target, e.source_file, e.target_file, e.after is None) for e in delta.edges} == {
        ("c.py::g", "a.py", "c.py", False),
        ("b.py::f", "a.py", "b.py", True),
    }


def test_a_call_that_became_a_scheduled_one_moved() -> None:
    """``await f()`` to ``create_task(f())`` keeps the stored row and changes what runs."""
    graph = _graph()
    before = _snapshot(graph)
    graph.edges["a.py::f", "b.py::f"]["spawn_lines"] = [2]

    (edge,) = compare_graphs(graph, before).edges

    assert "spawn_lines" not in edge.before and edge.after["spawn_lines"] == [2]


def test_an_edge_that_changed_type_is_gone_and_new() -> None:
    graph = _graph()
    before = _snapshot(graph)
    graph.edges["a.py::f", "b.py::f"]["edge_type"] = "references"

    delta = compare_graphs(graph, before)

    assert [(e.before or {}).get("edge_type") for e in delta.edges] == [None, "calls"]
    assert [(e.after or {}).get("edge_type") for e in delta.edges] == ["references", None]


def test_a_call_line_added_to_a_seeded_edge_leaves_the_snapshot_alone() -> None:
    """The graph is seeded with the snapshot's own lists."""
    before = [2, 5]

    assert _with_line(before, 3) == [2, 3, 5]
    assert _with_line(before, 7) == [2, 5, 7]
    assert _with_line(before, 5) == [2, 5]
    assert before == [2, 5]


def _builder(**attrs) -> SimpleNamespace:
    graph = _graph()
    return SimpleNamespace(
        graph=lambda: graph, previous_seed_edges=_snapshot(graph), graph_unmoved=False, **attrs
    )


@pytest.mark.parametrize(
    ("builder", "seeded", "retry", "state", "expected"),
    [
        ({}, True, False, {}, GraphDelta()),
        # A snapshot read only to put rows back failed a check: another parser build's.
        ({}, False, False, {}, Unknown(NO_SNAPSHOT)),
        ({"synthetic_edges_complete": False}, True, False, {}, Unknown(SHORT_GRAPH)),
        ({}, True, True, {}, Unknown(REPAIR)),
        ({}, True, False, {"pending_repair": {"from_commit": "a" * 40}}, Unknown(REPAIR)),
    ],
)
def test_what_moved_is_unknown_when_the_store_may_hold_another_graph(
    tmp_path: Path, builder, seeded, retry, state, expected
) -> None:
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / "state.json").write_text(json.dumps(state), encoding="utf-8")

    delta = _graph_delta(tmp_path, _builder(**builder), [], seeded=seeded, retry_prune=retry, log=print)

    assert delta == expected


def test_a_comparison_that_fails_leaves_what_moved_unknown(tmp_path: Path) -> None:
    builder = _builder()
    builder.previous_seed_edges["edges"].append("no edge")

    delta = _graph_delta(tmp_path, builder, [], seeded=True, retry_prune=False, log=print)

    assert delta == Unknown(FAILED)
