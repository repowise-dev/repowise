"""MCP Tool: get_symbol — byte-precise source retrieval for a single symbol."""

from __future__ import annotations

import time
from typing import Any

from repowise.core.analysis.next_call import render_call
from repowise.core.persistence.database import get_session
from repowise.core.registry import mcp_tool_registry as mcp

# Patchable names are read off the package at call time so patches reach them.
from repowise.server.mcp_server import _checkout, _state
from repowise.server.mcp_server import tool_symbol as _pkg
from repowise.server.mcp_server._helpers import (
    _get_exclude_spec,
    _get_repo,
    _unsupported_repo_all,
)
from repowise.server.mcp_server._meta import build_meta as _build_meta
from repowise.server.mcp_server._references import (
    omission_reference,
)
from repowise.server.mcp_server._symbol_lookup import match_note
from repowise.server.mcp_server._workspace_routing import (
    default_repo_in_scope,
    hint_misses,
    needs_routing,
    note_unnamed_default,
    other_repo_roots,
    repo_arg,
    route_targets,
)

from .ambiguous import _render_ambiguous
from .body import _serve_symbol
from .callees import _MAX_CALLEE_DEPTH
from .lookup import _resolve_symbol, _rows_in_scope
from .misses import _not_found_response
from .omission import _extract_omission_ref, _resolve_omission_ref
from .ranges import _line_id_target, _range_id_read, _repo_relative_id
from .text import _elapsed_ms


def _reference_arguments(
    reference: dict[str, Any] | None,
    symbol_id: str | None,
    id: str | None,
    repo: str | None,
) -> tuple[str | None, str | None]:
    """``symbol_id`` and ``repo`` filled from a structured source reference."""
    if not reference:
        return symbol_id, repo
    if not symbol_id and not id and isinstance(reference.get("id"), str):
        symbol_id = reference["id"]
    if repo is None and _pkg._is_workspace_mode() and isinstance(reference.get("repository"), str):
        # The follow-up names no repo itself: the caller's worktree answers again.
        repo = repo_arg(reference["repository"])
    return symbol_id, repo


def _requested_id(
    symbol_id: str | None, id: str | None, query: str | None
) -> tuple[str | None, str | None]:
    """The id asked for, from ``symbol_id``, its ``id`` alias, or a lone ``query``."""
    # Agents call this tool as ``get_symbol(id)``; ``symbol_id`` wins when both are given.
    if not symbol_id and id:
        symbol_id = id
    elif not symbol_id and query and query.strip():
        # A lone ``query`` is a guessed id: the line filter needs an id to apply to.
        symbol_id, query = query, None
    return symbol_id, query


async def _routed_read(
    symbol_id: str, context_lines: int, query: str | None, depth: int
) -> dict | None:
    """The read served by the repo that owns *symbol_id*, or None to serve it here."""
    routes = await route_targets([symbol_id.strip()])
    if not needs_routing(routes):
        return None
    route = routes[0]
    if route.repo is None:
        return {"symbol_id": symbol_id, **route.card(), "_meta": _build_meta()}
    note_unnamed_default(routes)
    routed = await get_symbol(
        route.local,
        context_lines=context_lines,
        repo=repo_arg(route.repo),
        query=query,
        depth=depth,
    )
    if route.routed:
        routed = {"repo": route.repo, **routed}
    hint_misses(routed, routes)
    return routed


async def _indexed_symbol_read(
    ctx: Any, symbol_id: str, context_lines: int, depth: int, t0: float
) -> dict:
    """Resolve *symbol_id* in the index and serve it, its candidates, or a miss."""
    context_lines = max(0, min(50, context_lines))
    # Clamped, not rejected: the deepest walk we do is the useful reply.
    depth = max(1, min(_MAX_CALLEE_DEPTH, depth))

    async with get_session(ctx.session_factory) as session:
        repository = await _get_repo(session)
        rows = await _resolve_symbol(session, repository.id, symbol_id)

    # Before the exclusion spec: it is built from the repo path. A context
    # with no checkout has no path and still serves the stored symbol.
    if not ctx.path and _state.request_context() is None:
        from repowise.server.mcp_server._savings.interaction import error_reply

        return error_reply(
            "internal",
            {
                "symbol_id": symbol_id,
                "error": "MCP server has no repo path configured",
                "_meta": _build_meta(
                    timing_ms=_elapsed_ms(t0),
                    repository=repository,
                ),
            },
        )

    exclude_spec = _get_exclude_spec(ctx.path)
    rows = await _rows_in_scope(ctx, repository, symbol_id, rows, exclude_spec)
    if not rows:
        return await _not_found_response(ctx, repository, symbol_id, exclude_spec, t0)
    if len(rows) > 1:
        return await _render_ambiguous(rows, symbol_id, ctx, repository, t0, context_lines)
    served = await _serve_symbol(
        ctx, repository, rows[0], symbol_id, context_lines, depth, exclude_spec, t0
    )
    if note := match_note(symbol_id, rows[0], 1):
        served["match_note"] = note
    return served


