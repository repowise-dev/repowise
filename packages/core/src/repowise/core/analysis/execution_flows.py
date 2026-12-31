"""Execution flow tracing on dependency graphs.

Identifies entry points via composite scoring, then traces call paths
via BFS to discover execution flows. Flows are classified as
intra-community or cross-community based on community assignments.
"""

from __future__ import annotations

import functools
import hashlib
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal, get_args

import structlog

from repowise.core import ids
from repowise.core.analysis import execution_graph
from repowise.core.analysis.execution_graph import (
    is_excluded_execution_path,
    is_walkable_execution_edge,
)
from repowise.core.ids import file_path_of
from repowise.core.ingestion.models import EXECUTION_EDGE_TYPES

if TYPE_CHECKING:
    import networkx as nx

log = structlog.get_logger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_MIN_ENTRY_POINT_SCORE = 0.3

# Name patterns for entry point scoring (compiled once)
TIER1_NAMES = re.compile(
    r"^(main|run|start|serve|cli|__main__|app|execute|bootstrap|init)$",
    re.IGNORECASE,
)
_TIER2_NAMES = re.compile(
    r"^(handle_|on_|dispatch_|process_|route_|do_)",
    re.IGNORECASE,
)
_TIER3_NAMES = re.compile(
    r"^(get_|create_|execute_|invoke_|fetch_|submit_|send_|post_)",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Why a trace stopped
# ---------------------------------------------------------------------------

# A trace that just ends reads as "execution ends here" whether it does or
# whether the walk ran out of things it could follow. One value per flow, first
# match wins in the order below. Closed; pinned in both directions by
# ``tests/unit/analysis/test_flow_termination_vocabulary.py``.
FlowTermination = Literal[
    # The hop budget ran out; nothing is known about what lay beyond it.
    "depth_limit",
    # The callee rows were cut before the walk saw them, so the three below —
    # which each claim *every* successor — are not available.
    "callees_truncated",
    # Every walkable successor was already on this trace: recursion or a mutual
    # call, not an end to the execution.
    "cycle",
    # Every successor sat below the confidence floor; `termination_detail`
    # carries which origins were declined.
    "confidence_filtered",
    # Every successor was in a file a flow leaves out.
    "excluded_target",
    # No outgoing execution edges were recorded. Deliberately not called a leaf: a
    # symbol whose calls we failed to resolve looks exactly like this, and
    # asserting the code has no callees is the claim we cannot make.
    "no_callees",
]

FLOW_TERMINATION_VALUES: frozenset[str] = frozenset(get_args(FlowTermination))


def classify_termination(
    *,
    hops_taken: int,
    max_depth: int,
    revisited: int,
    low_confidence: int,
    excluded: int,
    truncated: bool = False,
) -> FlowTermination:
    """Name the one thing that stopped a trace.

    Shared by both walks — the in-process one below and the query-time one in
    ``mcp_server/_graph_utils`` — so the two cannot describe one stop with
    different words. Only *truncated* is specific to the query-time walk.
    """
    if hops_taken >= max_depth:
        return "depth_limit"
    if truncated:
        return "callees_truncated"
    if revisited:
        return "cycle"
    if low_confidence:
        return "confidence_filtered"
    if excluded:
        return "excluded_target"
    return "no_callees"


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass
class FlowConfig:
    """Configuration for execution flow tracing."""

    max_depth: int = 8
    max_flows: int = 50
    min_fan_out: int = 2
    deduplicate: bool = True
    # Extra flows traced from the candidates that reach the most code, beyond
    # the ``max_flows`` that look most like entry points. The entry-point score
    # rates route handlers and commands alike, so its top ``max_flows`` can
    # miss the operations a reader cares about (`init`, `update`, an answer
    # tool) entirely; those are the ones whose calls fan out furthest.
    max_important_flows: int = 12
    # Call hops counted when measuring how much code a candidate reaches, and
    # the count at which the walk stops: reach only ranks, so past this a
    # hub is simply "large", and walking on costs time on a huge graph.
    reach_depth: int = 4
    reach_cap: int = 1000
    # Minimum number of call hops (trace nodes - 1) for a flow to be reported.
    # A single call (depth 1) is not a meaningful "flow"; the onboarding
    # "How It Works" page already gates at >= 3 trace nodes.
    min_flow_depth: int = 2


@dataclass
class ExecutionFlow:
    """A traced execution path from an entry point."""

    entry_point_id: str
    entry_point_name: str
    entry_point_score: float
    trace: list[str]
    depth: int
    crosses_community: bool
    communities_visited: list[int]
    # Required, not defaulted: a flow that cannot say why it stopped is the
    # output this field exists to replace.
    termination: FlowTermination
    # For ``confidence_filtered`` only: {resolution_origin: count}.
    termination_detail: dict[str, int] = field(default_factory=dict)
    # Distinct symbols reachable within ``FlowConfig.reach_depth`` call hops:
    # how much of the system this operation drives. See ``rank_by_importance``.
    reach: int = 0


@dataclass
class ExecutionFlowReport:
    """Summary of all traced execution flows."""

    total_entry_points_scored: int
    total_flows: int
    flows: list[ExecutionFlow]
    # {node_id: score} for *every* candidate scoring >= the entry-point
    # threshold, not just the ones that produced a traced flow. Persisted so
    # the symbol-level "entry point" indicator works for all entry points.
    entry_point_scores: dict[str, float] = field(default_factory=dict)


@functools.cache
def _tracer_code_fingerprint() -> bytes:
    """Hash of the tracer, edge-policy and id source, so an upgrade never reuses an old report."""
    digest = hashlib.sha256()
    for module_file in (__file__, execution_graph.__file__, ids.__file__):
        digest.update(Path(module_file).read_bytes())
    return digest.digest()


def execution_flow_signature(graph: nx.DiGraph, community_map: dict[str, int]) -> str:
    """Digest of everything a default-config trace reads; equal digests trace equal reports.

    Each node's scoring attributes and community, and each execution edge with
    whether it is walkable (plus the origin of one that is not, which
    ``termination_detail`` counts). Hashed in graph order because ties in
    scoring and successor order fall to insertion order.
    """
    h = hashlib.sha256(_tracer_code_fingerprint())
    # ``is_excluded_node`` over the plain dicts: this runs for every node.
    nodes = dict(graph.nodes(data=True))
    for node_id, d in nodes.items():
        file_path = d.get("file_path") or file_path_of(node_id) or ""
        is_test = nodes[file_path].get("is_test") if file_path in nodes else None
        row = (
            node_id,
            d.get("node_type"),
            d.get("kind"),
            d.get("file_path"),
            d.get("visibility"),
            d.get("name"),
            bool(d.get("is_entry_point")),
            is_excluded_execution_path(file_path, is_test=is_test),
            community_map.get(node_id),
        )
        h.update(repr(row).encode("utf-8", "replace"))
    h.update(b"\x01")
    for u, out in graph.adjacency():
        for v, d in out.items():
            edge_type = d.get("edge_type")
            if edge_type not in EXECUTION_EDGE_TYPES:
                continue
            origin = d.get("resolution_origin")
            walkable = is_walkable_execution_edge(edge_type, origin, d.get("confidence"))
            row = (u, v, edge_type, walkable, None if walkable else origin or "unlabelled")
            h.update(repr(row).encode("utf-8", "replace"))
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Entry point scoring
# ---------------------------------------------------------------------------


def build_call_degree_maps(
    graph: nx.DiGraph,
) -> tuple[dict[str, int], dict[str, int]]:
    """Precompute call-edge in/out degree per node in a single edge pass.

    Replaces repeated per-node ``out_edges``/``in_edges`` rescans (which made
    scoring and successor ordering O(nodes x degree)) with O(1) lookups.
    """
    out_deg: dict[str, int] = defaultdict(int)
    in_deg: dict[str, int] = defaultdict(int)
    for u, v, d in graph.edges(data=True):
        # A recursive call is no caller: it must not lower an entry point's score.
        if u != v and is_walkable_execution_edge(
            d.get("edge_type"), d.get("resolution_origin"), d.get("confidence")
        ):
            out_deg[u] += 1
            in_deg[v] += 1
    return out_deg, in_deg


def is_excluded_node(graph: nx.DiGraph, node_id: str) -> bool:
    """True if the node sits in a file a flow leaves out.

    The file node's stored ``is_test`` decides for tests. Only symbol nodes
    carry ``file_path``: a file node's id is its path, and an unresolved call
    target has only its bare name.
    """
    data = graph.nodes.get(node_id, {})
    file_path = data.get("file_path") or file_path_of(node_id) or ""
    is_test = graph.nodes.get(file_path, {}).get("is_test")
    return is_excluded_execution_path(file_path, is_test=is_test)


def _score_entry_point(
    node_id: str,
    graph: nx.DiGraph,
    community_map: dict[str, int],
    out_deg: dict[str, int],
    in_deg: dict[str, int],
) -> float:
    """Score a symbol as a potential entry point. Returns 0.0-1.0."""
    data = graph.nodes.get(node_id, {})

    # Skip external nodes and files a flow leaves out
    if data.get("node_type") == "external":
        return 0.0
    if is_excluded_node(graph, node_id):
        return 0.0

    # Signal 1: Fan-out ratio (weight 0.35)
    out_calls = out_deg.get(node_id, 0)
    in_calls = in_deg.get(node_id, 0)
    total = in_calls + out_calls + 1
    fan_out_signal = out_calls / total

    # Signal 2: In-degree threshold (weight 0.25)
    if in_calls == 0:
        in_degree_signal = 1.0
    elif in_calls == 1:
        in_degree_signal = 0.5
    else:
        in_degree_signal = 0.0

    # Signal 3: Visibility (weight 0.20)
    visibility = data.get("visibility", "public")
    if visibility == "public":
        visibility_signal = 1.0
    elif visibility == "protected":
        visibility_signal = 0.3
    else:
        visibility_signal = 0.0

    # Signal 4: Name pattern (weight 0.15)
    name = data.get("name", "")
    if TIER1_NAMES.match(name):
        name_signal = 1.0
    elif _TIER2_NAMES.match(name):
        name_signal = 0.7
    elif _TIER3_NAMES.match(name):
        name_signal = 0.4
    else:
        name_signal = 0.1

    # Signal 5: Framework entry point hint (weight 0.05)
    # Check if the containing file is marked as an entry point
    file_node_data = graph.nodes.get(data.get("file_path") or "", {})
    framework_signal = 1.0 if file_node_data.get("is_entry_point", False) else 0.0

    score = (
        0.35 * fan_out_signal
        + 0.25 * in_degree_signal
        + 0.20 * visibility_signal
        + 0.15 * name_signal
        + 0.05 * framework_signal
    )

    return round(score, 4)


# ---------------------------------------------------------------------------
# BFS tracing
# ---------------------------------------------------------------------------


@dataclass
class _Successors:
    """Walkable call targets, and what was dropped to get there."""

    walkable: list[str]
    low_confidence: Counter  # resolution_origin -> count
    excluded: int


def call_successors(
    node_id: str,
    graph: nx.DiGraph,
    out_deg: dict[str, int],
) -> _Successors:
    """Get outgoing call targets, sorted by out-degree descending.

    Files a flow leaves out are dropped so traces stay on production code
    even when an execution edge mis-resolves to a test fake (e.g. a fake
    ``fetchall`` in a unit test).
    """
    successors = []
    low_confidence: Counter = Counter()
    excluded = 0
    for _, target, d in graph.out_edges(node_id, data=True):
        edge_type = d.get("edge_type")
        # Mentions (references, type_use, …) are not execution edges. Skip them
        # without counting — confidence_filtered means a walkable-type successor
        # failed the origin/confidence floor, not "this edge is the wrong kind".
        if edge_type not in EXECUTION_EDGE_TYPES:
            continue
        if not is_walkable_execution_edge(
            edge_type, d.get("resolution_origin"), d.get("confidence")
        ):
            low_confidence[d.get("resolution_origin") or "unlabelled"] += 1
            continue
        if is_excluded_node(graph, target):
            excluded += 1
            continue
        successors.append(target)

    # Sort by out-degree descending to follow primary execution path.
    successors.sort(key=lambda n: out_deg.get(n, 0), reverse=True)
    return _Successors(successors, low_confidence, excluded)


def _bfs_trace(
    entry_id: str,
    graph: nx.DiGraph,
    community_map: dict[str, int],
    config: FlowConfig,
    out_deg: dict[str, int],
) -> ExecutionFlow | None:
    """Trace from an entry point following reliable execution edges.

    Follows the highest-fan-out successor at each step to build
    the primary execution path.
    """
    data = graph.nodes.get(entry_id, {})
    entry_name = data.get("name", entry_id.split("::")[-1] if "::" in entry_id else entry_id)

    visited: set[str] = {entry_id}
    trace: list[str] = [entry_id]
    current = entry_id

    successors = _Successors([], Counter(), 0)
    for _ in range(config.max_depth):
        successors = call_successors(current, graph, out_deg)
        # Pick the first unvisited successor (highest fan-out)
        next_node = None
        for s in successors.walkable:
            if s not in visited:
                next_node = s
                break

        if next_node is None:
            break

        visited.add(next_node)
        trace.append(next_node)
        current = next_node

    # `successors` holds the iteration that found nothing, which is what
    # stopped the walk. When the hop budget ran out instead, that iteration did
    # find one — `classify_termination` reports the budget before reading it.
    termination = classify_termination(
        hops_taken=len(trace) - 1,
        max_depth=config.max_depth,
        revisited=len(successors.walkable),
        low_confidence=sum(successors.low_confidence.values()),
        excluded=successors.excluded,
    )

    # Need at least 2 nodes for a meaningful trace
    if len(trace) < 2:
        return None

    # Determine communities visited
    communities_seen: list[int] = []
    seen_cids: set[int] = set()
    for node in trace:
        cid = community_map.get(node, -1)
        if cid not in seen_cids:
            seen_cids.add(cid)
            communities_seen.append(cid)

    crosses = len(seen_cids) > 1

    return ExecutionFlow(
        entry_point_id=entry_id,
        entry_point_name=entry_name,
        entry_point_score=0.0,  # filled by caller
        trace=trace,
        depth=len(trace) - 1,
        crosses_community=crosses,
        communities_visited=communities_seen,
        termination=termination,
        termination_detail=(
            dict(successors.low_confidence) if termination == "confidence_filtered" else {}
        ),
    )


# ---------------------------------------------------------------------------
# Importance
# ---------------------------------------------------------------------------


def reach_set(
    entry_id: str,
    graph: nx.DiGraph,
    out_deg: dict[str, int],
    depth: int,
    memo: dict[str, list[str]],
    cap: int | None = None,
) -> frozenset[str]:
    """The symbols reachable from *entry_id* within *depth* walkable call hops.

    *entry_id* is included. *memo* holds each node's walkable successors across
    calls: candidates share most of their callees, so one run over all of them
    reads each node once. With *cap*, the walk stops once it has seen more.
    """
    seen = {entry_id}
    frontier = [entry_id]
    for _ in range(depth):
        if cap is not None and len(seen) > cap:
            break
        reached: list[str] = []
        for node in frontier:
            if node not in memo:
                memo[node] = call_successors(node, graph, out_deg).walkable
            new = [target for target in memo[node] if target not in seen]
            seen.update(new)
            reached.extend(new)
        frontier = reached
    return frozenset(seen)


def _reach(
    entry_id: str,
    graph: nx.DiGraph,
    out_deg: dict[str, int],
    depth: int,
    memo: dict[str, list[str]],
    cap: int,
) -> int:
    """How many symbols :func:`reach_set` finds past *entry_id*, at most *cap*."""
    return min(len(reach_set(entry_id, graph, out_deg, depth, memo, cap)) - 1, cap)


def rank_by_importance(flows: Iterable[ExecutionFlow]) -> list[ExecutionFlow]:
    """*flows* ordered for a reader: the operations that drive the most code first.

    The one ordering every documentation page uses to pick "the" flow to draw
    or walk through. ``entry_point_score`` says how much a symbol looks like an
    entry point, not how much it matters: a niche command and the main update
    command both score about 0.8, while the update command reaches five times
    as much code. Score and id break ties so the order is total.
    """
    return sorted(
        flows,
        key=lambda f: (
            -getattr(f, "reach", 0),
            -float(getattr(f, "entry_point_score", 0.0) or 0.0),
            str(getattr(f, "entry_point_id", "")),
        ),
    )


# ---------------------------------------------------------------------------
# Deduplication
# ---------------------------------------------------------------------------


def _deduplicate_flows(flows: list[ExecutionFlow]) -> list[ExecutionFlow]:
    """Remove flows that share the same first 3 trace nodes, keeping the longest."""
    if not flows:
        return []

    # Group by prefix key (first 3 nodes or full trace if shorter)
    groups: dict[tuple[str, ...], ExecutionFlow] = {}
    for flow in flows:
        key = tuple(flow.trace[:3])
        existing = groups.get(key)
        if existing is None or len(flow.trace) > len(existing.trace):
            groups[key] = flow

    return list(groups.values())


# ---------------------------------------------------------------------------
# Main public function
# ---------------------------------------------------------------------------


def _scored_candidates(
    graph: nx.DiGraph,
    community_map: dict[str, int],
    config: FlowConfig,
    out_deg: dict[str, int],
    in_deg: dict[str, int],
) -> list[tuple[str, float]]:
    """Functions and methods with enough fan-out, scored as entry points, best first."""
    candidates: list[tuple[str, float]] = []
    for node_id, data in graph.nodes(data=True):
        if data.get("node_type") != "symbol" or data.get("kind", "") not in ("function", "method"):
            continue
        # Must have minimum fan-out to be interesting
        if out_deg.get(node_id, 0) < config.min_fan_out:
            continue
        score = _score_entry_point(node_id, graph, community_map, out_deg, in_deg)
        if score >= _MIN_ENTRY_POINT_SCORE:
            candidates.append((node_id, score))
    candidates.sort(key=lambda x: -x[1])
    return candidates


def _candidates_to_trace(
    candidates: list[tuple[str, float]], reach: dict[str, int], config: FlowConfig
) -> list[tuple[str, float]]:
    """The ``max_flows`` best-scored candidates, then up to ``max_important_flows``
    of the rest by reach (score, then id, breaking ties)."""
    chosen = candidates[: config.max_flows]
    taken = {node_id for node_id, _ in chosen}
    by_reach = sorted(
        (c for c in candidates if c[0] not in taken), key=lambda c: (-reach[c[0]], -c[1], c[0])
    )
    return chosen + by_reach[: config.max_important_flows]


def trace_execution_flows(
    graph: nx.DiGraph,
    community_map: dict[str, int],
    config: FlowConfig | None = None,
) -> ExecutionFlowReport:
    """Trace execution flows from top-scored entry points.

    Args:
        graph: The full dependency graph with symbol nodes and execution edges.
        community_map: {node_id: community_id} from community detection.
        config: Optional flow tracing configuration.

    Returns:
        ExecutionFlowReport with traced flows sorted by entry point score.
    """
    if config is None:
        config = FlowConfig()

    if graph.number_of_nodes() == 0:
        return ExecutionFlowReport(
            total_entry_points_scored=0,
            total_flows=0,
            flows=[],
        )

    out_deg, in_deg = build_call_degree_maps(graph)

    candidates = _scored_candidates(graph, community_map, config, out_deg, in_deg)

    # Every scored candidate is a persistable entry point, independent of
    # whether it produced a long enough trace below.
    entry_point_scores = {node_id: score for node_id, score in candidates}

    memo: dict[str, list[str]] = {}
    reach = {
        node_id: _reach(node_id, graph, out_deg, config.reach_depth, memo, config.reach_cap)
        for node_id, _ in candidates
    }
    top_candidates = _candidates_to_trace(candidates, reach, config)

    # Trace from each candidate
    flows: list[ExecutionFlow] = []
    for node_id, score in top_candidates:
        flow = _bfs_trace(node_id, graph, community_map, config, out_deg)
        if flow is not None and flow.depth >= config.min_flow_depth:
            flow.entry_point_score = score
            flow.reach = reach[node_id]
            flows.append(flow)

    # Deduplicate
    if config.deduplicate:
        before = len(flows)
        flows = _deduplicate_flows(flows)
        deduped = before - len(flows)
    else:
        deduped = 0

    # Sort by score descending
    flows.sort(key=lambda f: -f.entry_point_score)

    log.info(
        "execution_flows_traced",
        candidates_scored=len(candidates),
        traced=len(flows),
        deduplicated=deduped,
    )

    return ExecutionFlowReport(
        total_entry_points_scored=len(candidates),
        total_flows=len(flows),
        flows=flows,
        entry_point_scores=entry_point_scores,
    )
