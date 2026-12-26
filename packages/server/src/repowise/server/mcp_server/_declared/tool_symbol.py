"""How ``get_symbol`` is listed; ``tool_symbol`` answers it."""

from __future__ import annotations

from typing import Any

from repowise.core.registry import mcp_tool_registry as mcp
from repowise.server.mcp_server._tool_loading import answering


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
    return await answering("get_symbol")(
        symbol_id=symbol_id,
        context_lines=context_lines,
        repo=repo,
        query=query,
        id=id,
        depth=depth,
        reference=reference,
    )
