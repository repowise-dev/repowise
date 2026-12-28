"""Choose the operations a flow page walks, and trace each one's steps.

A flow page explains one operation end to end ("how ``init`` works") across
the modules it passes through. Two questions are answered here, both from the
code alone so a keyed and a keyless run of the same commit pick the same pages
with the same steps:

1. **Which operations.** The repository's known entries
   (:mod:`repowise.core.entries`): its programs first, then routes, commands,
   tools, jobs and the rest, the ones the README's first example shows ahead,
   then by documentation and by how far each reaches (symbols, files,
   directories and packages within a bounded walk). No pick is mostly another
   pick's reach, and one implementation reached through two doors (a command
   and a tool) gets one page, under the better documented name. A repository
   with fewer entries than the budget gets fewer pages.
   Only when no known entry is large enough to walk are roots taken from the
   graph: production functions no other function calls or takes as a value, at
   most two per package.
2. **Which steps.** The walk from a root keeps the callees that lead furthest,
   a few at the top and fewer deeper down, so a step list reads as a story and
   not a dump of every helper. Every step carries its file and line span, which
   is what the page cites.

Edges are filtered by the same rules the execution-flow tracer uses
(:mod:`repowise.core.analysis.execution_flows`), so a test fake or a
low-confidence resolution never becomes a step.

Why not that tracer's own flows: it ranks entries by name and fan-out shape
and follows one highest-fan-out successor per hop, which answers "where might
execution start" and draws a single thread. A walkthrough needs the operations
that run through the most of the system and the branches that carry each, so
it scores roots by reach and keeps a few callees per step.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import Any

import structlog

from repowise.core.analysis.execution_flows import (
    build_call_degree_maps,
    call_successors,
    is_excluded_node,
    reach_set,
)
from repowise.core.analysis.execution_graph import call_line_values, is_walkable_execution_edge
from repowise.core.code_origin import UNMAINTAINED_ORIGINS
from repowise.core.entries.collect import entries_of_build
from repowise.core.entries.model import FUNCTION, PROGRAM, ROUTE, Entry
from repowise.core.entries.rules import never_an_entry
from repowise.core.entries.source import LineReader, file_paths, line_reader
from repowise.core.ids import file_path_of
from repowise.core.ingestion.symbol_identity import module_symbol_id

from .concept_tree.grouping import package_root_of
from .flow_entries import (
    DocSection,
    doc_mentions,
    doc_sections,
    is_ui_path,
    quickstart_entries,
    route_path,
)
from .flow_titles import flow_titles, joined_route
from .flow_trace import FlowStep, Implementation, trace
from .models import compute_page_id

__all__ = [
    "FLOW_PAGE_TYPE",
    "FlowPlan",
    "FlowStep",
    "plans_for_index",
    "select_flow_plans",
    "selected_flow_page_ids",
]

log = structlog.get_logger(__name__)

FLOW_PAGE_TYPE = "flow_page"

# How far the reach walk looks. Deep enough to leave a CLI command's own
# package and arrive in the engine; shallow enough that every root's walk on a
# 100k-node graph finishes in about a second in total.
_REACH_DEPTH = 6
# Below these a "flow" is a helper calling a few others, not an operation.
_MIN_REACH = 12
_MIN_FILES = 3
# A root whose reach is mostly a picked root's is the same operation entered
# from a different door.
_MAX_OVERLAP = 0.8
_MAX_PER_PACKAGE = 2  # when the repo has packages enough to spread over
# A callee at most this many declared entries reach is their own implementation,
# not shared plumbing: two entries of different kinds running one are one operation.
_MAX_CORE_SHARERS = 3
# A UI component's render tree is not an operation a walkthrough tells well.
_UI_PENALTY = 0.3
# Tier of a graph root no fact names; known entries are tiers 0 and 1.
_UNDECLARED = 2
_MODULE_SCOPE = "::__module__"


@dataclass(frozen=True)
class FlowPlan:
    """A selected operation and its traced steps."""

    entry_id: str
    title: str
    steps: tuple[FlowStep, ...]
    reach: int
    score: float
    # What a user runs or calls: entry kind (:mod:`repowise.core.entries.model`) and name.
    kind: str = FUNCTION
    public: str = ""
    # The names of the entries it stands for: one function can serve a path for several methods.
    names: tuple[str, ...] = ()
    # Callees left out as presentation, logging or context setup.
    skipped: tuple[str, ...] = ()

    @property
    def page_id(self) -> str:
        return compute_page_id(FLOW_PAGE_TYPE, self.entry_id)

    @property
    def files(self) -> list[str]:
        """Every file a step or its alternatives live in, sorted: what makes the page stale."""
        shown = [m for s in self.steps for m in (s, s.via, *s.one_of) if m]
        return sorted({m.path for m in shown if m.path})


@dataclass
class _CallIndex:
    """The graph plus the walkable-successor view every question here reads."""

    graph: Any
    out_deg: dict[str, int]
    in_deg: dict[str, int] = field(default_factory=dict)
    roots: set[str] = field(default_factory=set)
    _succ: dict[str, list[str]] = field(default_factory=dict)
    _reach: dict[str, frozenset[str]] = field(default_factory=dict)

    def successors(self, node: str) -> list[str]:
        if node not in self._succ:
            self._succ[node] = call_successors(node, self.graph, self.out_deg).walkable
        return self._succ[node]

    def _targets(self, node: str, edge_type: str) -> list[str]:
        if node not in self.graph:
            return []
        return [
            callee
            for _, callee, data in self.graph.out_edges(node, data=True)
            if data.get("edge_type") == edge_type
            and self.attrs(callee).get("kind") in ("function", "method")
            and not is_excluded_node(self.graph, callee)
        ]

    def references(self, node: str) -> list[str]:
        """Functions *node* names without calling them."""
        return self._targets(node, "references")

    def jobs(self, node: str) -> list[str]:
        """Functions *node* starts as a job, in the order of the lines that start them."""

        def place(job: str) -> tuple[int, str]:
            return min(call_line_values(self.graph.edges[node, job]), default=0), job

        return sorted(self._targets(node, "starts_job"), key=place)

    def methods(self, node: str) -> list[str]:
        """Methods the class *node* declares."""
        return self._targets(node, "has_method")

    def attrs(self, node: str) -> dict:
        return self.graph.nodes.get(node, {}) if node in self.graph else {}


def flow_page_limit(code_file_count: int) -> int:
    """How many flow pages a repository of this size gets at most (4 to 10).

    Only declared entries fill the top half: a large repo with many commands
    and tools gets more walkthroughs, one with few is not padded out with
    internal functions (see :func:`_undeclared_limit`).
    """
    if code_file_count < 200:
        return 4
    if code_file_count < 800:
        return 6
    if code_file_count < 2500:
        return 8
    return 10


def _undeclared_limit(limit: int) -> int:
    """Picks after which an undeclared graph root no longer gets a page (3 to 6)."""
    return limit // 2 + 1


def _used_in_production(index: _CallIndex, node: str) -> bool:
    """Whether a production function calls *node* over a walkable edge, or takes it as a value.

    A module-level reference does not count: that is how a framework is handed a handler.
    """
    graph = index.graph
    for caller in graph.predecessors(node):
        if caller == node or caller.endswith(_MODULE_SCOPE):
            continue
        data = graph.edges[caller, node]
        used = data.get("edge_type") == "references" and "::" in caller
        if (
            used
            or is_walkable_execution_edge(
                data.get("edge_type"), data.get("resolution_origin"), data.get("confidence")
            )
        ) and not is_excluded_node(graph, caller):
            return True
    return False


def _is_candidate(index: _CallIndex, node: str, attrs: dict) -> bool:
    """A production function that calls at least two others."""
    if attrs.get("node_type") != "symbol" or attrs.get("kind") not in ("function", "method"):
        return False
    if index.out_deg.get(node, 0) < 2 or is_excluded_node(index.graph, node):
        return False
    return not never_an_entry(index.graph, node)


def _is_root(index: _CallIndex, node: str, attrs: dict) -> bool:
    """Whether *node* starts an operation rather than serving one."""
    return _is_candidate(index, node, attrs) and not _used_in_production(index, node)


def _reach(index: _CallIndex, root: str) -> frozenset[str]:
    """Every symbol a bounded walk from *root* arrives at (the shared walk, memoised)."""
    cached = index._reach.get(root)
    if cached is None:
        cached = reach_set(root, index.graph, index.out_deg, _REACH_DEPTH, index._succ)
        index._reach[root] = cached
    return cached


def _file_of(node: str) -> str:
    return file_path_of(node) or node


def _score(reach: frozenset[str], roots: set[str]) -> tuple[float, int]:
    """How much of the system an operation runs through, and its file count.

    Size counts logarithmically; breadth (files, directories, packages) counts
    linearly, because an operation that crosses packages is the one a reader
    cannot reconstruct from any single module page.
    """
    files = {_file_of(n) for n in reach}
    dirs = {str(PurePosixPath(f).parent) for f in files}
    packages = {package_root_of(f, roots) for f in files}
    breadth = len(files) + 2 * len(dirs) + 4 * (len(packages) - 1)
    return math.log2(1 + len(reach)) * breadth, len(files)


def _ranked_roots(
    index: _CallIndex, roots: set[str], origins: Mapping[str, str]
) -> list[tuple[float, str, frozenset[str]]]:
    """Every qualifying undeclared root with its score and reach, best first."""
    ranked: list[tuple[float, str, frozenset[str]]] = []
    for node, attrs in index.graph.nodes(data=True):
        if not _is_root(index, node, attrs) or origins.get(_file_of(node)) in UNMAINTAINED_ORIGINS:
            continue
        reach = _reach(index, node)
        score, files = _score(reach, roots)
        if len(reach) >= _MIN_REACH and files >= _MIN_FILES:
            ranked.append((score, node, reach))
    # Score, then id: the order is total, so two runs of one commit agree.
    ranked.sort(key=lambda item: (-item[0], item[1]))
    return ranked


@dataclass(frozen=True)
class _Candidate:
    """An operation that could get a page, with what ranks it."""

    tier: int
    entry: Entry
    node: str  # where the walk starts
    reach: frozenset[str]
    score: float
    rank: float
    mentions: int = 0
    # Shown in the README's first example: what a newcomer runs first.
    featured: bool = False


def _tier(reach: frozenset[str], files: int) -> int | None:
    """0 at the full minimum size, 1 at half (a small declared command), else none."""
    if len(reach) >= _MIN_REACH and files >= _MIN_FILES:
        return 0
    if len(reach) >= _MIN_REACH // 2 and files >= 2:
        return 1
    return None


def _rank(index: _CallIndex, node: str, score: float, mentions: int) -> float:
    """Documented first, reach second; a UI component counts for less."""
    ui = _UI_PENALTY if is_ui_path(index.attrs(node).get("file_path") or _file_of(node)) else 1.0
    return math.log2(2 + mentions) * math.log2(1 + score) * ui


def _walk_start(graph: Any, entry: Entry) -> str | None:
    """The function a walk from *entry* begins at, or a program's top-level code.
    None for any other entry known by its file: that code belongs to all of them."""
    top_level = (module_symbol_id(entry.node),) if entry.kind == PROGRAM else ()
    for node in (entry.node, *top_level):
        if node in graph and graph.nodes[node].get("node_type") == "symbol":
            return node
    return None


def _known_candidates(
    index: _CallIndex, roots: set[str], entries: Iterable[Entry], docs: Collection[DocSection]
) -> list[_Candidate]:
    """One candidate per function the entries start, under its best documented name."""
    walkable = [(e, n) for e in entries if (n := _walk_start(index.graph, e)) is not None]
    featured = quickstart_entries([e for e, _ in walkable], docs)
    out: dict[str, _Candidate] = {}
    for entry, node in walkable:
        reach = _reach(index, node)
        score, files = _score(reach, roots)
        tier = _tier(reach, files)
        if tier is None:
            continue
        mentions = doc_mentions(entry, docs)
        if node in out and out[node].mentions >= mentions:
            continue
        rank = _rank(index, node, score, mentions)
        out[node] = _Candidate(
            tier, entry, node, reach, score, rank, mentions, entry.node in featured
        )
    return list(out.values())


def _candidates(
    index: _CallIndex,
    roots: set[str],
    entries: Iterable[Entry],
    docs: Collection[DocSection],
    origins: Mapping[str, str],
) -> list[_Candidate]:
    """The known entries worth a walk, programs first; graph roots only when there are none."""
    out = _known_candidates(index, roots, entries, docs)
    if not out:
        for score, node, reach in _ranked_roots(index, roots, origins):
            entry = Entry(node, FUNCTION, _display_name(index.attrs(node), node))
            rank = _rank(index, node, score, 0)
            out.append(_Candidate(_UNDECLARED, entry, node, reach, score, rank))
    out.sort(key=lambda c: (c.entry.kind != PROGRAM, c.tier, not c.featured, -c.rank, c.node))
    return out


def _served(entry: Entry, entries: Iterable[Entry]) -> tuple[Entry, tuple[str, ...]]:
    """*entry* under the methods its function serves its path for, and the names it joins."""
    if entry.kind != ROUTE:
        return entry, (entry.name,)
    path = route_path(entry.name)
    names = tuple(
        dict.fromkeys(
            e.name
            for e in entries
            if e.kind == ROUTE and e.node == entry.node and route_path(e.name) == path
        )
    )
    return replace(entry, name=joined_route(names)), names


def _public(cand: _Candidate) -> tuple[str, str | None]:
    """The name a user knows it by; two services may each have a program of one name."""
    entry = cand.entry
    return entry.name, entry.program if entry.kind == PROGRAM else None


@dataclass
class _Sameness:
    """Whether two candidates walk the same operation."""

    index: _CallIndex
    roots: set[str]
    # ``symbol -> declared entries reaching it``: how shared a callee is.
    sharers: Counter[str]

    def __call__(self, cand: _Candidate, other: _Candidate) -> bool:
        """Inside a picked one, wrapping it, mostly its reach, the same public
        name, or one implementation behind two doors. A program and what it
        serves are two operations: its start reaches every handler."""
        if (cand.entry.kind == PROGRAM) != (other.entry.kind == PROGRAM):
            return False
        return (
            cand.node in other.reach
            or other.node in cand.reach
            or len(cand.reach & other.reach) / max(1, len(cand.reach)) > _MAX_OVERLAP
            or (cand.entry.kind != FUNCTION and _public(cand) == _public(other))
            or self._one_core(cand, other)
        )

    def _one_core(self, a: _Candidate, b: _Candidate) -> bool:
        """A command and a tool (any two kinds of declared entry) that both run
        an operation-sized callee hardly any other entry reaches.

        Two doors to one implementation share their core, not their front
        code, so their reaches overlap too little for the overlap rule.
        """
        if _UNDECLARED in (a.tier, b.tier) or a.entry.kind == b.entry.kind:
            return False
        ends = {a.node, b.node}
        for node in a.reach & b.reach:
            # A callee calling fewer than two others cannot be operation-sized.
            if (
                node in ends
                or self.sharers[node] > _MAX_CORE_SHARERS
                or self.index.out_deg.get(node, 0) < 2
            ):
                continue
            reach = _reach(self.index, node)
            if _tier(reach, _score(reach, self.roots)[1]) == 0:
                return True
        return False


def _sameness(index: _CallIndex, roots: set[str], cands: Iterable[_Candidate]) -> _Sameness:
    sharers: Counter[str] = Counter()
    for cand in cands:
        if cand.tier != _UNDECLARED:
            sharers.update(cand.reach)
    return _Sameness(index, roots, sharers)


def _swap_for_better_documented(
    picked: list[_Candidate], cand: _Candidate, twin: _Candidate, same: _Sameness
) -> None:
    """Give *twin*'s slot to *cand* when both are declared and *cand* is documented more."""
    if _UNDECLARED in (cand.tier, twin.tier) or cand.mentions <= twin.mentions:
        return
    if any(same(cand, other) for other in picked if other is not twin):
        return
    picked[picked.index(twin)] = cand


