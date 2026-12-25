"""The one computation of file import loops.

A loop is a strongly connected group of files. Graph memberships, health's
Break Cycle plans, the wiki and the reports all read it from here, so they name
the same loops. Which edges may close one is :func:`closes_cycle`; why an edge
may not is :mod:`.cohesion`. Only files that ship take part, chosen before the
grouping: a test or a generated file neither makes a loop nor hides one.
"""

from __future__ import annotations

from collections.abc import Iterable
from itertools import chain, pairwise
from typing import TYPE_CHECKING, Any

from ..code_origin import path_origin
from .cohesion import cannot_close_cycle
from .languages.registry import REGISTRY
from .models import CYCLE_EDGE_TYPES

if TYPE_CHECKING:
    import networkx as nx


def closes_cycle(data: Any) -> bool:
    """True if *data*, an edge's attributes, is a file edge a loop can run through."""
    return data.get("edge_type") in CYCLE_EDGE_TYPES and not cannot_close_cycle(data)


def _takes_part(path: str, data: Any) -> bool:
    """True if the file *path* ships and a loop through it would mean something."""
    spec = REGISTRY.get(data.get("language") or "")
    if spec is not None and spec.file_loops_ordinary:
        return False
    return path_origin(path, is_test=data.get("is_test")) == "production"


def cycle_graph(graph: nx.DiGraph) -> nx.DiGraph:
    """The file and external nodes of *graph* with only the edges that close loops.

    A file that takes no part (:func:`_takes_part`) keeps its node and no edge.

    A new graph; its edges share no data with *graph* and carry none.
    """
    import networkx as nx  # deferred: importing health must not load it

    out = nx.DiGraph()
    out.add_nodes_from(
        n for n, d in graph.nodes(data=True) if d.get("node_type", "file") in ("file", "external")
    )
    # Origins are read only for files on a candidate edge: most nodes are symbols.
    edges = [
        (u, v)
        for u, v, d in graph.edges(data=True)
        if u != v and closes_cycle(d) and u in out and v in out
    ]
    part = {n: _takes_part(n, graph.nodes[n]) for n in dict.fromkeys(chain.from_iterable(edges))}
    out.add_edges_from((u, v) for u, v in edges if part[u] and part[v])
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


def _folder(path: str) -> tuple[str, ...]:
    """The folder *path* sits in, without the source set a JVM build splits it over.

    ``src/main/java/com/x`` and ``src/main/kotlin/com/x`` hold one package.
    """
    from .resolvers.jvm_gradle import source_set_dir

    path = path.replace("\\", "/")
    root = source_set_dir(path)
    if root is None:
        return tuple(path.split("/")[:-1])
    module, package = root.split("/")[:-3], path[len(root) :].split("/")[1:-1]
    return (*module, *package)


def between_folders(files: Iterable[str]) -> bool:
    """True if two of the loop's *files* sit in folders where neither contains the other.

    Otherwise the loop stays inside one folder, or a folder and its sub-folder.
    """
    folders = sorted({_folder(f) for f in files}, key=len)
    return any(b[: len(a)] != a for a, b in pairwise(folders))
