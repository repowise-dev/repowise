"""MCP Tool: get_execution_flows — trace how the codebase executes.

Hybrid approach: reads persisted entry-point scores from community_meta_json,
then recomputes BFS call-path traces on demand from stored call edges. This
avoids a dedicated execution_flows table while keeping the expensive scoring
off the hot path.
"""

from __future__ import annotations

import time
from itertools import pairwise
from typing import Any

from sqlalchemy import select

from repowise.core.ingestion.resolution_basis import is_guess
from repowise.core.persistence.crud import (
    get_graph_node,
    get_top_entry_points,
)
from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import GraphNode, WikiSymbol
from repowise.core.registry import mcp_tool_registry as mcp
from repowise.server._test_flags import file_test_flags
from repowise.server.mcp_server._entry_effects import effects_block
from repowise.server.mcp_server._graph_utils import (
    bfs_trace,
    resolve_trace_communities,
)
from repowise.server.mcp_server._graph_utils import (
    entry_point_score as _ep_score,
)
from repowise.server.mcp_server._helpers import (
    _get_exclude_spec,
    _get_repo,
    _resolve_repo_context,
    _unsupported_repo_all,
    filter_embedded_path_ids,
    filter_rows_by_attr,
    is_excluded,
)
from repowise.server.mcp_server._meta import build_meta as _build_meta
from repowise.server.mcp_server._symbol_lookup import (
    namespace_functions,
    resolve_symbol_rows,
    symbol_rank_key,
)


async def _entry_node(
    session: Any, repo_id: str, entry_point: str, exclude_spec: Any
) -> GraphNode | None:
    """The graph node *entry_point* names, resolved the way get_symbol resolves ids.

    An exact node id first, then get_symbol's lookup (separator variants,
    partial paths, ``Class.method``), then a bare name, best candidate first.
    A candidate in an excluded file gives way to the next one.
    """
    node = await get_graph_node(session, repo_id, entry_point)
    if node is not None:
        return node
    rows = await resolve_symbol_rows(session, repo_id, entry_point)
    if not rows and "::" not in entry_point:
        res = await session.execute(
            select(WikiSymbol).where(
                WikiSymbol.repository_id == repo_id, WikiSymbol.name == entry_point
            )
        )
        candidates = res.scalars().all()
        flags = await file_test_flags(session, repo_id, (r.file_path for r in candidates))
        kinds = await namespace_functions(session, repo_id, candidates)
        rows = sorted(
            candidates,
            key=lambda r: symbol_rank_key(
                entry_point,
                name=r.name,
                qualified_name=r.qualified_name,
                kind=kinds.get(r.symbol_id, r.kind),
                path=r.file_path,
                language=r.language,
                parent_name=r.parent_name,
                is_test=flags.get(r.file_path),
            ),
        )
    for row in filter_rows_by_attr(rows, "file_path", exclude_spec):
        node = await get_graph_node(session, repo_id, row.symbol_id)
        if node is not None:
            return node
    return None