def _pick_diverse(
    cands: list[_Candidate], roots: set[str], limit: int, same: _Sameness
) -> list[_Candidate]:
    """The best candidates that are not the same operation twice."""
    picked: list[_Candidate] = []
    # Undeclared roots spread across packages when there are several, so one
    # hub does not fill the group, and only fill the lower half of the budget.
    # Declared entries are what the project exposes, so they are not capped:
    # capping them let a minor route in a small package beat the second most
    # documented command.
    undeclared = _undeclared_limit(limit)
    packages = {package_root_of(_file_of(c.node), roots) for c in cands}
    cap = max(_MAX_PER_PACKAGE, math.ceil(undeclared / max(1, len(packages))))
    for cand in cands:
        if cand.tier == _UNDECLARED and (
            len(picked) >= undeclared or _in_package(picked, cand, roots) >= cap
        ):
            continue
        twin = next((other for other in picked if same(cand, other)), None)
        if twin is not None:
            _swap_for_better_documented(picked, cand, twin, same)
            continue
        picked.append(cand)
        if len(picked) >= limit:
            break
    return picked


def _in_package(picked: list[_Candidate], cand: _Candidate, roots: set[str]) -> int:
    """Picks in *cand*'s package."""
    package = package_root_of(_file_of(cand.node), roots)
    return sum(package_root_of(_file_of(p.node), roots) == package for p in picked)


