"""What an update moved in the graph, against the graph the store holds.

Compared once, at the end of the rebuild, and kept on the builder as ``graph_delta``.
A reader that skips work for what did not move reads it there, and does its full pass
when it is :class:`Unknown`.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any, NamedTuple

from repowise.core.ingestion.models import NON_CODE_EDGE_TYPES, TEMPORAL_EDGE_TYPES
from repowise.core.ingestion.symbol_identity import file_of_symbol

NO_SNAPSHOT = "no graph snapshot of the store"
SHORT_GRAPH = "the graph is short of a file or a pass"
REPAIR = "the update repairs an earlier one"
FAILED = "the graph comparison failed"


#: A link between two files: ``(source, target, edge type, hint)``.
FileLink = tuple[str, str, str, str | None]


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


#: Where things stand in a file. An edit of a body moves these and nothing else.
_PLACES = frozenset({"start_line", "end_line", "docstring", "local_refs", "call_lines"})


def only_places_moved(delta: GraphDelta) -> bool:
    """Whether *delta* holds the same nodes and edges, saying the same but for ``_PLACES``."""

    def rest(attrs: Mapping[str, Any]) -> dict[str, Any]:
        return {name: value for name, value in attrs.items() if name not in _PLACES}

    return all(
        moved.before is not None and moved.after is not None and rest(moved.before) == rest(moved.after)
        for moved in (*delta.nodes, *delta.edges)
    )


def files_with_moved_links(delta: GraphDelta) -> set[str]:
    """Both files of every edge between two files that *delta* added, dropped or rewrote.

    With the files whose own node moved: a manifest or a test setting can make a file
    an entry point or a test without touching it. A call that only moved to another
    line links the same two files and is left out, and so is a document's mention.
    """
    files = {
        node.node_id
        for node in delta.nodes
        if owner_file(node.node_id, node.after or node.before) == node.node_id
    }
    for edge in delta.edges:
        if (edge.after or edge.before or {}).get("edge_type") in NON_CODE_EDGE_TYPES:
            continue
        between_files = (edge.source, edge.target) == (edge.source_file, edge.target_file)
        if edge.source_file != edge.target_file and (
            between_files or edge.before is None or edge.after is None
        ):
            files |= {edge.source_file, edge.target_file}
    return files


def files_with_unstored_links(
    graph: Any, stored: Collection[FileLink]
) -> set[str]:
    """The links between files alone, against the store's, for a run whose delta is unknown."""
    current = {
        (u, v, edge_type, attrs.get("hint_source"))
        for u, v, attrs in graph.edges(data=True)
        if (edge_type := attrs.get("edge_type", "imports")) not in NON_CODE_EDGE_TYPES
        and "::" not in u
        and "::" not in v
    }
    return {path for u, v, *_ in current.symmetric_difference(stored) for path in (u, v)}


def moved_counts(delta: GraphDelta | Unknown) -> dict[str, int | str]:
    """*delta* for the run's record: how much moved, or why that is unknown."""
    if isinstance(delta, Unknown):
        return {"unknown": delta.reason}
    return {"nodes": len(delta.nodes), "edges": len(delta.edges)}
