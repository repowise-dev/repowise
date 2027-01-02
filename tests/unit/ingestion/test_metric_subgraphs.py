"""The metric subgraphs and their signature equal the plain NetworkX construction.

PageRank sums, flow ties and sampled betweenness follow node and neighbour
order, so the order is part of the result, not only the sets.
"""

from __future__ import annotations

import hashlib
import random

import networkx as nx
import pytest

from repowise.core.analysis.execution_flows import (
    _tracer_code_fingerprint,
    execution_flow_signature,
    is_excluded_node,
)
from repowise.core.analysis.execution_graph import (
    EXECUTION_EDGE_TYPES,
    is_walkable_execution_edge,
)
from repowise.core.ingestion.graph._centrality_cache import subgraph_signature
from repowise.core.ingestion.graph._pagerank import pagerank
from repowise.core.ingestion.graph.builder import GraphBuilder
from repowise.core.ingestion.models import NON_CODE_EDGE_TYPES, SYMBOL_USE_EDGE_TYPES

_EDGE_TYPES = sorted(NON_CODE_EDGE_TYPES | SYMBOL_USE_EDGE_TYPES | {"imports", "defines"})


def _random_graph(seed: int, files: int, symbols: int) -> nx.DiGraph:
    rng = random.Random(seed)
    g = nx.DiGraph()
    nodes = []
    for i in range(files + symbols):
        kind = "symbol" if i >= files else rng.choice(["file", "file", "external", None])
        attrs = {"is_test": rng.random() < 0.3}
        if kind:
            attrs["node_type"] = kind
        nodes.append(f"src/é{i}.py" if kind != "symbol" else f"src/m.py::f{i}")
        g.add_node(nodes[-1], **attrs)
    rng.shuffle(nodes)
    for _ in range(6 * len(nodes)):
        u, v = rng.choice(nodes), rng.choice(nodes)
        g.add_edge(u, v, edge_type=rng.choice(_EDGE_TYPES))
    return g


def _copied(g: nx.DiGraph, nodes: list[str], keep) -> nx.DiGraph:
    sub = g.subgraph(nodes).copy()
    sub.remove_edges_from([(u, v) for u, v, d in sub.edges(data=True) if not keep(u, v, d)])
    return sub


def _signature(g: nx.Graph) -> str:
    h = hashlib.sha256()
    for node in sorted(g.nodes()):
        h.update(node.encode() + b"\x00")
    h.update(b"\x01")
    for u, v in sorted(g.edges()):
        h.update(u.encode() + b"\x00" + v.encode() + b"\x00")
    return h.hexdigest()


def _assert_same(built: nx.DiGraph, expected: nx.DiGraph) -> None:
    assert list(built.nodes(data=True)) == list(expected.nodes(data=True))
    for side in ("succ", "pred"):
        ours, theirs = getattr(built, side), getattr(expected, side)
        assert [(n, list(ours[n].items())) for n in built] == [
            (n, list(theirs[n].items())) for n in expected
        ]
    assert built.number_of_edges() == expected.number_of_edges()
    assert subgraph_signature(built) == _signature(expected)
    assert pagerank(built) == pagerank(expected)


# Few files against many symbols and the reverse: NetworkX orders a subgraph
# holding under half the graph differently.
@pytest.mark.parametrize(("files", "symbols"), [(12, 90), (90, 12), (40, 40)])
@pytest.mark.parametrize("seed", range(5))
def test_subgraphs_match_the_copying_construction(seed: int, files: int, symbols: int) -> None:
    g = _random_graph(seed, files, symbols)
    builder = GraphBuilder()
    builder._graph, builder._built = g, True

    file_nodes = [
        n for n, d in g.nodes(data=True) if d.get("node_type", "file") in ("file", "external")
    ]
    files_expected = _copied(
        g, file_nodes, lambda u, v, d: u != v and d["edge_type"] not in NON_CODE_EDGE_TYPES
    )
    _assert_same(builder.file_subgraph(), files_expected)

    symbol_nodes = [n for n, d in g.nodes(data=True) if d.get("node_type") == "symbol"]
    symbols_expected = _copied(
        g, symbol_nodes, lambda _u, _v, d: d["edge_type"] in SYMBOL_USE_EDGE_TYPES
    )
    _assert_same(builder.symbol_subgraph(), symbols_expected)

    tests = {n for n, d in g.nodes(data=True) if d["is_test"]}
    centrality_expected = nx.restricted_view(
        files_expected, [], [(u, v) for u, v in files_expected.edges() if u in tests and v in tests]
    )
    _assert_same(builder.centrality_subgraph(), centrality_expected)


def _flow_signature(g: nx.DiGraph, communities: dict[str, int]) -> str:
    h = hashlib.sha256(_tracer_code_fingerprint())
    for node_id, d in g.nodes(data=True):
        row = (
            node_id,
            d.get("node_type"),
            d.get("kind"),
            d.get("file_path"),
            d.get("visibility"),
            d.get("name"),
            bool(d.get("is_entry_point")),
            is_excluded_node(g, node_id),
            communities.get(node_id),
        )
        h.update(repr(row).encode())
    h.update(b"\x01")
    for u, v, d in g.edges(data=True):
        edge_type = d.get("edge_type")
        if edge_type in EXECUTION_EDGE_TYPES:
            origin = d.get("resolution_origin")
            walkable = is_walkable_execution_edge(edge_type, origin, d.get("confidence"))
            row = (u, v, edge_type, walkable, None if walkable else origin or "unlabelled")
            h.update(repr(row).encode())
    return h.hexdigest()


def test_flow_signature_reads_the_same_rows() -> None:
    g = nx.DiGraph()
    g.add_node("src/app.py", node_type="file", is_test=False)
    g.add_node("src/check.py", node_type="file", is_test=True)
    g.add_node("external:os", node_type="external")
    g.add_node("unresolved_call")
    for path in ("src/app.py", "src/check.py", "examples/demo.py"):
        g.add_node(f"{path}::run", node_type="symbol", file_path=path, name="run", kind="function")
    g.add_node("src/app.py::other", node_type="symbol", name="other")
    nodes = list(g)
    rng = random.Random(1)
    for _ in range(40):
        g.add_edge(
            rng.choice(nodes),
            rng.choice(nodes),
            edge_type=rng.choice([*sorted(EXECUTION_EDGE_TYPES), "imports"]),
            confidence=rng.choice([0.2, 0.9]),
        )
    communities = {n: i % 3 for i, n in enumerate(nodes[:5])}
    assert execution_flow_signature(g, communities) == _flow_signature(g, communities)