def _step_weight(index: _CallIndex, node: str) -> float:
    """How much of the operation a callee carries.

    Its own breadth, divided down by how many places call it: a function a
    hundred callers share (a logger, a class-name joiner, an HTTP wrapper) is
    infrastructure the operation passes through, not part of its story.
    """
    breadth, _files = _score(_reach(index, node), index.roots)
    return breadth / math.log2(2 + index.in_deg.get(node, 0))


def _step_maker(index: _CallIndex) -> Any:
    def method(node: str) -> Implementation:
        attrs = index.attrs(node)
        path = attrs.get("file_path") or _file_of(node)
        name = _display_name(attrs, node)
        return Implementation(node, name, path, attrs.get("start_line"), attrs.get("end_line"))

    def make(
        node: str,
        depth: int,
        parent: int,
        call_line: int | None,
        *,
        one_of: Iterable[str] = (),
        via: str | None = None,
        **extra: Any,
    ) -> FlowStep:
        attrs = index.attrs(node)
        start = attrs.get("start_line")
        end = attrs.get("end_line")
        return FlowStep(
            symbol_id=node,
            name=_display_name(attrs, node),
            path=attrs.get("file_path") or _file_of(node),
            start_line=start if isinstance(start, int) and start > 0 else None,
            end_line=end if isinstance(end, int) and end > 0 else None,
            depth=depth,
            parent=parent,
            call_line=call_line,
            one_of=tuple(map(method, one_of)),
            via=method(via) if via else None,
            jobs=tuple(map(method, index.jobs(node))),
            **extra,
        )

    return make


