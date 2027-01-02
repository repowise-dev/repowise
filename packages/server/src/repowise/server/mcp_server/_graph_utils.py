"""Shared graph query utilities used by both MCP tools and REST routers.

This module avoids duplicating BFS trace logic and community-meta parsing
across `tool_flows.py` and `routers/graph.py`.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Collection
from typing import Any

from sqlalchemy import select

from repowise.core.analysis.communities import has_community
from repowise.core.analysis.execution_flows import FlowTermination, classify_termination
from repowise.core.analysis.execution_graph import (
    is_excluded_execution_path,
    is_walkable_execution_edge,
)
from repowise.core.exclusion import node_is_excluded
from repowise.core.ingestion.models import EXECUTION_EDGE_TYPES
from repowise.core.ingestion.symbol_identity import file_of_symbol
from repowise.core.persistence.crud import get_graph_nodes_by_ids
from repowise.core.persistence.models import GraphEdge, GraphNode
from repowise.server._test_flags import FileTestFlags
from repowise.server.mcp_server._graph_files import graph_file_tests
from repowise.server.mcp_server._helpers import fetch_allowed_edges

# Callee rows per hop; a stop behind this cut is an unknown, not a leaf.
_CALLEE_FETCH_LIMIT = 20


def _node_id_is_excluded(node_id: str, flags: FileTestFlags) -> bool:
    """True if a ``path::Name`` node id lives in a test/demo/fixture path.

    Uses the same pattern as the core entry-point scorer so server-side
    traces never wander into test fakes that a mis-resolved execution edge points
    at (e.g. a fake ``fetchall``).
    """
    path = file_of_symbol(node_id)
    return is_excluded_execution_path(path, is_test=flags.get(path))


def parse_community_meta(node: GraphNode) -> dict[str, Any]:
    """Safely parse ``community_meta_json`` from a GraphNode."""
    try:
        return json.loads(node.community_meta_json or "{}")
    except (json.JSONDecodeError, TypeError):
        return {}


def community_label(node: GraphNode) -> str:
    """Extract human-readable community label, falling back to 'cluster_N'."""
    meta = parse_community_meta(node)
    return meta.get("label") or f"cluster_{node.community_id}"


def community_cohesion(node: GraphNode) -> float:
    """Extract cohesion score from community_meta_json."""
    meta = parse_community_meta(node)
    return float(meta.get("cohesion", 0.0) or 0.0)


def community_conductance(node: GraphNode) -> float | None:
    """Conductance from community_meta_json; ``None`` on an older index."""
    meta = parse_community_meta(node)
    value = meta.get("conductance")
    return float(value) if value is not None else None


def entry_point_score(node: GraphNode) -> float:
    """Extract entry_point_score from community_meta_json (symbol nodes only)."""
    meta = parse_community_meta(node)
    return float(meta.get("entry_point_score", 0.0) or 0.0)


def percentile_rank(value: float, all_values: list[float]) -> int:
    """Compute the percentile rank (0-100) of *value* within *all_values*."""
    if not all_values:
        return 0
    count_below = sum(1 for v in all_values if v < value)
    return round(100.0 * count_below / len(all_values))


async def _fan_out(session: Any, repo_id: str, node_ids: Collection[str]) -> Counter[str]:
    """How many calls a walk could follow out of each of *node_ids*."""
    stmt = select(
        GraphEdge.source_node_id,
        GraphEdge.target_node_id,
        GraphEdge.edge_type,
        GraphEdge.resolution_origin,
        GraphEdge.confidence,
    ).where(
        GraphEdge.repository_id == repo_id,
        GraphEdge.source_node_id.in_(node_ids),
        GraphEdge.edge_type.in_(sorted(EXECUTION_EDGE_TYPES)),
    )
    return Counter(
        source
        for source, target, *edge in await session.execute(stmt)
        if source != target and is_walkable_execution_edge(*edge)
    )


async def bfs_trace(
    session: Any,
    repo_id: str,
    entry_id: str,
    max_depth: int,
    node_cache: dict[str, GraphNode] | None = None,
    hop_origins: dict[tuple[str, str], str] | None = None,
    termination: dict[str, Any] | None = None,
    exclude_spec: Any = None,
) -> list[str]:
    """Trace the primary execution path from *entry_id* along ``calls`` edges.

    Returns an ordered list of symbol IDs forming a single linear chain — the
    same shape the core analysis (``analysis/execution_flows``) produces for
    docs, so the MCP/REST/dashboard traces match the wiki. At each hop it
    follows the highest-confidence unvisited successor, and among equally
    confident ones the one that calls most, as the core walk does. Test/demo/fixture
    nodes and low-confidence (< 0.5) edges are skipped; a visited set keeps it
    cycle-safe.

    *hop_origins*, when given, is filled with ``{(src, dst): resolution_origin}``
    for each hop taken. Keyed by pair rather than position because callers
    filter the returned trace afterwards, and a positional list would then
    describe the wrong hops.

    *termination*, when given, is filled with ``reason`` and ``detail``.

    *exclude_spec*, when given, skips a successor in a file the repo rules
    exclude the same way as a test path, so the walk never steps through one.
    """
    if node_cache is None:
        node_cache = {}

    flags = await graph_file_tests(session, repo_id)
    trace: list[str] = [entry_id]
    visited: set[str] = {entry_id}
    current = entry_id

    revisited = 0
    low_confidence: Counter = Counter()
    excluded = 0
    truncated = False

    for _ in range(max_depth):
        # One row over the limit, so a node with exactly the limit reads as
        # uncut rather than as a stop we cannot explain.
        # The callee ranking ``get_graph_edges_for_node`` gives, read so that
        # excluded targets leave before the cut and never take a walkable
        # callee's place. The excluded rows read before the cut are kept, so a
        # node that calls only excluded files still stops as `excluded_target`.
        stmt = (
            select(GraphEdge)
            .where(
                GraphEdge.repository_id == repo_id,
                GraphEdge.source_node_id == current,
                GraphEdge.edge_type.in_(sorted(EXECUTION_EDGE_TYPES)),
            )
            .order_by(GraphEdge.confidence.desc(), GraphEdge.target_node_id, GraphEdge.edge_type)
        )
        edges = [
            e
            for (e,) in await fetch_allowed_edges(
                session,
                stmt,
                exclude_spec,
                limit=_CALLEE_FETCH_LIMIT + 1,
                endpoints=lambda row: (row[0].target_node_id,),
                keep_excluded=True,
            )
        ]
        allowed = [e for e in edges if not node_is_excluded(e.target_node_id, exclude_spec)]
        # Rows arrive most-confident first, so a tail below the floor is
        # provably unwalkable and hides nothing: only a cut whose last kept row
        # is still walkable leaves a real unknown.
        truncated = len(allowed) > _CALLEE_FETCH_LIMIT and is_walkable_execution_edge(
            allowed[_CALLEE_FETCH_LIMIT - 1].edge_type,
            allowed[_CALLEE_FETCH_LIMIT - 1].resolution_origin,
            allowed[_CALLEE_FETCH_LIMIT - 1].confidence,
        )
        if len(allowed) > _CALLEE_FETCH_LIMIT:
            cut = allowed[_CALLEE_FETCH_LIMIT]
            edges = edges[: next(i for i, e in enumerate(edges) if e is cut)]
        revisited = 0
        low_confidence = Counter()
        excluded = 0

        best: dict[str, str | None] = {}
        best_conf = -1.0
        for e in edges:
            tid = e.target_node_id
            conf = e.confidence if e.confidence is not None else 0.0
            if not is_walkable_execution_edge(e.edge_type, e.resolution_origin, e.confidence):
                low_confidence[e.resolution_origin or "unlabelled"] += 1
                continue
            if _node_id_is_excluded(tid, flags) or node_is_excluded(tid, exclude_spec):
                excluded += 1
                continue
            if tid in visited:
                revisited += 1
                continue
            if conf > best_conf:
                best_conf, best = conf, {}
            if conf == best_conf:
                best.setdefault(tid, e.resolution_origin)

        if not best:
            break
        # Type-resolved calls all share one confidence, which would leave the
        # choice to the order of the ids.
        fan_out = await _fan_out(session, repo_id, best) if len(best) > 1 else Counter()
        best_id = max(best, key=lambda nid: fan_out[nid])

        if hop_origins is not None and (best_origin := best[best_id]):
            hop_origins[(current, best_id)] = best_origin
        visited.add(best_id)
        trace.append(best_id)
        current = best_id

    if termination is not None:
        reason: FlowTermination = classify_termination(
            hops_taken=len(trace) - 1,
            max_depth=max_depth,
            revisited=revisited,
            low_confidence=sum(low_confidence.values()),
            excluded=excluded,
            truncated=truncated,
        )
        termination["reason"] = reason
        termination["detail"] = dict(low_confidence) if reason == "confidence_filtered" else {}

    return trace


async def resolve_trace_communities(
    session: Any,
    repo_id: str,
    trace: list[str],
    node_cache: dict[str, GraphNode],
) -> tuple[list[int], bool]:
    """Resolve community IDs for trace nodes.

    Returns ``(communities_visited, crosses_community)``.
    """
    missing = [nid for nid in trace if nid not in node_cache]
    if missing:
        batch = await get_graph_nodes_by_ids(session, repo_id, missing)
        node_cache.update(batch)

    communities_visited: list[int] = []
    seen: set[int] = set()
    for nid in trace:
        n = node_cache.get(nid)
        cid = n.community_id if n else 0
        if has_community(cid) and cid not in seen:
            seen.add(cid)
            communities_visited.append(cid)

    return communities_visited, len(communities_visited) > 1


def build_visual_context(
    graph: Any,
    source: str,
    target: str,
    nodes: Collection[Any],
    nx: Any,
) -> dict:
    """What the REST and MCP path lookups answer when no directed path exists."""
    # graph_views imports this module.
    from repowise.server.services.graph_views import shortest_dependency_path

    node_meta = {n.node_id: n for n in nodes}
    context: dict[str, Any] = {}

    # --- Reverse path check ---
    try:
        reverse = shortest_dependency_path(graph, target, source)
        other_way = f"The dependency flows the other way. {reverse.guess_note}".rstrip()
        context["reverse_path"] = {
            "exists": True,
            "path": reverse.nodes,
            "distance": len(reverse.nodes) - 1,
            "note": f"A path exists in the reverse direction ({target} -> {source}). {other_way}",
        }
    except nx.NetworkXNoPath:
        context["reverse_path"] = {"exists": False}

    # --- Nearest common ancestors (via undirected graph) ---
    undirected = graph.to_undirected()
    source_reachable = set(nx.single_source_shortest_path_length(undirected, source))
    target_reachable = set(nx.single_source_shortest_path_length(undirected, target))
    common = source_reachable & target_reachable
    common.discard(source)
    common.discard(target)

    if common:
        source_dist = nx.single_source_shortest_path_length(undirected, source)
        target_dist = nx.single_source_shortest_path_length(undirected, target)
        scored = [(node, source_dist[node] + target_dist[node]) for node in common]
        scored.sort(key=lambda x: x[1])
        context["nearest_common_ancestors"] = [
            {
                "node": node,
                "distance_from_source": source_dist[node],
                "distance_from_target": target_dist[node],
            }
            for node, _ in scored[:5]
        ]
    else:
        context["nearest_common_ancestors"] = []

    # --- Shared neighbors (direct) ---
    source_neighbors = set(graph.predecessors(source)) | set(graph.successors(source))
    target_neighbors = set(graph.predecessors(target)) | set(graph.successors(target))
    shared = source_neighbors & target_neighbors
    context["shared_neighbors"] = sorted(shared) if shared else []

    # --- Community analysis ---
    src_meta = node_meta.get(source)
    tgt_meta = node_meta.get(target)
    src_community = (
        src_meta.community_id if src_meta and has_community(src_meta.community_id) else None
    )
    tgt_community = (
        tgt_meta.community_id if tgt_meta and has_community(tgt_meta.community_id) else None
    )

    context["community"] = {
        "source_community": src_community,
        "target_community": tgt_community,
        "same_community": src_community is not None and src_community == tgt_community,
    }

    # --- Bridge suggestions ---
    if src_community is not None and tgt_community is not None and src_community != tgt_community:
        bridge_nodes = []
        nodes_by_community: dict[int, set[str]] = {}
        for n in nodes:
            if has_community(n.community_id):
                nodes_by_community.setdefault(n.community_id, set()).add(n.node_id)

        src_community_nodes = nodes_by_community.get(src_community, set())
        tgt_community_nodes = nodes_by_community.get(tgt_community, set())

        for node_id in graph.nodes():
            neighbors = set(graph.predecessors(node_id)) | set(graph.successors(node_id))
            touches_src = bool(neighbors & src_community_nodes)
            touches_tgt = bool(neighbors & tgt_community_nodes)
            if touches_src and touches_tgt:
                meta = node_meta.get(node_id)
                bridge_nodes.append(
                    {
                        "node": node_id,
                        "pagerank": meta.pagerank if meta else 0.0,
                    }
                )
        bridge_nodes.sort(key=lambda x: x["pagerank"], reverse=True)
        context["bridge_suggestions"] = bridge_nodes[:5]
    else:
        context["bridge_suggestions"] = []

    # --- Connectivity summary ---
    components = list(nx.weakly_connected_components(graph))
    src_comp: set[Any] = next((c for c in components if source in c), set())
    tgt_comp: set[Any] = next((c for c in components if target in c), set())
    actually_disconnected = src_comp != tgt_comp

    if actually_disconnected:
        context["disconnected"] = True
        context["source_component_size"] = len(src_comp)
        context["target_component_size"] = len(tgt_comp)
        context["suggestion"] = (
            "These nodes are in completely separate dependency clusters with "
            "no shared connections. Look for shared configuration files, API "
            "contracts, or event buses that should bridge them."
        )
    else:
        context["disconnected"] = False
        if context["nearest_common_ancestors"]:
            top = context["nearest_common_ancestors"][0]["node"]
            context["suggestion"] = (
                f"No direct path, but both nodes connect through '{top}'. "
                "This shared dependency may be the architectural bridge point."
            )
        elif context["shared_neighbors"]:
            context["suggestion"] = (
                f"No direct path, but they share neighbor(s): "
                f"{', '.join(context['shared_neighbors'])}. "
                "These shared files may serve as the missing link."
            )
        elif context["reverse_path"].get("exists"):
            context["suggestion"] = (
                f"No direct path in this direction, but a reverse path exists. {other_way}"
            )
        else:
            context["suggestion"] = (
                "These nodes are in the same cluster but have no direct "
                "or reverse dependency. Check for indirect connections."
            )

    return context
