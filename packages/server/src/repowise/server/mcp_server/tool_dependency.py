"""MCP Tool 6: get_dependency_path — dependency graph path finding."""

from __future__ import annotations

from collections.abc import Collection
from itertools import pairwise
from typing import Any

from sqlalchemy import select

from repowise.core.analysis.communities import has_community
from repowise.core.co_change import parse_partners
from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import GitMetadata
from repowise.core.registry import mcp_tool_registry as mcp
from repowise.server.mcp_server._helpers import (
    _get_exclude_spec,
    _get_repo,
    _resolve_repo_context,
    _unsupported_repo_all,
    is_excluded,
)


@mcp.tool(
    default=False,
    surface_order=220,
    trust_kind="structural",
    artifact_type="dependency_path",
    presentation="dependency_path",
    evidence_basis="inferred",
)
async def get_dependency_path(source: str, target: str, repo: str | None = None) -> dict:
    """Find how two files/modules are connected in the dependency graph.

    When no direct path exists, returns visual context: nearest common
    ancestors, shared neighbors, community analysis, and bridge suggestions
    to help debug architectural silos.

    Args:
        source: Source file or module path.
        target: Target file or module path.
        repo: Repository path, name, or ID.
    """
    if repo == "all":
        return _unsupported_repo_all("get_dependency_path")
    ctx = await _resolve_repo_context(repo)
    exclude_spec = _get_exclude_spec(ctx.path)
    for _p in (source, target):
        if is_excluded(_p, exclude_spec):
            from repowise.server.mcp_server._savings.interaction import error_reply

            return error_reply("not_found", {"error": f"'{_p}' is excluded by exclude_patterns."})

    try:
        import networkx as nx
    except ImportError:
        return {
            "path": [],
            "distance": -1,
            "explanation": "networkx not available for path queries",
        }

    from repowise.server.services.graph_views import load_code_graph, shortest_dependency_path

    async with get_session(ctx.session_factory) as session:
        repository = await _get_repo(session)
        # Excluded files are not in the graph, so shortest paths, common
        # ancestors, shared neighbours and bridges never route through them.
        code_graph = await load_code_graph(session, repository.id, exclude_spec)
    graph = code_graph.graph

    if source not in graph:
        return {
            "path": [],
            "distance": -1,
            "explanation": f"Source node '{source}' not found in graph",
        }
    if target not in graph:
        return {
            "path": [],
            "distance": -1,
            "explanation": f"Target node '{target}' not found in graph",
        }

    try:
        found = shortest_dependency_path(graph, source, target)
    except nx.NetworkXNoPath:
        result_data: dict[str, Any] = {
            "path": [],
            "distance": -1,
            "explanation": "No direct dependency path found",
            "visual_context": _build_visual_context(
                graph, source, target, code_graph.nodes.values(), nx
            ),
        }
        # Phase 4: check co-change coupling even without import dependency
        async with get_session(ctx.session_factory) as session:
            src_res = await session.execute(
                select(GitMetadata).where(
                    GitMetadata.repository_id == repository.id,
                    GitMetadata.file_path == source,
                )
            )
            src_meta = src_res.scalar_one_or_none()
            if src_meta:
                for p in parse_partners(src_meta.co_change_partners_json):
                    if p.file_path == target:
                        result_data["co_change_signal"] = {
                            "co_change_count": p.weight,
                            "last_co_change": p.last_co_change,
                            "note": (
                                "No import dependency, but these files co-change "
                                "frequently — likely logical coupling."
                            ),
                        }
                        break
        return result_data

    path = found.nodes
    hops: list[dict[str, Any]] = [
        {"node": node, "relationship": graph[node][after].get("edge_type", "imports")}
        for node, after in pairwise(path)
    ]
    for i in found.guessed_hops:
        hops[i]["guess"] = True

    return {
        "path": [*hops, {"node": path[-1], "relationship": ""}],
        "distance": len(path) - 1,
        "explanation": found.explanation,
    }


def _build_visual_context(
    graph: Any,
    source: str,
    target: str,
    nodes: Collection[Any],
    nx: Any,
) -> dict:
    """Build diagnostic context when no directed path exists."""
    node_meta = {n.node_id: n for n in nodes}
    context: dict[str, Any] = {}

    from repowise.server.services.graph_views import shortest_dependency_path

    # --- Reverse path check ---
    try:
        reverse = shortest_dependency_path(graph, target, source)
        context["reverse_path"] = {
            "exists": True,
            "path": reverse.nodes,
            **({"guessed_hops": reverse.guessed_hops} if reverse.guessed_hops else {}),
            "distance": len(reverse.nodes) - 1,
            "note": f"A path exists in the reverse direction ({target} -> {source}). "
            "The dependency flows the other way.",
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
    if shared:
        context["shared_neighbors"] = sorted(shared)
    else:
        context["shared_neighbors"] = []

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

    # --- Bridge suggestions: high-centrality nodes between communities ---
    if src_community is not None and tgt_community is not None and src_community != tgt_community:
        # Find nodes that have edges crossing these two communities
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
    # Check if they're in completely disconnected components
    components = list(nx.weakly_connected_components(graph))
    src_comp = next((c for c in components if source in c), set())
    tgt_comp = next((c for c in components if target in c), set())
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
                "No direct path in this direction, but a reverse path exists. "
                "The dependency flows the other way."
            )
        else:
            context["suggestion"] = (
                "These nodes are in the same cluster but have no direct "
                "or reverse dependency. Check for indirect connections."
            )

    return context
