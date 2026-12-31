"""What an update moved in the graph, against the graph the store holds.

Compared once, at the end of the rebuild, and kept on the builder as ``graph_delta``.
A reader that skips work for what did not move reads it there, and does its full pass
when it is :class:`Unknown`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, NamedTuple

from repowise.core.ingestion.models import TEMPORAL_EDGE_TYPES
from repowise.core.ingestion.symbol_identity import file_of_symbol

NO_SNAPSHOT = "no graph snapshot of the store"
SHORT_GRAPH = "the graph is short of a file or a pass"
REPAIR = "the update repairs an earlier one"
FAILED = "the graph comparison failed"


class MovedNode(NamedTuple):
    """A node with its attributes on each side; ``None`` where it does not exist."""

    node_id: str
    before: Mapping[str, Any] | None
    after: Mapping[str, Any] | None


class MovedEdge(NamedTuple):
    """An edge with its attributes on each side; ``None`` where it does not exist.

    An edge is its two ends and its type, so one that changed type is there twice.
    Any attribute counts: some are no column of ``graph_edges`` and still decide an
    answer, such as ``spawn_lines``.
    """

    source: str
    target: str
    before: Mapping[str, Any] | None
    after: Mapping[str, Any] | None
    source_file: str
    target_file: str


@dataclass(frozen=True)
class GraphDelta:
    """Every node and edge that moved. Co-change pairs are left out: they have their own sync."""

    nodes: tuple[MovedNode, ...] = ()
    edges: tuple[MovedEdge, ...] = ()


@dataclass(frozen=True)
class Unknown:
    """What moved cannot be told; *reason* is one of this module's fixed phrases."""

    reason: str


def owner_file(node_id: str, attrs: Mapping[str, Any] | None) -> str:
    """The file a node belongs to: a file node is its own."""
    if attrs is None:
        return file_of_symbol(node_id)
    if attrs.get("node_type", "file") == "file":
        return node_id
    return attrs.get("file_path") or file_of_symbol(node_id)


def compare_graphs(graph: Any, previous: Mapping[str, list]) -> GraphDelta:
    """What *graph* moved against the snapshot *previous*."""
    old_nodes = dict(previous["nodes"])
    new_nodes = graph.nodes
    # Whole-dict equality: most are equal, and it runs in C.
    nodes = [
        MovedNode(node_id, old_nodes.get(node_id), attrs)
        for node_id, attrs in new_nodes(data=True)
        if old_nodes.get(node_id) != attrs
    ]
    gone = {node_id: attrs for node_id, attrs in old_nodes.items() if node_id not in new_nodes}
    nodes += [MovedNode(node_id, attrs, None) for node_id, attrs in gone.items()]
    del old_nodes  # as large as the graph, and the edges need only the ones that went

    old_edges = {(u, v, attrs.get("edge_type", "imports")): attrs for u, v, attrs in previous["edges"]}
    edges = []
    for u, v, attrs in graph.edges(data=True):
        edge_type = attrs.get("edge_type", "imports")
        if edge_type in TEMPORAL_EDGE_TYPES:
            continue
        before = old_edges.pop((u, v, edge_type), None)
        if before != attrs:
            files = owner_file(u, new_nodes[u]), owner_file(v, new_nodes[v])
            edges.append(MovedEdge(u, v, before, attrs, *files))
    for (u, v, edge_type), attrs in old_edges.items():
        if edge_type not in TEMPORAL_EDGE_TYPES:
            files = (owner_file(n, gone.get(n) or new_nodes.get(n)) for n in (u, v))
            edges.append(MovedEdge(u, v, attrs, None, *files))
    return GraphDelta(tuple(nodes), tuple(edges))


def moved_counts(delta: GraphDelta | Unknown) -> dict[str, int | str]:
    """*delta* for the run's record: how much moved, or why that is unknown."""
    if isinstance(delta, Unknown):
        return {"unknown": delta.reason}
    return {"nodes": len(delta.nodes), "edges": len(delta.edges)}
