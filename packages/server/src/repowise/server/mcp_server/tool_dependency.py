"""MCP Tool 6: get_dependency_path — dependency graph path finding."""

from __future__ import annotations

from itertools import pairwise
from typing import Any

from sqlalchemy import select

from repowise.core.co_change import parse_partners
from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import GitMetadata
from repowise.core.registry import mcp_tool_registry as mcp
from repowise.server.mcp_server._graph_utils import build_visual_context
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
            "visual_context": build_visual_context(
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