@mcp.tool(
    surface_order=30, artifact_type="source", presentation="source", evidence_basis="measured"
)
async def get_symbol(
    symbol_id: str | None = None,
    context_lines: int = 0,
    repo: str | None = None,
    query: str | None = None,
    id: str | None = None,
    depth: int = 1,
    reference: dict[str, Any] | None = None,
) -> dict:
    """Follow-up read of one symbol whose id another response already gave you.

    **Not an entry point.** `get_answer` ships `symbol_bodies`; for a
    whole file `get_context(include=["skeleton"])` or a Read is one call.
    Never walk a file symbol by symbol. Returns verified, line-numbered
    source; a truncated result carries the `continuation` to pass back as
    symbol_id.

    Args:
        symbol_id: "path/to/file.py::Name", "path/to/file.py:140-180" for a
            live range, or an omission ref.
        depth: 1 is this symbol alone; 2-3 also return the bodies it calls,
            transitively, in `callee_bodies`.
        context_lines: Extra lines before and after (0-50).
        query: Regex or substring filter on an omission ref's lines.
        id: Alias for symbol_id.
        reference: A `continuation_reference` or `fetch_reference`, unchanged.
        repo: Usually omitted.
    """
    symbol_id, repo = _reference_arguments(reference, symbol_id, id, repo)
    if repo == "all":
        return _unsupported_repo_all("get_symbol")

    t0 = time.perf_counter()
    symbol_id, query = _requested_id(symbol_id, id, query)
    if not symbol_id or not symbol_id.strip():
        from repowise.server.mcp_server._savings.interaction import error_reply

        return error_reply(
            "invalid_args",
            {
                "symbol_id": symbol_id,
                "error": "get_symbol requires `symbol_id`, e.g. 'path/to/file.py::Name'.",
                "remedy": render_call("search_codebase", {"query": "Name"}) + " finds the id.",
                "_meta": _build_meta(timing_ms=_elapsed_ms(t0)),
            },
        )

    omission_ref = _extract_omission_ref(symbol_id)
    if omission_ref is not None:
        canonical_omission = omission_reference(symbol_id) or symbol_id
        # A ref names its content, whichever repo's store holds it. In its own
        # call slot, a repo-less restore marks no repo as the one that answered.
        token = _checkout.open_call() if repo is None else None
        try:
            ctx = await _pkg._resolve_repo_context(repo)
        finally:
            if token is not None:
                _checkout.close_call(token)
        default_root = ctx.path if repo is not None or default_repo_in_scope() else None
        return _resolve_omission_ref(
            canonical_omission,
            omission_ref,
            query,
            default_root,
            t0,
            other_repo_roots() if repo is None else (),
        )

    if repo is None:
        routed = await _routed_read(symbol_id, context_lines, query, depth)
        if routed is not None:
            return routed
    # After routing: resolving a repo-less call marks the default as the one that answered.
    ctx = await _pkg._resolve_repo_context(repo)
    symbol_id = _repo_relative_id(symbol_id, ctx.path)
    # A "path:line" id reads as the symbol holding that line, or the lines around it.
    symbol_id = await _line_id_target(symbol_id, ctx) or symbol_id
    ranged = await _range_id_read(symbol_id, context_lines, ctx, t0)
    if ranged is not None:
        return ranged
    return await _indexed_symbol_read(ctx, symbol_id, context_lines, depth, t0)
