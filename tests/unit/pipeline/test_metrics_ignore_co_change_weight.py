"""Every graph metric and node row comes out equal under other co-change weights.

An update replays the stored metrics when only those weights moved
(``graph_seed._match_snapshot``), so a metric that starts to read one must fail
here first.
"""

from __future__ import annotations

from pathlib import Path

import networkx as nx
import pytest

from repowise.core.ingestion.graph import GraphBuilder, _metrics
from repowise.core.ingestion.graph._pagerank import pagerank
from repowise.core.pipeline.persist import persist_graph_nodes

# Enough files and symbols that a sampled betweenness (500 sources) leaves some out.
_CLUSTERS, _FILES = 6, 90


def _graph(weight_of) -> nx.DiGraph:
    """Import clusters with calls, a cycle and heritage, joined by co-change edges."""
    graph = nx.DiGraph()
    files = [[f"pkg{c}/m{i}.py" for i in range(_FILES)] for c in range(_CLUSTERS)]
    for cluster in files:
        for path in cluster:
            graph.add_node(path, node_type="file", language="python", symbol_count=2)
            for name, kind in (("run", "function"), ("Base", "class")):
                symbol = f"{path}::{name}"
                graph.add_node(
                    symbol,
                    node_type="symbol",
                    kind=kind,
                    name=name,
                    qualified_name=name,
                    file_path=path,
                    language="python",
                    visibility="public",
                    start_line=1,
                    end_line=9,
                )
                graph.add_edge(path, symbol, edge_type="defines")
        for i, path in enumerate(cluster[1:], start=1):
            graph.add_edge(cluster[0], path, edge_type="imports", imported_names=["run"])
            for caller in (cluster[i - 1], cluster[i // 2]):
                graph.add_edge(f"{caller}::run", f"{path}::run", edge_type="calls", confidence=1.0)
            graph.add_edge(f"{path}::Base", f"{cluster[0]}::Base", edge_type="extends")
        graph.add_edge(cluster[1], cluster[0], edge_type="imports", imported_names=["Base"])
    # Tests are placed beside the production partition, by a pass of its own.
    for c, cluster in enumerate(files):
        test = f"tests/test_pkg{c}.py"
        graph.add_node(test, node_type="file", language="python", symbol_count=0, is_test=True)
        graph.add_edge(test, cluster[2], edge_type="imports", imported_names=["run"])
    pairs = [
        pair
        for c in range(_CLUSTERS)
        for other in range(_CLUSTERS)
        if other != c
        # Placement reads a test's links in both directions.
        for pair in (
            (f"tests/test_pkg{c}.py", files[other][3]),
            (files[other][4], f"tests/test_pkg{c}.py"),
        )
    ]
    pairs += [
        (files[c][i], files[(c + step) % _CLUSTERS][(i * 2) % _FILES])
        for c in range(_CLUSTERS)
        for i in range(_FILES)
        for step in (1, 2)
    ]
    for number, pair in enumerate(pairs):
        graph.add_edge(*pair, edge_type="co_changes", weight=weight_of(number), imported_names=[])
    return graph


async def _metrics_and_rows(root: Path, graph: nx.DiGraph, monkeypatch) -> tuple[dict, dict]:
    root.mkdir()
    builder = GraphBuilder(root)
    builder._graph = graph
    builder._built = True
    await builder.compute_metrics_parallel()
    rows: dict[str, object] = {}

    def record(name: str):
        async def write(_session, _repo_id, value):
            rows[name] = value

        return write

    for name in (
        "batch_upsert_graph_nodes",
        "batch_upsert_graph_metrics",
        "batch_upsert_graph_node_membership",
    ):
        monkeypatch.setattr(f"repowise.core.persistence.{name}", record(name))
    await persist_graph_nodes(None, "repo", builder)
    assert builder.graph_nodes_written is True
    memo = builder.metric_memo()
    assert memo is not None
    return memo, rows


@pytest.mark.parametrize("large", [False, True], ids=["exact", "sampled"])
async def test_every_metric_and_node_row_is_equal_under_other_co_change_weights(
    tmp_path: Path, monkeypatch, large: bool
) -> None:
    if large:
        monkeypatch.setattr(_metrics, "_LARGE_REPO_THRESHOLD", 5)
    light = _graph(lambda number: 0.0001)
    heavy = _graph(lambda number: 1000.0 * (number + 1))
    # The weights are far enough apart for a metric that read them to show it.
    assert pagerank(light) != pagerank(heavy)

    memo, rows = await _metrics_and_rows(tmp_path / "light", light, monkeypatch)
    other_memo, other_rows = await _metrics_and_rows(tmp_path / "heavy", heavy, monkeypatch)

    assert len(rows) == 3
    assert memo["_execution_flow_cache"].flows
    assert len(set(memo["_community_cache"].values())) > 1
    assert other_memo == memo
    assert other_rows == rows
