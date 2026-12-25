"""Repo-level graph signals shared by the graph-native detectors.

Move Method and Break Cycle reason over the symbol/file graph rather than a
single file, but the detector contract is per-file. To keep that contract
intact — and avoid each detector re-deriving global structure on every file —
the health engine precomputes the few repo-wide signals here ONCE before the
per-file pass and threads the per-file slice into ``RefactoringContext``.

All functions are pure and deterministic: the same graph yields the same
output, with stable (sorted) ordering, and degrade to empty on a missing
graph rather than raising.
"""

from __future__ import annotations

from typing import Any

from repowise.core.ingestion.symbol_identity import file_of_symbol

from ....ingestion.cycles import file_cycles


def build_file_scc_index(graph: Any) -> dict[str, tuple[str, ...]]:
    """Map each file in an import loop to the loop's sorted files.

    Files in no loop, the overwhelming majority, are absent.
    """
    if graph is None:
        return {}
    return {path: members for members in file_cycles(graph) for path in members}


def build_split_partial_types(graph: Any) -> dict[str, frozenset[str]] | None:
    """Each file's ``partial`` type names that have parts in other files.

    Read from the names the .NET linker records on the graph, and from the
    ``partial_class`` edges that link a partial type's files (a graph seeded
    from an older snapshot holds only those). Both ends count: the linker
    skips a direction that already had an edge. ``None`` when nothing says
    which types are split: a graph built without the .NET index, such as a
    pass over a change's files alone.
    """
    if graph is None:
        return None
    recorded = graph.graph.get("split_partial_types")
    out: dict[str, set[str]] = {path: set(names) for path, names in (recorded or {}).items()}
    for u, v, data in graph.edges(data=True):
        if data.get("hint_source") == "partial_class":
            names = data.get("imported_names") or ()
            out.setdefault(u, set()).update(names)
            out.setdefault(v, set()).update(names)
    if recorded is None and not out:
        return None
    return {path: frozenset(names) for path, names in out.items()}


def build_methods_by_file(graph: Any) -> dict[str, tuple[str, ...]]:
    """Methods defined in each file, precomputed in one graph sweep.

    Mirrors ``MoveMethodDetector._methods_in_file`` for every file at once:
    a file's ``defines``-edge methods are authoritative; a file with none
    falls back to the ``file::``-prefix scan over symbol nodes. Doing both
    in one pass here replaces a per-file full-node scan that dominated the
    health evaluate loop on large repos. Files with no methods are absent.
    """
    if graph is None:
        return {}
    edge_map: dict[str, set[str]] = {}
    prefix_map: dict[str, set[str]] = {}
    for node_id, data in graph.nodes(data=True):
        if (
            data.get("node_type") == "symbol"
            and data.get("kind") == "method"
            and "::" in node_id
        ):
            prefix_map.setdefault(file_of_symbol(node_id), set()).add(node_id)
    for u, v, data in graph.edges(data=True):
        if data.get("edge_type") != "defines":
            continue
        node = graph.nodes[v] if v in graph else None
        if node is not None and node.get("kind") == "method":
            edge_map.setdefault(u, set()).add(v)
    out: dict[str, tuple[str, ...]] = {}
    for file_path in set(edge_map) | set(prefix_map):
        methods = edge_map.get(file_path) or prefix_map.get(file_path) or set()
        if methods:
            out[file_path] = tuple(sorted(methods))
    return out


def defined_symbols(graph: Any, file_path: str) -> list[tuple[str, dict[str, Any]]]:
    """``(id, node)`` for each declaration *file_path* defines (``defines``
    edges), the synthetic module symbol left out, with a whole line span.
    Empty when the graph has no node for the file."""
    if graph is None or file_path not in graph:
        return []
    out = []
    for _u, target, data in graph.out_edges(file_path, data=True):
        if data.get("edge_type") != "defines":
            continue
        node = graph.nodes[target]
        if node.get("node_type") != "symbol" or node.get("kind") == "module":
            continue
        start, end = node.get("start_line"), node.get("end_line")
        if isinstance(start, int) and isinstance(end, int) and end >= start:
            out.append((target, node))
    return out