@mcp.tool(
    default=False,
    surface_order=230,
    trust_kind="structural",
    artifact_type="call_path",
    presentation="call_path",
    evidence_basis="inferred",
)
async def get_execution_flows(
    top_n: int = 10,
    max_depth: int = 8,
    entry_point: str | None = None,
    repo: str | None = None,
) -> dict:
    """Show how the codebase executes: top entry points and their call traces.

    Returns scored entry points with BFS call-path traces showing which
    functions are called in sequence and whether the flow crosses
    community boundaries.

    Args:
        top_n: Number of top entry points to trace (default 10).
        max_depth: Max trace depth per flow (default 8).
        entry_point: Trace from a specific symbol (overrides top_n scoring).
            Adds ``effects``: the requests, messages and table reads and
            writes it reaches, and what the walk could not see.
        repo: Usually omitted.
    """
    if repo == "all":
        return _unsupported_repo_all("get_execution_flows")
    ctx = await _resolve_repo_context(repo)

    t0 = time.perf_counter()

    # Bound parameters
    top_n = max(1, min(top_n, 50))
    max_depth = max(1, min(max_depth, 20))

    async with get_session(ctx.session_factory) as session:
        repository = await _get_repo(session)
        repo_id = repository.id

        # Determine entry points
        entry_nodes: list[tuple[GraphNode, float]] = []
        exclude_spec = _get_exclude_spec(ctx.path)

        if entry_point:
            # Trace from a specific symbol
            node = await _entry_node(session, repo_id, entry_point, exclude_spec)
            if node is None:
                from repowise.server.mcp_server._savings.interaction import error_reply

                return error_reply(
                    "not_found",
                    {
                        "entry_point": entry_point,
                        "error": f"Symbol not found: {entry_point!r}",
                        "_meta": _build_meta(
                            timing_ms=(time.perf_counter() - t0) * 1000,
                            repository=repository,
                            targets=None,
                        ),
                    },
                )
            entry_nodes = [(node, _ep_score(node))]
        else:
            # Top-N scored entry points from DB
            top_nodes = await get_top_entry_points(
                session, repo_id, min_score=0.0, limit=top_n, exclude_spec=exclude_spec
            )
            for n in top_nodes:
                entry_nodes.append((n, _ep_score(n)))

        if exclude_spec:
            entry_nodes = [
                (n, s)
                for (n, s) in entry_nodes
                if not is_excluded(n.file_path or n.node_id, exclude_spec)
            ]

        if not entry_nodes:
            return {
                "total_entry_points": 0,
                "flows": [],
                # No file content served, so freshness never warns here.
                "_meta": _build_meta(
                    timing_ms=(time.perf_counter() - t0) * 1000,
                    repository=repository,
                    targets=[],
                ),
            }

        # BFS trace from each entry point
        node_cache: dict[str, GraphNode] = {}
        flows: list[dict[str, Any]] = []
        # Files the published traces touch, so freshness warns only when one
        # of them changed after indexing.
        trace_paths: set[str] = set()

        for ep_node, ep_score in entry_nodes:
            hop_origins: dict[tuple[str, str], str] = {}
            termination: dict[str, Any] = {}
            trace = await bfs_trace(
                session,
                repo_id,
                ep_node.node_id,
                max_depth,
                node_cache,
                hop_origins,
                termination,
                exclude_spec,
            )
            # Drop excluded files reached downstream so they don't leak via the
            # trace (entry-point filtering above doesn't cover BFS descendants).
            if exclude_spec:
                filtered = filter_embedded_path_ids(trace, exclude_spec)
                # The walk classified the node it actually stopped at. When
                # filtering drops that node, the trace we publish ends earlier
                # and it ends there because of the exclude spec — reporting the
                # walk's reason would assert the new last node calls nothing.
                if filtered and filtered[-1] != trace[-1]:
                    termination["reason"] = "excluded_target"
                    termination["detail"] = {}
                trace = filtered

            communities_visited, crosses = await resolve_trace_communities(
                session, repo_id, trace, node_cache
            )

            for nid in trace:
                cached = node_cache.get(nid)
                # A file node keeps its path in node_id; _meta reduces symbol ids.
                path = (cached.file_path if cached is not None else None) or nid
                if path:
                    trace_paths.add(path)

            flow: dict[str, Any] = {
                "entry_point": ep_node.node_id,
                "entry_point_name": ep_node.name or ep_node.node_id.split("::")[-1],
                "entry_point_score": round(ep_score, 3),
                "trace": trace,
                "depth": len(trace) - 1,
                "crosses_community": crosses,
                "communities_visited": communities_visited,
                "termination": termination.get("reason"),
            }
            if termination.get("detail"):
                flow["termination_detail"] = termination["detail"]
            # Which strategy produced each hop, aligned to `trace` pairwise.
            # Omitted when no hop has one, so an older index shows no field
            # rather than a list of nulls.
            hops = [(source, hop_origins.get((source, to))) for source, to in pairwise(trace)]
            via = [origin for _, origin in hops]
            if any(via):
                flow["trace_via"] = via
            if guessed := [i for i, (source, o) in enumerate(hops) if is_guess(o, source)]:
                flow["guessed_hops"] = guessed
            if entry_point:
                flow["effects"] = await effects_block(
                    session, ctx, repo_id, ep_node.node_id, max_depth, exclude_spec
                )
            flows.append(flow)

    # Sort by score descending
    flows.sort(key=lambda f: -f["entry_point_score"])

    result: dict[str, Any] = {
        "total_entry_points": len(flows),
        "flows": flows,
        "_meta": _build_meta(
            timing_ms=(time.perf_counter() - t0) * 1000,
            hint="Use get_context(include=['callers','callees']) on any trace node for detail.",
            repository=repository,
            targets=sorted(trace_paths),
        ),
    }
    return result