def trace_steps(
    index: _CallIndex, root: str, read: LineReader | None = None
) -> tuple[tuple[FlowStep, ...], tuple[str, ...]]:
    """The root and the callees that carry the operation (see :mod:`.flow_trace`)."""
    weights: dict[str, float] = {}

    def weight(node: str) -> float:
        if node not in weights:
            weights[node] = _step_weight(index, node)
        return weights[node]

    return trace(index, root, weight, _step_maker(index), read)


def _display_name(attrs: dict, node: str) -> str:
    """``Class.method`` for a method, the bare name otherwise."""
    name = attrs.get("name") or node.rsplit("::", 1)[-1]
    parent = attrs.get("parent_name")
    if parent and attrs.get("kind") == "method":
        return f"{parent}.{name}"
    tail = node.split("::", 1)[-1]
    return tail.replace("::", ".") if "::" in tail else name


def select_flow_plans(
    graph: Any,
    *,
    entries: Collection[Entry] = (),
    package_roots: Collection[str] = (),
    code_file_count: int | None = None,
    read: LineReader | None = None,
    docs: Collection[DocSection] = (),
    origins: Mapping[str, str] = MappingProxyType({}),
) -> list[FlowPlan]:
    """The operations this repository's flow pages walk, best first.

    A pure function of the graph, the known *entries*, the checkout's text
    (*read*, *docs*) and the package roots, so generation, cost estimation and
    the update cascade compute the same plans. Without *read* every call counts
    as on the main path. *origins* are the files' ``code_origin``: no page starts
    in generated or vendored code.
    """
    if graph is None or graph.number_of_nodes() == 0:
        return []
    out_deg, in_deg = build_call_degree_maps(graph)
    roots = set(package_roots)
    index = _CallIndex(graph, out_deg, in_deg, roots)
    if code_file_count is None:
        code_file_count = _code_file_count(graph)
    cands = _candidates(index, roots, entries, docs, origins)
    same = _sameness(index, roots, cands)
    picked = _pick_diverse(cands, roots, flow_page_limit(code_file_count), same)
    traced = [trace_steps(index, c.node, read) for c in picked]
    served = [_served(c.entry, entries) for c in picked]
    titles = flow_titles([entry for entry, _ in served], [steps[0] for steps, _ in traced], graph)
    return [
        FlowPlan(
            entry_id=c.node,
            title=title,
            steps=steps,
            reach=len(c.reach),
            score=round(c.score, 3),
            kind=entry.kind,
            public=entry.name,
            names=names,
            skipped=skipped,
        )
        for c, (entry, names), (steps, skipped), title in zip(
            picked, served, traced, titles, strict=True
        )
    ]


