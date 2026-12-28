"""Reachable-only Brandes state must preserve NetworkX results and source order."""

from __future__ import annotations

import networkx as nx
import pytest
from networkx.algorithms.centrality.betweenness import _single_source_shortest_path_basic

from repowise.core.ingestion.graph import _betweenness as bw
from repowise.core.ingestion.graph import _sampled_betweenness as sb


def _graph(directed: bool) -> nx.Graph:
    graph = nx.DiGraph() if directed else nx.Graph()
    # Multiple equal shortest paths, a cycle, a self-loop, and an isolate.
    graph.add_nodes_from(reversed(list("abcdefgh")))
    graph.add_edges_from([
        ("a", "c"), ("a", "b"), ("c", "d"), ("b", "d"),
        ("d", "e"), ("e", "d"), ("e", "e"), ("f", "g"),
    ])
    return graph


@pytest.mark.parametrize("directed", [True, False])
def test_reachable_state_matches_networkx(directed):
    graph = _graph(directed)
    for source in graph:
        stack, predecessors, paths = bw._reachable_shortest_paths(graph, source)
        expected, pred, sigma, _ = _single_source_shortest_path_basic(graph, source)
        assert stack == expected
        assert predecessors == {node: pred[node] for node in expected}
        assert paths == {node: sigma[node] for node in expected}


def test_traversal_does_not_iterate_the_whole_graph(monkeypatch):
    graph = nx.DiGraph([(0, 1), (1, 2), (3, 2)])
    graph.add_nodes_from(range(4, 1000))

    def fail(_graph):
        pytest.fail("a source traversal must not iterate the entire graph")

    monkeypatch.setattr(nx.DiGraph, "__iter__", fail)
    stack, predecessors, paths = bw._reachable_shortest_paths(graph, 0)
    assert stack == [0, 1, 2]
    assert set(predecessors) == set(paths) == {0, 1, 2}


@pytest.mark.parametrize("directed", [True, False])
@pytest.mark.parametrize("normalized", [True, False])
@pytest.mark.parametrize("pool", [True, False])
def test_exact_centrality_matches_networkx(directed, normalized, pool, monkeypatch):
    graph = _graph(directed)
    expected = nx.betweenness_centrality(graph, normalized=normalized)
    monkeypatch.setattr(bw, "_PARALLEL_COST_THRESHOLD", 0)
    if pool:
        def fail(*_args, **_kwargs):
            pytest.fail("the process pool unexpectedly fell back")

        monkeypatch.setattr(bw, "_sequential_betweenness", fail)
    actual = bw.betweenness_centrality_fast(
        graph, normalized=normalized, max_workers=2 if pool else 1,
    )
    if pool:
        # Pooled exact sums per-chunk partials, so float association differs
        # from sequential NetworkX. Sequential and sampled stay bit-identical.
        assert actual == pytest.approx(expected, abs=1e-15, rel=1e-15)
    else:
        assert actual == expected


@pytest.mark.parametrize("directed", [True, False])
@pytest.mark.parametrize("pool", [True, False])
def test_sampled_centrality_matches_networkx(directed, pool, monkeypatch):
    graph = _graph(directed)
    ordered = nx.DiGraph() if directed else nx.Graph()
    ordered.add_nodes_from(sorted(graph))
    ordered.add_edges_from(graph.edges())
    expected = nx.betweenness_centrality(ordered, k=4, seed=42)
    monkeypatch.setattr(bw, "_PARALLEL_COST_THRESHOLD", 0)
    if pool:
        if not sb._rescale_supports_sampling():
            pytest.skip("this NetworkX version uses the native sampled fallback")

        def fail(*_args, **_kwargs):
            pytest.fail("the process pool unexpectedly fell back")

        monkeypatch.setattr(sb, "_sequential", fail)
    actual = sb.sampled_betweenness_centrality(graph, k=4, seed=42, max_workers=2 if pool else 1)
    assert list(actual) == list(expected)
    assert actual == expected


def test_sampled_legacy_rescale_uses_native_fallback(monkeypatch):
    graph = _graph(True)
    ordered = nx.DiGraph()
    ordered.add_nodes_from(sorted(graph))
    ordered.add_edges_from(graph.edges())
    expected = nx.betweenness_centrality(ordered, k=4, seed=42)
    monkeypatch.setattr(sb, "_rescale_supports_sampling", lambda: False)

    def fail(*_args):
        pytest.fail("legacy sampled normalization must stay with NetworkX")

    monkeypatch.setattr(bw, "_accumulate_sources", fail)
    assert sb.sampled_betweenness_centrality(graph, k=4, seed=42, max_workers=1) == expected
