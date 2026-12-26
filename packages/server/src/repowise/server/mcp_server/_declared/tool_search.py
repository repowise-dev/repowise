"""How ``search_codebase`` is listed; ``tool_search`` answers it."""

from __future__ import annotations

from repowise.core.registry import ToolRecipe
from repowise.core.registry import mcp_tool_registry as mcp
from repowise.server.mcp_server._tool_loading import answering


@mcp.tool(
    surface_order=40,
    artifact_type="search_results",
    presentation="search_results",
    evidence_basis="inferred",
    recipes=(
        ToolRecipe(
            "find_raw_hits",
            'search_codebase(query="identifier or path", mode="auto")',
            ("search_codebase",),
        ),
    ),
)
async def search_codebase(
    query: str = "",
    limit: int = 5,
    page_type: str | None = None,
    kind: str | None = None,
    repo: str | None = None,
    mode: str = "auto",
    symbol_kind: str | None = None,
    pattern: str | None = None,
    scope: str | None = None,
) -> dict:
    """Find code by concept, symbol, or path: hybrid codebase search.

    For a how/where/why question call get_answer. Use this to enumerate
    matches, resolve an identifier to a symbol_id, or find files for
    get_context. Identifier, literal, `a|b|c` or regex queries return
    `lines` (path, line, kind, text; definitions first, one group per
    alternative; `in` names the enclosing symbol until it changes) read
    from live files; when `complete` is true they are every match, so no
    grep is needed. `candidates` lists distinct files to Read, best first.

    Args:
        query: Identifier, `a|b` alternation, regex, path, or natural language.
        limit: Max results, up to 20.
        mode: auto | symbol | path | concept | hybrid.
        kind: implementation | test | config | doc.
        symbol_kind: function | class | method | ...
        page_type: file_page | module_page.
        repo: Alias, or "all" for workspace-wide.
        scope: Path prefix to search under; several, comma-separated.
        pattern: Alias for query.
    """
    return await answering("search_codebase")(
        query=query,
        limit=limit,
        page_type=page_type,
        kind=kind,
        repo=repo,
        mode=mode,
        symbol_kind=symbol_kind,
        pattern=pattern,
        scope=scope,
    )
