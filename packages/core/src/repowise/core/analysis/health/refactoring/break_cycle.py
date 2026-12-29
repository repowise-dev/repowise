"""Break Cycle detector — name the import edge to cut.

A strongly-connected component of the file dependency graph is a circular
import: a set of files that mutually (transitively) depend on each other, so
none can be understood, tested, or moved in isolation. The fix is to break
the cycle by inverting or abstracting a minimal set of edges. This detector
names that minimal set — it does *not* invent the abstraction (that is left
to a human or an opt-in code-gen step); it answers the hard part
deterministically: *which* edge to cut.

The cycle is not a heuristic: it is a strongly-connected component the graph
already encodes (computed once by the engine and threaded in as
``ctx.file_scc``). The minimal cut is the feedback arc set — NP-hard exactly,
so we use the classic greedy feedback-arc-set heuristic: order the nodes to
minimise backward edges, then the backward edges are the arcs to remove. It
is deterministic (sorted tie-breaks) and near-optimal on the small, dense
components real import cycles form. Where one link is enough, the one that
imports the fewest names is taken, and any other as light is named beside it.

Two links are not alike in what a cut costs. A file that extends or implements
a class of the other cannot have that dependency inverted, so the link is never
named; a JVM import that only a doc comment reads is the cheapest of all.

A cycle spans files, so — like Extract Helper — the suggestion is emitted
only from the **canonical anchor** (the lexicographically smallest member),
so one cycle yields one suggestion, not one per file.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from ....ingestion.cycles import between_folders, cycle_edges
from .graph_signals import file_of_symbol
from .models import RefactoringContext, RefactoringSuggestion
from .registry import RefactoringDetector, register

# Break Cycle answers "which edge to cut" — that only stays actionable when
# the cut is small and the cycle surveyable. A sprawling barrel-import tangle
# (a package whose __init__ re-exports dozens of submodules that import the
# package back) yields a huge SCC with a hundred-edge cut: real, but not a
# "name the edge" suggestion. Those are dropped here (a coarser package-layout
# finding, out of scope) so the surface only carries surgical, trustworthy cuts.
_MAX_CYCLE_FILES = 20
_MAX_CUT_EDGES = 4

# A link is worth naming by what it imports while the names are this few.
_MAX_NAMES_SHOWN = 3
# Other links as light as the one named: a hint, not the whole ring.
_MAX_EQUAL_CUTS = 3
_INSIDE_LABEL = "inside one folder"

# Languages whose doc comments need a real import to name a type.
_DOC_IMPORT_SUFFIXES = (".java", ".kt", ".kts")
# A string is matched first, so a ``//`` inside one does not start a comment.
_STRING_OR_COMMENT = re.compile(r'''("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')|//[^\n]*|/\*.*?\*/''', re.S)


def _greedy_mfas(members: tuple[str, ...], edges: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Approximate the minimum feedback arc set with the greedy ordering heuristic.

    Returns the backward edges of a greedy linear ordering — a small set whose
    removal makes the component acyclic. Deterministic: every choice breaks
    ties on sorted node order, so the same cycle always yields the same cut.
    """
    nodes = list(members)
    adj_out: dict[str, set[str]] = {n: set() for n in nodes}
    adj_in: dict[str, set[str]] = {n: set() for n in nodes}
    node_set = set(nodes)
    for u, v in edges:
        if u in node_set and v in node_set and u != v:
            adj_out[u].add(v)
            adj_in[v].add(u)

    remaining = set(nodes)
    s1: list[str] = []  # sources side (front of the ordering)
    s2: list[str] = []  # sinks side (back of the ordering)

    def _out_deg(n: str) -> int:
        return len(adj_out[n] & remaining)

    def _in_deg(n: str) -> int:
        return len(adj_in[n] & remaining)

    while remaining:
        progressed = True
        while progressed:
            progressed = False
            for n in sorted(remaining):
                if _out_deg(n) == 0:  # sink → prepend to s2
                    s2.insert(0, n)
                    remaining.discard(n)
                    progressed = True
            for n in sorted(remaining):
                if n in remaining and _in_deg(n) == 0:  # source → append to s1
                    s1.append(n)
                    remaining.discard(n)
                    progressed = True
        if remaining:
            # Pick the node most "source-like" (out-degree minus in-degree);
            # lexicographic tie-break keeps the ordering deterministic.
            best = max(sorted(remaining), key=lambda n: _out_deg(n) - _in_deg(n))
            s1.append(best)
            remaining.discard(best)

    ordering = s1 + s2
    pos = {n: i for i, n in enumerate(ordering)}
    # Backward edges (target earlier than source in the ordering) are the cut.
    # Both endpoints are always in ``pos`` (the ordering covers every member and
    # ``edges`` is restricted to member-member edges) — the explicit membership
    # check keeps a malformed edge from silently yielding an incomplete cut.
    cut = [(u, v) for (u, v) in edges if u in pos and v in pos and pos[u] > pos[v]]
    return sorted(set(cut))


