"""The one computation of file import loops.

A loop is a strongly connected group of files. Graph memberships, health's
Break Cycle plans, the wiki and the reports all read it from here, so they name
the same loops. Which edges may close one is :func:`closes_cycle`; why an edge
may not is :mod:`.cohesion`.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from .cohesion import cannot_close_cycle
from .models import FILE_DEPENDENCY_EDGE_TYPES

if TYPE_CHECKING:
    import networkx as nx


def closes_cycle(data: Any) -> bool:
    """True if *data*, an edge's attributes, is a file edge a loop can run through.

    An allowlist of edge types: a new type is no loop until it is added there.
    """
    return data.get("edge_type") in FILE_DEPENDENCY_EDGE_TYPES and not cannot_close_cycle(data)


def cycle_graph(graph: nx.DiGraph) -> nx.DiGraph:
    """The file and external nodes of *graph* with only the edges that close loops.

    A new graph; its edges share no data with *graph* and carry none.
    """
    import networkx as nx  # deferred: importing health must not load it

    out = nx.DiGraph()
    out.add_nodes_from(
        n for n, d in graph.nodes(data=True) if d.get("node_type", "file") in ("file", "external")
    )
    out.add_edges_from(
        (u, v)
        for u, v, d in graph.edges(data=True)
        if u != v and closes_cycle(d) and u in out and v in out
    )
    return out


def file_components(graph: nx.DiGraph) -> list[frozenset[str]]:
    """Every strongly connected group of files, single files included.

    Largest first, then by first member: NetworkX yields them in node insertion
    order, which varies between runs, and callers number loops by position.
    """
    import networkx as nx

    return sorted(
        map(frozenset, nx.strongly_connected_components(cycle_graph(graph))),
        key=lambda files: (-len(files), min(files)),
    )


def file_cycles(graph: nx.DiGraph) -> list[tuple[str, ...]]:
    """The loops alone, each as its sorted files, in :func:`file_components` order."""
    return [tuple(sorted(files)) for files in file_components(graph) if len(files) > 1]


def cycle_edges(graph: nx.DiGraph, members: Iterable[str]) -> list[tuple[str, str]]:
    """The edges that hold the loop *members* together, sorted.

    Walks only the members' own edges: this runs once per loop, on the full graph.
    """
    inside = set(members)
    return sorted(
        (u, v)
        for u in inside
        if u in graph
        for _, v, data in graph.out_edges(u, data=True)
        if v != u and v in inside and closes_cycle(data)
    )
