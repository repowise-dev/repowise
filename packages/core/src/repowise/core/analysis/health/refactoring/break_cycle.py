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

A cycle spans files, so — like Extract Helper — the suggestion is emitted
only from the **canonical anchor** (the lexicographically smallest member),
so one cycle yields one suggestion, not one per file.
"""

from __future__ import annotations

from typing import Any

from ....ingestion.cycles import between_folders, cycle_edges
from ....ingestion.symbol_identity import file_of_symbol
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

_HERITAGE_EDGE_TYPES = frozenset({"extends", "implements"})


def _symbol_heritage_edges(
    graph: Any, sym_u: str, source_file: str, member_set: set[str]
) -> set[tuple[str, str]]:
    """Return member file edges backed by ``extends`` / ``implements`` from *sym_u*."""
    if sym_u not in graph:
        return set()
    found: set[tuple[str, str]] = set()
    for _, sym_v, d_sym in graph.out_edges(sym_u, data=True):
        if d_sym.get("edge_type") not in _HERITAGE_EDGE_TYPES:
            continue
        v = graph.nodes.get(sym_v, {}).get("file_path") or file_of_symbol(sym_v)
        if v in member_set and v != source_file:
            found.add((source_file, v))
    return found


def _is_heritage_file_edge(graph: Any, u: str, v: str) -> bool:
    """Return whether file edge ``(u, v)`` carries a persisted or in-memory heritage mark."""
    data = graph.get_edge_data(u, v) or {}
    if data.get("heritage"):
        return True
    return data.get("edge_type") == "type_use" and data.get("origin") in _HERITAGE_EDGE_TYPES


def _uncuttable_edges(
    graph: Any, members: tuple[str, ...], edges: list[tuple[str, str]]
) -> set[tuple[str, str]]:
    """Return file-level edges backed by ``extends`` / ``implements`` relations."""
    member_set = set(members)
    uncuttable: set[tuple[str, str]] = {
        (u, v) for u, v in edges if _is_heritage_file_edge(graph, u, v)
    }
    for u in members:
        if u not in graph:
            continue
        for _, sym_u, d_def in graph.out_edges(u, data=True):
            if d_def.get("edge_type") == "defines":
                uncuttable.update(_symbol_heritage_edges(graph, sym_u, u, member_set))
    return uncuttable


def _build_mfas_graph(
    nodes: list[str],
    edges: list[tuple[str, str]],
    uncuttable: set[tuple[str, str]] | frozenset[tuple[str, str]],
) -> tuple[
    dict[str, set[str]],
    dict[str, set[str]],
    dict[str, set[str]],
    dict[str, set[str]],
    dict[str, set[str]],
    dict[str, set[str]],
]:
    """Partition member-member edges into full, cuttable, and uncuttable adjacencies."""
    adj_out: dict[str, set[str]] = {n: set() for n in nodes}
    adj_in: dict[str, set[str]] = {n: set() for n in nodes}
    cut_out: dict[str, set[str]] = {n: set() for n in nodes}
    cut_in: dict[str, set[str]] = {n: set() for n in nodes}
    uncut_out: dict[str, set[str]] = {n: set() for n in nodes}
    uncut_in: dict[str, set[str]] = {n: set() for n in nodes}
    node_set = set(nodes)

    for u, v in edges:
        if u not in node_set or v not in node_set or u == v:
            continue
        adj_out[u].add(v)
        adj_in[v].add(u)
        if (u, v) in uncuttable:
            uncut_out[u].add(v)
            uncut_in[v].add(u)
        else:
            cut_out[u].add(v)
            cut_in[v].add(u)
    for u, v in uncuttable:
        if u not in node_set or v not in node_set or u == v:
            continue
        adj_out[u].add(v)
        adj_in[v].add(u)
        uncut_out[u].add(v)
        uncut_in[v].add(u)
        cut_out[u].discard(v)
        cut_in[v].discard(u)
    return adj_out, adj_in, cut_out, cut_in, uncut_out, uncut_in


def _peel_mfas_extremes(
    remaining: set[str],
    adj_out: dict[str, set[str]],
    adj_in: dict[str, set[str]],
    s1: list[str],
    s2: list[str],
) -> None:
    """Move all sinks to *s2* and all sources to *s1* until none remain."""
    progressed = True
    while progressed:
        progressed = False
        for n in sorted(remaining):
            if not (adj_out[n] & remaining):  # sink → prepend to s2
                s2.insert(0, n)
                remaining.discard(n)
                progressed = True
        for n in sorted(remaining):
            if n in remaining and not (adj_in[n] & remaining):  # source → append to s1
                s1.append(n)
                remaining.discard(n)
                progressed = True


def _pick_mfas_node(
    remaining: set[str],
    cut_out: dict[str, set[str]],
    cut_in: dict[str, set[str]],
    uncut_out: dict[str, set[str]],
    uncut_in: dict[str, set[str]],
) -> tuple[str, bool] | None:
    """Choose the next node and whether to place it on the source side (``True``)."""
    ordered_rem = sorted(remaining)
    eligible_s1 = [n for n in ordered_rem if not (uncut_in[n] & remaining)]
    if not eligible_s1:
        return None

    def _delta(n: str) -> int:
        return len(cut_out[n] & remaining) - len(cut_in[n] & remaining)

    best_s1 = max(eligible_s1, key=_delta)
    score_s1 = _delta(best_s1)
    eligible_s2 = [n for n in ordered_rem if not (uncut_out[n] & remaining)]
    if eligible_s2:
        best_s2 = max(eligible_s2, key=lambda n: -_delta(n))
        if -_delta(best_s2) > score_s1:
            return best_s2, False
    return best_s1, True


def _greedy_mfas(
    members: tuple[str, ...],
    edges: list[tuple[str, str]],
    *,
    uncuttable: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset(),
) -> list[tuple[str, str]]:
    """Approximate the minimum feedback arc set with the greedy ordering heuristic.

    Returns the backward edges of a greedy linear ordering — a small set whose
    removal makes the component acyclic. Deterministic: every choice breaks
    ties on sorted node order, so the same cycle always yields the same cut.
    Edges in *uncuttable* are constrained to remain forward; if *uncuttable*
    itself contains a cycle, no valid cut exists and ``[]`` is returned.
    """
    nodes = list(members)
    adj_out, adj_in, cut_out, cut_in, uncut_out, uncut_in = _build_mfas_graph(
        nodes, edges, uncuttable
    )
    remaining = set(nodes)
    s1: list[str] = []  # sources side (front of the ordering)
    s2: list[str] = []  # sinks side (back of the ordering)

    while remaining:
        _peel_mfas_extremes(remaining, adj_out, adj_in, s1, s2)
        if not remaining:
            break
        choice = _pick_mfas_node(remaining, cut_out, cut_in, uncut_out, uncut_in)
        if choice is None:
            # An uncuttable heritage cycle cannot be broken by cutting edges.
            return []
        node, to_front = choice
        if to_front:
            s1.append(node)
        else:
            s2.insert(0, node)
        remaining.discard(node)

    pos = {n: i for i, n in enumerate(s1 + s2)}
    cut = [(u, v) for (u, v) in edges if u in pos and v in pos and pos[u] > pos[v]]
    return sorted(set(cut))


def _is_acyclic(members: tuple[str, ...], edges: list[tuple[str, str]]) -> bool:
    """Return True when the directed graph on *members* with *edges* has no cycle."""
    return not _greedy_mfas(members, edges)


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


def _weight(graph: Any, u: str, v: str) -> tuple[bool, int]:
    """How much hangs on the link; a whole-module import comes last."""
    names = _names(graph, u, v)
    return (not names, len(names))


def _lightest_cuts(
    graph: Any,
    members: tuple[str, ...],
    edges: list[tuple[str, str]],
    *,
    uncuttable: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset(),
) -> list[tuple[str, str]]:
    """The links that each open the loop alone and import the fewest names, sorted.

    Respects *uncuttable* heritage edges. Empty when *uncuttable* itself
    contains a cycle or when no single eligible link opens the cycle.
    """
    if uncuttable and not _is_acyclic(members, list(uncuttable)):
        return []
    alone = [
        e
        for e in edges
        if e not in uncuttable and _is_acyclic(members, [x for x in edges if x != e])
    ]
    if not alone:
        return []
    least = min(_weight(graph, *e) for e in alone)
    return [e for e in alone if _weight(graph, *e) == least]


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
        uncuttable = _uncuttable_edges(ctx.graph, members, edges)
        lightest = _lightest_cuts(ctx.graph, members, edges, uncuttable=uncuttable)
        cut = lightest[:1] or _greedy_mfas(members, edges, uncuttable=uncuttable)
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
