"""Scoped (patch) build support for :class:`GraphBuilder`.

A full ``build()`` re-resolves every file's imports, calls and heritage, which
is the repo-proportional cost of every update. When an edit left a file's
cross-file surface unchanged, nothing outside that file can resolve differently,
so the graph can start from the last fully resolved snapshot and re-resolve only
the edited files. Global passes still run and can add or merge their edge types.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any, Protocol

from repowise.core.ids import UNREAD_USES_ATTR

from ..models import CONTAINMENT_EDGE_TYPES
from ..open_calls import OPEN_CALLS_ATTR, unread
from ..symbol_identity import module_symbol_id
from ._passes import CO_CHANGES, LATE_IMPORT_HINTS, BuildMode, Reach, pass_of

# Stamped on nodes by passes every build runs over every file (warmups,
# always-run detection, C/C++ declaration pairing), so a seeded value could
# only be stale.
_REBUILT_NODE_ATTRS = frozenset(
    {
        "package_export",
        "always_run_reason",
        "defined_by",
        "build_listed",
        "cpp_header_only_targets",
        UNREAD_USES_ATTR,
    }
)
# Stamped on a re-resolved file's own nodes by the type-reference pass, which
# adds to whatever is there, and by the call pass.
_SCOPE_REBUILT_NODE_ATTRS = frozenset(
    {"local_type_uses", OPEN_CALLS_ATTR}
)
_RESCOPED_NODE_ATTRS = _REBUILT_NODE_ATTRS | _SCOPE_REBUILT_NODE_ATTRS


def _seed_nodes(
    graph: Any, nodes: Any, drop: set[str], rescoped: set[str]
) -> set[str]:
    """Merge the snapshot's nodes into *graph*; return the ids left out.

    Left out: nodes of deleted files, and nodes of a re-resolved file that its
    current parse no longer declares.
    """
    dropped: set[str] = set()
    for node_id, attrs in nodes:
        owner = attrs.get("file_path")
        gone = node_id in drop or owner in drop
        if gone or (node_id not in graph and owner in rescoped):
            dropped.add(node_id)
        elif node_id not in graph:
            # A file here has no parse this time, so its calls were not read.
            graph.add_node(node_id, **unread(attrs))
        else:
            _fill_node_attrs(graph.nodes[node_id], attrs, node_id in rescoped or owner in rescoped)
    return dropped


def _fill_node_attrs(node: dict[str, Any], attrs: dict[str, Any], rescoped: bool) -> None:
    """Fill the attributes the parse does not set and this build will not stamp again."""
    rebuilt = _RESCOPED_NODE_ATTRS if rescoped else _REBUILT_NODE_ATTRS
    for key, value in attrs.items():
        if key not in node and key not in rebuilt:
            node[key] = value


# The only edge types :func:`is_import_target_edge` can accept.
IMPORT_TARGET_EDGE_TYPES = frozenset({"imports", "type_use"})


def is_import_target_edge(data: dict[str, Any]) -> bool:
    """Whether an edge stands in a file's import targets, as resolution reads them."""
    edge_type = data.get("edge_type")
    if edge_type not in IMPORT_TARGET_EDGE_TYPES:
        return False
    if edge_type == "imports":
        return data.get("hint_source") not in LATE_IMPORT_HINTS
    return edge_type == "type_use" and not data.get("no_scope_widening")


def _parse_owns_edge(graph: Any, source: str, attrs: dict[str, Any], rescoped: set[str]) -> bool:
    """Whether *source* is in a re-parsed file and the edge is a containment edge.

    ``add_file`` has already drawn these edges from the current parse, and the
    seed can hold ones the parse no longer draws: ``has_method`` needs the class
    node to exist when the method is added, so a Go method moved above its type
    loses the edge.
    """
    if attrs.get("edge_type") not in CONTAINMENT_EDGE_TYPES:
        return False
    owner = graph.nodes[source].get("file_path", source) if source in graph else source
    return owner in rescoped


class _ScopedGraphHost(Protocol):
    _graph: Any
    _parsed_files: dict[str, Any]
    _implicit_imports: dict[str, list[Any]]
    import_resolutions: dict[str, list[tuple[str, ...]]]
    _stashed_co_changes: list[tuple[str, str, dict[str, Any]]]
    _seeded_pairings: dict[str, str] | None