def _basename(path: str) -> str:
    return path.replace("\\", "/").rpartition("/")[2]


def _cut_edge(graph: Any, u: str, v: str) -> dict[str, Any]:
    """The link as the plan stores it, with what it imports when that is a short list."""
    names = _names(graph, u, v)
    named: dict[str, Any] = {}
    if len(names) > _MAX_NAMES_SHOWN:
        named = {"name_count": len(names)}
    elif names:
        named = {"names": names}
    return {"from": u, "to": v, **named}


def _offered(graph: Any, path: str) -> set[str]:
    """The names *path* defines or passes on, ``export * from`` followed to its files."""
    offered: set[str] = set()
    files = [path]
    for file in files:  # grows while it runs
        for _, target, data in graph.out_edges(file, data=True):
            if data.get("edge_type") == "defines":
                offered.add(graph.nodes[target].get("name"))
                continue
            names = data.get("imported_names") or ()
            offered.update(names)
            if "*" in names and target not in files:
                files.append(target)
    return offered


def _names(graph: Any, u: str, v: str) -> list[str]:
    """What the link imports; empty when that is the whole module.

    ``import pkg.config`` stores the module's own name, which says nothing of
    how much of it is used, so only names the imported file offers count.
    """
    names = list(graph[u][v].get("imported_names") or ())
    return names if "*" not in names and _offered(graph, v).issuperset(names) else []


def _inherits(graph: Any, u: str, v: str) -> bool:
    """True if a declaration in *u* extends or implements one in *v*."""
    return any(
        data.get("edge_type") in ("extends", "implements") and file_of_symbol(base) == v
        for _, symbol, defines in graph.out_edges(u, data=True)
        if defines.get("edge_type") == "defines"
        for _, base, data in graph.out_edges(symbol, data=True)
    )


def _doc_only(
    graph: Any, u: str, v: str, read_lines: Callable[[str], list[str] | None] | None
) -> bool:
    """True if *u* reads what it imports from *v* in its comments alone."""
    names = [n for n in graph[u][v].get("imported_names") or () if n != "*"]
    if not names or read_lines is None or not u.endswith(_DOC_IMPORT_SUFFIXES):
        return False
    lines = read_lines(u)
    if not lines:
        return False
    code = _STRING_OR_COMMENT.sub(lambda m: m.group(1) or " ", "\n".join(lines))
    imports, used = [], []
    for line in code.split("\n"):
        # ``import a.A; class B { A a; }``: what follows the semicolon is code.
        while line.lstrip().startswith("import "):
            head, _, line = line.partition(";")
            imports.append(head)
        used.append(line)
    # Kotlin's ``import a.B as C``: the code reads the alias.
    for name in list(names):
        names += re.findall(rf"\b{re.escape(name)}\s+as\s+(\w+)", "\n".join(imports))
    body = "\n".join(used)
    return not any(re.search(rf"\b{re.escape(n)}\b", body) for n in names)


def _lightest_cuts(
    members: tuple[str, ...],
    edges: list[tuple[str, str]],
    weights: dict[tuple[str, str], tuple[bool, int]],
) -> list[tuple[str, str]]:
    """The links that each open the loop alone and weigh the least, sorted.

    *weights* holds the links that may be cut. Empty when none of them opens
    the loop alone.
    """
    alone = [
        e for e in edges if e in weights and not _greedy_mfas(members, [x for x in edges if x != e])
    ]
    if not alone:
        return []
    least = min(weights[e] for e in alone)
    return [e for e in alone if weights[e] == least]


