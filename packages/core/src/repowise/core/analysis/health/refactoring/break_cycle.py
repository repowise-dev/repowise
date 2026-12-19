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
components real import cycles form.

A cycle spans files, so — like Extract Helper — the suggestion is emitted
only from the **canonical anchor** (the lexicographically smallest member),
so one cycle yields one suggestion, not one per file.
"""

from __future__ import annotations

from typing import Any

from repowise.core.ingestion.symbol_identity import file_of_symbol

from .graph_signals import cycle_edges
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

# Languages that compile files referencing each other in one pass, so a cycle
# whose files all sit in one directory (a JVM package, a C# folder that is
# conventionally one namespace, a Rust module directory) is real but idiomatic:
# a class and its builder, two entities that point at each other. It is still
# reported, at low confidence and labelled as such, not as a cut to make.
_SAME_DIRECTORY_IDIOM_LANGUAGES = frozenset({"java", "kotlin", "scala", "csharp", "rust"})
_IDIOM_LABEL = "same directory, idiomatic"

_HERITAGE_EDGE_TYPES = frozenset({"extends", "implements"})
_CODE_SYMBOL_EDGE_TYPES = frozenset({"calls", "references", "extends", "implements"})
_DOC_ONLY_WEIGHT = 1
_CODE_EDGE_WEIGHT = 10


def _classify_cycle_edges(
    graph: Any,
    members: tuple[str, ...],
    edges: list[tuple[str, str]],
) -> tuple[dict[tuple[str, str], int], set[tuple[str, str]]]:
    """Return ``(weights, uncuttable)`` for *edges* inside *members*."""
    member_set = set(members)
    uncuttable: set[tuple[str, str]] = set()
    code_pairs: set[tuple[str, str]] = set()

    for u in members:
        if u not in graph:
            continue
        for _u, sym_u, d_def in graph.out_edges(u, data=True):
            if d_def.get("edge_type") != "defines" or sym_u not in graph:
                continue
            for _su, sym_v, d_sym in graph.out_edges(sym_u, data=True):
                et = d_sym.get("edge_type")
                if et not in _CODE_SYMBOL_EDGE_TYPES:
                    continue
                v_node = graph.nodes[sym_v] if sym_v in graph else None
                v = (v_node.get("file_path") if v_node is not None else None) or file_of_symbol(
                    sym_v
                )
                if v not in member_set or v == u:
                    continue
                code_pairs.add((u, v))
                if et in _HERITAGE_EDGE_TYPES:
                    uncuttable.add((u, v))

    weights: dict[tuple[str, str], int] = {}
    for u, v in edges:
        data = graph.get_edge_data(u, v) or {}
        if data.get("edge_type") == "type_use" and data.get("origin") in _HERITAGE_EDGE_TYPES:
            uncuttable.add((u, v))
        if (
            data.get("edge_type") == "imports"
            and data.get("doc_only")
            and (u, v) not in code_pairs
            and (u, v) not in uncuttable
        ):
            weights[(u, v)] = _DOC_ONLY_WEIGHT
        else:
            weights[(u, v)] = _CODE_EDGE_WEIGHT
    return weights, uncuttable


def _greedy_mfas(
    members: tuple[str, ...],
    edges: list[tuple[str, str]],
    *,
    weights: dict[tuple[str, str], int] | None = None,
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
    adj_out: dict[str, set[str]] = {n: set() for n in nodes}
    adj_in: dict[str, set[str]] = {n: set() for n in nodes}
    cut_out: dict[str, set[str]] = {n: set() for n in nodes}
    cut_in: dict[str, set[str]] = {n: set() for n in nodes}
    uncut_out: dict[str, set[str]] = {n: set() for n in nodes}
    uncut_in: dict[str, set[str]] = {n: set() for n in nodes}
    node_set = set(nodes)
    edge_weights = weights or {}

    for u, v in edges:
        if u in node_set and v in node_set and u != v:
            adj_out[u].add(v)
            adj_in[v].add(u)
            if (u, v) in uncuttable:
                uncut_out[u].add(v)
                uncut_in[v].add(u)
            else:
                cut_out[u].add(v)
                cut_in[v].add(u)
    for u, v in uncuttable:
        if u in node_set and v in node_set and u != v:
            adj_out[u].add(v)
            adj_in[v].add(u)
            uncut_out[u].add(v)
            uncut_in[v].add(u)
            cut_out[u].discard(v)
            cut_in[v].discard(u)

    remaining = set(nodes)
    s1: list[str] = []  # sources side (front of the ordering)
    s2: list[str] = []  # sinks side (back of the ordering)

    def _out_deg(n: str) -> int:
        return len(adj_out[n] & remaining)

    def _in_deg(n: str) -> int:
        return len(adj_in[n] & remaining)

    def _cut_out_weight(n: str) -> int:
        return sum(edge_weights.get((n, v), 1) for v in cut_out[n] & remaining)

    def _cut_in_weight(n: str) -> int:
        return sum(edge_weights.get((u, n), 1) for u in cut_in[n] & remaining)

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
            ordered_rem = sorted(remaining)
            eligible_s1 = [n for n in ordered_rem if not (uncut_in[n] & remaining)]
            if not eligible_s1:
                # An uncuttable heritage cycle cannot be broken by cutting edges.
                return []
            # Pick the node most "source-like" (or "sink-like" if strictly better)
            # among nodes whose placement preserves every uncuttable edge;
            # lexicographic tie-break keeps the ordering deterministic.
            best_s1 = max(eligible_s1, key=lambda n: _cut_out_weight(n) - _cut_in_weight(n))
            score_s1 = _cut_out_weight(best_s1) - _cut_in_weight(best_s1)
            eligible_s2 = [n for n in ordered_rem if not (uncut_out[n] & remaining)]
            if eligible_s2:
                best_s2 = max(eligible_s2, key=lambda n: _cut_in_weight(n) - _cut_out_weight(n))
                score_s2 = _cut_in_weight(best_s2) - _cut_out_weight(best_s2)
                if score_s2 > score_s1:
                    s2.insert(0, best_s2)
                    remaining.discard(best_s2)
                    continue
            s1.append(best_s1)
            remaining.discard(best_s1)

    ordering = s1 + s2
    pos = {n: i for i, n in enumerate(ordering)}
    # Backward edges (target earlier than source in the ordering) are the cut.
    # Both endpoints are always in ``pos`` (the ordering covers every member and
    # ``edges`` is restricted to member-member edges) — the explicit membership
    # check keeps a malformed edge from silently yielding an incomplete cut.
    cut = [(u, v) for (u, v) in edges if u in pos and v in pos and pos[u] > pos[v]]
    return sorted(set(cut))


def _split_path(path: str) -> tuple[str, str]:
    """``(directory, basename)`` of a repo path, either separator."""
    head, _, tail = path.replace("\\", "/").rpartition("/")
    return head, tail


def _basename(path: str) -> str:
    return _split_path(path)[1]


def _same_directory_idiom(language: str, members: tuple[str, ...]) -> bool:
    """Whether every member sits in one directory of an idiom language."""
    if language not in _SAME_DIRECTORY_IDIOM_LANGUAGES:
        return False
    return len({_split_path(m)[0] for m in members}) == 1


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
        weights, uncuttable = _classify_cycle_edges(ctx.graph, members, edges)
        cut = _greedy_mfas(members, edges, weights=weights, uncuttable=uncuttable)
        if not cut or len(cut) > _MAX_CUT_EDGES:
            return []

        size = len(members)
        plan = {
            "cycle": list(members),
            "cut_edges": [{"from": u, "to": v} for u, v in cut],
        }
        evidence = {
            "cycle_size": size,
            "edge_count": len(edges),
            "cut_count": len(cut),
        }
        blast_radius = {"files": list(members), "file_count": size}
        # A short cut on a small cycle is the cleanest, highest-confidence
        # break; a sprawling component with many back-edges is murkier.
        confidence = "high" if len(cut) == 1 and size <= 4 else "medium"
        label = f"cycle[{size}]"
        if _same_directory_idiom(ctx.language, members):
            confidence = "low"
            plan["idiom"] = evidence["idiom"] = "same_directory"
            label = f"{label} ({_IDIOM_LABEL})"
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
