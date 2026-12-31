"""One reliable, deterministic view of symbol-level execution edges.

Test reachability and performance analysis ask different questions of the same
resolved graph.  This module owns the part they must never reinterpret:

* which edge types can transfer control;
* which resolver origins are too weak to count as execution evidence;
* file-to-symbol declarations and forward/reverse execution adjacency;
* source definition and call-site lookup; and
* the bounded reverse walk used to explain a path to a sink.

Construction is one node scan plus one edge scan.  Adjacencies preserve the
source graph's stable insertion order while removing duplicates, so consumers
do not pay for their own graph build or sort.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Container, Hashable, Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Literal, TypeVar

from repowise.core.code_origin import CodeOrigin, code_origin
from repowise.core.ingestion.models import EXECUTION_EDGE_TYPES
from repowise.core.ingestion.resolution_basis import RETIRED_GUESSES
from repowise.core.ingestion.symbol_identity import file_of_symbol, module_symbol_id
from repowise.core.support_paths import is_example_project_path
from repowise.core.test_paths import is_test_double_path, is_test_related_path

UNRELIABLE_EXECUTION_ORIGINS = RETIRED_GUESSES | {"global_unique"}
# Generated and vendored code stays in: a generated client is a real step on the way.
_NOT_IN_FLOWS: frozenset[CodeOrigin] = frozenset({"test", "docs_example", "tooling", "build"})
CallTargetBasis = Literal["call-site", "name-fallback"]
_KeyT = TypeVar("_KeyT", bound=Hashable)


def is_reliable_execution_edge(edge_type: str | None, resolution_origin: str | None = None) -> bool:
    """Whether an edge is strong enough to support an execution claim."""
    return (
        edge_type in EXECUTION_EDGE_TYPES and resolution_origin not in UNRELIABLE_EXECUTION_ORIGINS
    )


def is_reliable_call_edge(edge_type: str | None, resolution_origin: str | None = None) -> bool:
    """Whether an edge is a resolved call, excluding weaker execution relations."""
    return edge_type == "calls" and resolution_origin not in UNRELIABLE_EXECUTION_ORIGINS


def is_walkable_execution_edge(
    edge_type: str | None,
    resolution_origin: str | None = None,
    confidence: float | None = None,
    *,
    minimum_confidence: float = 0.5,
) -> bool:
    """Execution-flow edge policy shared by memory, DB, and export adapters."""
    return (
        is_reliable_execution_edge(edge_type, resolution_origin)
        and float(confidence or 0.0) >= minimum_confidence
    )


@lru_cache(maxsize=65536)
def is_excluded_execution_path(path: str, *, is_test: bool | None = None) -> bool:
    """Whether a flow leaves out *path*: tests, doubles, examples, tooling and build files.

    *is_test* is the flag ingestion stored for the file, when the caller has it.
    """
    # Generated or vendored test code has another origin first, and is still a test.
    test = is_test_related_path(path) if is_test is None else is_test
    # ``code_origin`` reads fewer folder names as examples than this does.
    return (
        test
        or is_test_double_path(path)
        or is_example_project_path(path)
        or code_origin(path, is_test=is_test) in _NOT_IN_FLOWS
    )


def _append_unique(
    adjacency: dict[_KeyT, list[str]],
    source: _KeyT,
    target: str,
    seen: set[tuple[_KeyT, str]] | None = None,
) -> None:
    if seen is None:
        adjacency.setdefault(source, []).append(target)
        return
    pair = (source, target)
    if pair not in seen:
        seen.add(pair)
        adjacency.setdefault(source, []).append(target)


def call_line_values(attrs: Mapping[str, Any]) -> tuple[int, ...]:
    raw = attrs.get("call_lines")
    if raw is None:
        raw = (attrs.get("call_line"),)
    elif isinstance(raw, int):
        raw = (raw,)
    return tuple(line for line in raw if isinstance(line, int) and line > 0)


def _spawn_lines(attrs: Mapping[str, Any]) -> frozenset[int]:
    """Call lines that hand the callee to a task scheduler (``create_task(f())``)."""
    return frozenset(line for line in attrs.get("spawn_lines") or () if isinstance(line, int))


def _split_spawned(
    source: str,
    target: str,
    lines: tuple[int, ...],
    spawned: frozenset[int],
    callers_with_site_metadata: set[str],
    spawn_only: dict[str, list[str]],
) -> tuple[int, ...]:
    """The call lines that run the callee in its caller.

    A spawned site is still an edge but never resolves as a call: its caller is
    recorded as having site facts, so the name fallback cannot bind it either.
    """
    if not spawned:
        return lines
    callers_with_site_metadata.add(source)
    if spawned.issuperset(lines):
        _append_unique(spawn_only, source, target)
    return tuple(line for line in lines if line not in spawned)


class ExecutionGraphIndex:
    """The shared read-only index over reliable execution edges.

    ``graph`` is normally the in-memory NetworkX graph.  ``declares`` and
    ``calls`` exist only as a compatibility construction path for small tests
    and callers that already own adjacency maps.
    """

    __slots__ = (
        "_by_caller_line",
        "_by_file_line",
        "_call_only",
        "_callers_with_site_metadata",
        "_ranges",
        "_span_end",
        "calls",
        "declares",
        "forward",
        "in_degree",
        "name",
        "nodes",
        "reverse",
        "spawn_only",
    )

    def __init__(
        self,
        graph: Any | None = None,
        *,
        declares: Mapping[str, Iterable[str]] | None = None,
        calls: Mapping[str, Iterable[str]] | None = None,
        edge_rows: Iterable[tuple[str, str, str, str | None, Iterable[int] | None]] = (),
    ) -> None:
        self.nodes: set[str] = set()
        self.name: dict[str, str] = {}
        forward: dict[str, list[str]] = {}
        reverse: dict[str, list[str]] = {}
        call_only: dict[str, list[str]] = {}
        declaration_map: dict[str, list[str]] = {}
        by_caller_line: dict[tuple[str, int], list[str]] = {}
        by_file_line_candidates: dict[tuple[str, int], list[str]] = {}
        forward_seen: set[tuple[str, str]] = set()
        reverse_seen: set[tuple[str, str]] = set()
        declaration_seen: set[tuple[str, str]] = set()
        caller_line_seen: set[tuple[tuple[str, int], str]] = set()
        call_only_seen: set[tuple[str, str]] = set()
        callers_with_site_metadata: set[str] = set()
        ranges: dict[str, list[tuple[int, int, str]]] = {}
        spawn_only: dict[str, list[str]] = {}

        if graph is not None:
            try:
                graph_nodes = graph.nodes(data=True)
            except Exception:
                graph_nodes = ()
            for node_id, attrs in graph_nodes:
                self.nodes.add(node_id)
                if attrs.get("node_type") != "symbol":
                    continue
                self.name[node_id] = attrs.get("name") or ""
                path = attrs.get("file_path")
                start = attrs.get("start_line")
                end = attrs.get("end_line")
                if path and isinstance(start, int):
                    _append_unique(by_file_line_candidates, (path, start), node_id)
                    if isinstance(end, int):
                        ranges.setdefault(path, []).append((start, end, node_id))
            try:
                graph_edges = graph.edges(data=True)
            except Exception:
                graph_edges = ()
            try:
                deduplicate_graph = bool(graph.is_multigraph())
            except Exception:
                deduplicate_graph = True
            for source, target, data in graph_edges:
                attrs = data or {}
                edge_type = attrs.get("edge_type")
                lines = call_line_values(attrs) if edge_type == "calls" else ()
                if lines:
                    lines = _split_spawned(
                        source,
                        target,
                        lines,
                        _spawn_lines(attrs),
                        callers_with_site_metadata,
                        spawn_only,
                    )
                self._ingest_edge(
                    declaration_map,
                    declaration_seen if deduplicate_graph else None,
                    forward,
                    forward_seen if deduplicate_graph else None,
                    reverse,
                    reverse_seen if deduplicate_graph else None,
                    by_caller_line,
                    caller_line_seen if deduplicate_graph else None,
                    call_only,
                    call_only_seen if deduplicate_graph else None,
                    callers_with_site_metadata,
                    source,
                    target,
                    edge_type,
                    attrs.get("resolution_origin"),
                    lines,
                )

        for source, targets in (declares or {}).items():
            for target in sorted(set(targets)):
                _append_unique(declaration_map, source, target, declaration_seen)
        for source, targets in (calls or {}).items():
            for target in sorted(set(targets)):
                _append_unique(forward, source, target, forward_seen)
                _append_unique(reverse, target, source, reverse_seen)
                _append_unique(call_only, source, target, call_only_seen)
        for source, target, edge_type, origin, call_lines in edge_rows:
            self._ingest_edge(
                declaration_map,
                declaration_seen,
                forward,
                forward_seen,
                reverse,
                reverse_seen,
                by_caller_line,
                caller_line_seen,
                call_only,
                call_only_seen,
                callers_with_site_metadata,
                source,
                target,
                edge_type,
                origin,
                tuple(call_lines or ()),
            )

        self.declares = {key: tuple(values) for key, values in declaration_map.items()}
        self.forward = {key: tuple(values) for key, values in forward.items()}
        self.calls = self.forward
        self.reverse = {key: tuple(values) for key, values in reverse.items()}
        self._by_caller_line = {key: tuple(values) for key, values in by_caller_line.items()}
        self._call_only = {key: tuple(values) for key, values in call_only.items()}
        self._callers_with_site_metadata = frozenset(callers_with_site_metadata)
        self._by_file_line = {key: min(values) for key, values in by_file_line_candidates.items()}
        self._ranges = {path: tuple(values) for path, values in ranges.items()}
        self._span_end = {node_id: end for values in ranges.values() for _, end, node_id in values}
        self.in_degree = {node: len(callers) for node, callers in self.reverse.items()}
        #: Edges whose every call site hands the callee to a task scheduler.
        self.spawn_only = {key: frozenset(values) for key, values in spawn_only.items()}

    @staticmethod
    def _ingest_edge(
        declares: dict[str, list[str]],
        declaration_seen: set[tuple[str, str]] | None,
        forward: dict[str, list[str]],
        forward_seen: set[tuple[str, str]] | None,
        reverse: dict[str, list[str]],
        reverse_seen: set[tuple[str, str]] | None,
        by_caller_line: dict[tuple[str, int], list[str]],
        caller_line_seen: set[tuple[tuple[str, int], str]] | None,
        call_only: dict[str, list[str]],
        call_only_seen: set[tuple[str, str]] | None,
        callers_with_site_metadata: set[str],
        source: str,
        target: str,
        edge_type: str | None,
        origin: str | None,
        call_lines: Iterable[int],
    ) -> None:
        if edge_type == "defines":
            _append_unique(declares, source, target, declaration_seen)
            return
        # Recursion reaches nothing new and must not count as a caller.
        if source == target or not is_reliable_execution_edge(edge_type, origin):
            return
        _append_unique(forward, source, target, forward_seen)
        _append_unique(reverse, target, source, reverse_seen)
        if edge_type == "calls":
            _append_unique(call_only, source, target, call_only_seen)
            for line in call_lines:
                if isinstance(line, int) and line > 0:
                    callers_with_site_metadata.add(source)
                    _append_unique(by_caller_line, (source, line), target, caller_line_seen)

    def resolve_function(
        self, path: str, func_start: int, *, func_end: int | None = None
    ) -> str | None:
        """Resolve a function definition, tolerating decorator line offsets.

        Without *func_end* the fallback returns the innermost symbol whose range
        contains *func_start*, which is what a caller attributing a fact to
        whatever encloses it wants. Pass *func_end* to ask for the function
        itself: a symbol that outlives it is then rejected rather than returned
        as a stand-in. A TS ``const suite = describe(...)`` is one symbol
        spanning every ``it`` callback inside it, so containment alone would
        answer the same node for all of them.
        """
        if func_start == 0:
            module = module_symbol_id(path)
            return module if module in self.nodes else None
        exact = self._by_file_line.get((path, func_start))
        if exact is not None and (func_end is None or self._span_end.get(exact, func_end) <= func_end):
            # Bounded here too: sharing a start line is not being the function.
            # ``const suite = describe('outer', () => { it(...)`` puts the
            # wrapper and the first callback on one line, and without this the
            # exact hit would hand back the wrapper and the fallback below --
            # the whole point of ``func_end`` -- would never run.
            return exact
        best: str | None = None
        best_start = -1
        for start, end, node_id in self._ranges.get(path, ()):
            if func_end is not None and end > func_end:
                continue
            if start <= func_start <= end and (
                start > best_start or (start == best_start and (best is None or node_id < best))
            ):
                best, best_start = node_id, start
        return best

    def resolve_call_targets(
        self, caller: str, call_line: int, target_name: str
    ) -> tuple[tuple[str, ...], CallTargetBasis]:
        """Resolve a direct call using exact site evidence, then old-index fallback.

        New graphs preserve call lines.  Rehydrated indexes created before that
        fact existed have none, so they retain the previous resolved-callee name
        match until the next index refresh.
        """
        at_site = self._by_caller_line.get((caller, call_line))
        if at_site:
            named = tuple(node for node in at_site if self.name.get(node) == target_name)
            return named, "call-site"
        if caller in self._callers_with_site_metadata:
            # A refreshed caller can legitimately contain an unresolved site.
            # Falling back here would let a different same-named call fabricate
            # a target for it.  Only callers with no site facts are legacy.
            return (), "call-site"
        return (
            tuple(
                node
                for node in self._call_only.get(caller, ())
                if self.name.get(node) == target_name
            ),
            "name-fallback",
        )

    def called_only_at(
        self, sites: Mapping[str, Container[tuple[str, int]]]
    ) -> dict[str, set[str]]:
        """The callees each caller in *sites* reaches at none but its
        ``(callee name, line)`` pairs there."""
        only: dict[str, set[str]] = {}
        elsewhere: set[tuple[str, str]] = set()
        for (caller, line), targets in self._by_caller_line.items():
            if caller not in sites:
                continue
            for target in targets:
                if (self.name.get(target), line) in sites[caller]:
                    only.setdefault(caller, set()).add(target)
                else:
                    elsewhere.add((caller, target))
        return {
            caller: {t for t in targets if (caller, t) not in elsewhere}
            for caller, targets in only.items()
        }

    def affected_files(
        self,
        changed_files: Iterable[str],
        *,
        forward_depth: int = 3,
        reverse_depth: int = 4,
    ) -> set[str]:
        """Files whose bounded execution facts can change with *changed_files*.

        Forward closure covers a changed caller with an unchanged sink; reverse
        closure covers unchanged loop owners whose sink/helper changed.  Both
        traversals are multi-source and visit each reached node once, avoiding
        a graph walk per finding.
        """
        changed = set(changed_files)
        seeds = {symbol for path in changed for symbol in self.declares.get(path, ())}
        return changed | self.files_around(
            seeds, forward_depth=forward_depth, reverse_depth=reverse_depth
        )

    def files_around(
        self, seeds: set[str], *, forward_depth: int, reverse_depth: int
    ) -> set[str]:
        """The files of *seeds* (symbols), of what they reach within *forward_depth*, and of
        what reaches any of those within *reverse_depth*."""
        affected = {file_of_symbol(seed) for seed in seeds}

        def walk(adjacency: Mapping[str, Iterable[str]], start: set[str], depth: int) -> set[str]:
            if depth <= 0 or not start:
                return set(start)
            seen = set(start)
            queue: deque[tuple[str, int]] = deque((seed, 0) for seed in sorted(start))
            while queue:
                node, distance = queue.popleft()
                affected.add(file_of_symbol(node))
                if distance >= depth:
                    continue
                for neighbor in adjacency.get(node, ()):
                    affected.add(file_of_symbol(neighbor))
                    if neighbor not in seen:
                        seen.add(neighbor)
                        queue.append((neighbor, distance + 1))
            return seen

        forward_reached = walk(self.forward, seeds, forward_depth)
        # Reverse from the entire reached frontier, not only the changed
        # symbols. If A and B both call an unchanged sink, changing A must pull
        # B into the recomputed causal group so its totals stay authoritative.
        walk(self.reverse, forward_reached, reverse_depth)
        return affected

    def forward_reachable(
        self,
        seeds: Iterable[str],
        *,
        max_depth: int | None = None,
        stop_at: Container[str] = frozenset(),
        skip: Mapping[str, Container[str]] | None = None,
    ) -> set[str]:
        """Reliable execution nodes reachable from all *seeds* in one BFS.

        A node in *stop_at* is never entered, so nothing past it is reached
        through it. ``skip[node]`` names targets not followed from *node*.
        """
        skip = skip or {}
        reached = set(seeds)
        queue: deque[tuple[str, int]] = deque((seed, 0) for seed in sorted(reached))
        while queue:
            node, depth = queue.popleft()
            if max_depth is not None and depth >= max_depth:
                continue
            skipped = skip.get(node, ())
            for target in self.forward.get(node, ()):
                if target not in reached and target not in stop_at and target not in skipped:
                    reached.add(target)
                    queue.append((target, depth + 1))
        return reached


@dataclass(frozen=True, slots=True)
class ReachInfo:
    distance: int
    next_hop: str | None
    sink: str


def reachable_to_sink(
    sink_nodes: Iterable[str],
    predecessors: Callable[[str], Iterable[str]],
    *,
    max_depth: int = 3,
) -> dict[str, ReachInfo]:
    """Map every node within *max_depth* forward hops of a sink."""
    if max_depth < 0:
        return {}
    info: dict[str, ReachInfo] = {}
    queue: deque[str] = deque()
    for sink in sink_nodes:
        if sink not in info:
            info[sink] = ReachInfo(distance=0, next_hop=None, sink=sink)
            queue.append(sink)
    while queue:
        node = queue.popleft()
        current = info[node]
        if current.distance >= max_depth:
            continue
        for predecessor in predecessors(node):
            if predecessor in info:
                continue
            info[predecessor] = ReachInfo(
                distance=current.distance + 1,
                next_hop=node,
                sink=current.sink,
            )
            queue.append(predecessor)
    return info


def path_to_sink(node: str, info: Mapping[str, ReachInfo], *, max_len: int = 16) -> list[str]:
    """Reconstruct ``[node, ..., sink]`` from a reverse-walk result."""
    if node not in info:
        return []
    path = [node]
    seen = {node}
    current = info[node]
    while current.next_hop is not None and len(path) < max_len:
        next_hop = current.next_hop
        if next_hop in seen:
            break
        path.append(next_hop)
        seen.add(next_hop)
        next_info = info.get(next_hop)
        if next_info is None:
            break
        current = next_info
    return path


__all__ = [
    "UNRELIABLE_EXECUTION_ORIGINS",
    "ExecutionGraphIndex",
    "ReachInfo",
    "file_of_symbol",  # re-exported for code outside this package
    "is_excluded_execution_path",
    "is_reliable_call_edge",
    "is_reliable_execution_edge",
    "is_walkable_execution_edge",
    "path_to_sink",
    "reachable_to_sink",
]