def _cut_around(
    members: tuple[str, ...],
    edges: list[tuple[str, str]],
    weights: dict[tuple[str, str], tuple[bool, int]],
) -> list[tuple[str, str]]:
    """A cut made of links in *weights* only, giving up the light ones first.

    Empty when the links that may not be cut close a loop by themselves.
    """
    kept = [e for e in edges if e not in weights]
    if _greedy_mfas(members, kept):
        return []
    cut = []
    for edge in sorted((e for e in edges if e in weights), key=weights.__getitem__, reverse=True):
        if _greedy_mfas(members, [*kept, edge]):
            cut.append(edge)
        else:
            kept.append(edge)
    return sorted(cut)


@register
class BreakCycleDetector(RefactoringDetector):
    name = "break_cycle"

    def detect(self, ctx: RefactoringContext) -> list[RefactoringSuggestion]:
        members = ctx.file_scc
        if not members or len(members) < 2:
            return []
        # Surgical cuts only: a giant barrel-import tangle is not a "name the
        # edge" refactoring (see module note).
        if len(members) > _MAX_CYCLE_FILES:
            return []
        # Canonical anchor: emit each cycle exactly once, from its smallest
        # member path (members is sorted by the engine's SCC index).
        if ctx.file_path != members[0]:
            return []
        if ctx.graph is None:
            return []

        edges = cycle_edges(ctx.graph, members)
        if not edges:
            return []
        # What each link that may be cut costs: the names it imports, a whole
        # module coming last, and nothing for a link only a comment reads.
        weights: dict[tuple[str, str], tuple[bool, int]] = {}
        documented = False
        for u, v in edges:
            if _inherits(ctx.graph, u, v):
                continue
            if _doc_only(ctx.graph, u, v, ctx.read_lines):
                weights[(u, v)] = (False, 0)
                documented = True
            else:
                names = _names(ctx.graph, u, v)
                weights[(u, v)] = (not names, len(names))
        lightest = _lightest_cuts(members, edges, weights)
        cut = lightest[:1]
        if not cut:
            cut = _greedy_mfas(members, edges)
            if documented or any(e not in weights for e in cut):
                cut = _cut_around(members, edges, weights)
        if not cut or len(cut) > _MAX_CUT_EDGES:
            return []

        size = len(members)
        plan: dict[str, Any] = {
            "cycle": list(members),
            "cut_edges": [_cut_edge(ctx.graph, u, v) for u, v in cut],
        }
        if len(lightest) > 1:
            plan["equal_cuts"] = [
                {"from": u, "to": v} for u, v in lightest[1 : _MAX_EQUAL_CUTS + 1]
            ]
        evidence: dict[str, Any] = {
            "cycle_size": size,
            "edge_count": len(edges),
            "cut_count": len(cut),
        }
        blast_radius = {"files": list(members), "file_count": size}
        # A short cut on a small cycle is the cleanest, highest-confidence
        # break; a sprawling component with many back-edges is murkier.
        confidence = "high" if len(cut) == 1 and size <= 4 else "medium"
        label = f"cycle[{size}]"
        if not between_folders(members):
            # Few of these are worth a change: a package and its own modules, a
            # class and its builder. Still reported, never as a cut to make.
            confidence = "low"
            plan["inside_folder"] = evidence["inside_folder"] = True
            label = f"{label} ({_INSIDE_LABEL})"
        cut_label = ", ".join(f"{_basename(u)}->{_basename(v)}" for u, v in cut)
        return [
            RefactoringSuggestion(
                refactoring_type=self.name,
                file_path=ctx.file_path,
                target_symbol=f"{label}: {cut_label}",
                line_start=None,
                line_end=None,
                plan=plan,
                evidence=evidence,
                impact_delta=0.0,
                effort_bucket=_cycle_effort(size),
                blast_radius=blast_radius,
                confidence=confidence,
                source_biomarker="",
            )
        ]


def _cycle_effort(size: int) -> str:
    """Effort scales with how many files the break touches."""
    if size <= 2:
        return "S"
    if size <= 4:
        return "M"
    if size <= 8:
        return "L"
    return "XL"