def plans_for_index(graph_builder: Any, parsed_files: list[Any]) -> list[FlowPlan]:
    """:func:`select_flow_plans` over a built index: what generation and the cascade call.

    Memoized on a built :class:`GraphBuilder` for the same parsed file objects,
    held routes and graph size; a build or patch clears it. Repo files (scripts, docs) are
    read once per graph, which holds within one run.
    """
    if not hasattr(graph_builder, "_flow_plan_cache") or not graph_builder._built:
        return _select_for_index(graph_builder, parsed_files)
    graph = graph_builder._graph
    held = graph_builder.held_routes
    key = (
        tuple(map(id, parsed_files)),
        id(graph),
        len(graph),
        graph.number_of_edges(),
        id(held),
    )
    cached = graph_builder._flow_plan_cache
    if cached is None or cached[0] != key:
        # The files and routes ride along so the ids in the key stay unique while cached.
        plans = _select_for_index(graph_builder, parsed_files)
        cached = (key, (list(parsed_files), held), plans)
        graph_builder._flow_plan_cache = cached
    return list(cached[2])


def _select_for_index(graph_builder: Any, parsed_files: list[Any]) -> list[FlowPlan]:
    from repowise.core.ingestion.package_roots import package_roots_from_paths
    from repowise.core.run_origins import origins_of_build

    from .page_generator.helpers import indexed_parsed_files

    paths = set(indexed_parsed_files(graph_builder, parsed_files))
    held = getattr(graph_builder, "held_routes", None)
    listed = entries_of_build(graph_builder, parsed_files, held.routes if held else ())
    repo_root = getattr(graph_builder, "_repo_path", None)
    return select_flow_plans(
        graph_builder.graph(),
        entries=listed.entries,
        package_roots=package_roots_from_paths(paths),
        read=line_reader(repo_root, getattr(graph_builder, "_source_map", None)),
        docs=doc_sections(repo_root),
        origins=origins_of_build(graph_builder, parsed_files),
    )


def selected_flow_page_ids(graph_builder: Any, parsed_files: list[Any]) -> set[str] | None:
    """Page ids of the flows :func:`plans_for_index` selects, or ``None`` when
    the graph cannot be asked: a released graph cannot say a flow was dropped."""
    if graph_builder is None:
        return None
    try:
        plans = plans_for_index(graph_builder, parsed_files)
    except Exception as exc:
        log.warning("flow_selection_failed", error=str(exc))
        return None
    return {plan.page_id for plan in plans}


def _code_file_count(graph: Any) -> int:
    """Production files in the graph: the size the page budget scales with."""
    return sum(
        1
        for node in file_paths(graph)
        if not graph.nodes[node].get("is_test") and not is_excluded_node(graph, node)
    )


def flow_pages_of_files(plans: Iterable[FlowPlan]) -> dict[str, tuple[str, ...]]:
    """``file -> flow page ids`` whose steps live in that file."""
    out: dict[str, list[str]] = {}
    for plan in plans:
        for path in plan.files:
            out.setdefault(path, []).append(plan.page_id)
    return {path: tuple(ids) for path, ids in out.items()}