class ScopedBuildMixin:
    """Seed a graph with a full snapshot and resolve only files in scope."""

    def _scoped_items(
        self: _ScopedGraphHost, scope: frozenset[str] | None
    ) -> list[tuple[str, Any]]:
        """``(path, parsed)`` pairs to resolve, in insertion order like a full build."""
        parsed_files = self._parsed_files
        if scope is None:
            return list(parsed_files.items())
        return [(p, pf) for p, pf in parsed_files.items() if p in scope]

    def seed_graph_snapshot(
        self: _ScopedGraphHost,
        snapshot: dict[str, Any],
        drop_paths: Collection[str] = (),
        scope: Collection[str] = (),
    ) -> int:
        """Seed the exact last-built graph; return its edge count.

        Current parse results own the file/symbol attributes. Snapshot values
        fill only attributes the parser does not provide and this build will
        not stamp again, while all edge attributes (including non-column
        resolver facts) are restored exactly. Nodes of the deleted files in
        *drop_paths*, symbols the files in *scope* no longer declare, and the
        edges of both are skipped, as are the containment edges of files in
        *scope*, which their current parse drew.
        """
        graph = self._graph
        rescoped = set(scope)
        nodes = list(snapshot.get("nodes", ()))
        # A dropped file can take a paired definition with it, so its patch pairs afresh.
        self._seeded_pairings = None if drop_paths else {
            node: attrs["defined_by"] for node, attrs in nodes if "defined_by" in attrs
        }
        dropped = _seed_nodes(graph, nodes, set(drop_paths), rescoped)
        added = 0
        # ``add_edge`` without its checks and argument passing: this runs for every edge.
        succ, pred = graph._succ, graph._pred
        for source, target, attrs in snapshot.get("edges", ()):
            if source in dropped or target in dropped:
                continue
            if _parse_owns_edge(graph, source, attrs, rescoped):
                continue
            if source not in graph:
                graph.add_node(source, language="external", symbol_count=0, has_error=False)
            if target not in graph:
                graph.add_node(target, language="external", symbol_count=0, has_error=False)
            if (held := succ[source].get(target)) is None:
                succ[source][target] = pred[target][source] = dict(attrs)
            else:
                held.update(attrs)
            added += 1
        return added

    def _scope_owned_nodes(self: _ScopedGraphHost, scope: frozenset[str]) -> set[str]:
        """Node ids whose outgoing resolution belongs to one of the changed files."""
        owned: set[str] = set()
        for path in scope:
            parsed = self._parsed_files.get(path)
            if parsed is None:
                continue
            owned.add(path)
            owned.add(module_symbol_id(path))
            owned.update(sym.id for sym in parsed.symbols)
        return owned

    def _clear_stale_edges(
        self: _ScopedGraphHost, mode: BuildMode, scope: frozenset[str] | None
    ) -> None:
        """Drop the edges this build's passes draw again (see :mod:`._passes`).

        Removing them first leaves each pass the graph a full build gives it.
        A refreshing patch sets ``co_changes`` edges aside instead of losing
        them; :meth:`restore_co_change_edges` puts them back.
        """
        graph = self._graph
        owned = self._scope_owned_nodes(scope) if scope is not None else set()
        stale: list[tuple[str, str]] = []
        stashed: list[tuple[str, str, dict[str, Any]]] = []
        for source, target, data in graph.edges(data=True):
            owner = pass_of(data)
            reach = owner.reach(mode)
            if reach is Reach.NOTHING or (reach is Reach.SCOPE and source not in owned):
                continue
            stale.append((source, target))
            if owner is CO_CHANGES and mode is BuildMode.REFRESH:
                stashed.append((source, target, dict(data)))
        graph.remove_edges_from(stale)
        if mode is BuildMode.REFRESH:
            self._stashed_co_changes = stashed

    def _seed_import_targets(
        self: _ScopedGraphHost,
        import_targets: dict[str, set[str]],
        scope: frozenset[str],
    ) -> None:
        """Fill unchanged files' import targets with what a full build reads.

        That is what each import resolved to, which the last build saved, and
        the type references that widen it. The graph's ``imports`` edges also
        hold the ones the same-package passes draw later, so they are read only
        for a file with no saved resolution.
        """
        graph = self._graph
        for path in self._parsed_files:
            if path in scope:
                continue
            resolved = self.import_resolutions.get(path)
            targets = {
                target
                for target, data in graph[path].items()
                if is_import_target_edge(data)
                and (resolved is None or data.get("edge_type") == "type_use")
            }
            targets.update(target for found in resolved or () for target in found)
            targets.update(imp.resolved_file for imp in self._implicit_imports.get(path, ()))
            import_targets[path] = targets

    def restore_co_change_edges(self: _ScopedGraphHost) -> None:
        """Put back the set-aside ``co_changes`` edges between still-unlinked files."""
        graph = self._graph
        for source, target, data in getattr(self, "_stashed_co_changes", ()):
            if source not in graph or target not in graph:
                continue
            if graph.has_edge(source, target) or graph.has_edge(target, source):
                continue
            graph.add_edge(source, target, **data)
        self._stashed_co_changes = []

    def _drop_unreferenced_seed_nodes(self: _ScopedGraphHost) -> None:
        """Remove seeded nodes no file declares and no remaining edge reaches.

        Called once the edges this patch re-derives are cleared: an external
        module or anchor node that only those edges reached is re-created by
        whichever pass still needs it, as a full build would create it.
        """
        graph = self._graph
        # A file the walk found but could not parse keeps its earlier rows.
        parsed = set(self._parsed_files) | set(getattr(self, "traversed_file_paths", ()))
        graph.remove_nodes_from(
            [
                node
                for node in graph
                if graph.degree(node) == 0
                and node not in parsed
                and graph.nodes[node].get("file_path") not in parsed
            ]
        )
