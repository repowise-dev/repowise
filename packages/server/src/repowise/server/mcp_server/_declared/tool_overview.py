"""How ``get_overview`` is listed; ``tool_overview`` answers it."""

from __future__ import annotations

from repowise.core.registry import mcp_tool_registry as mcp
from repowise.server.mcp_server._tool_loading import answering


@mcp.tool(surface_order=80, artifact_type="overview", presentation="overview")
async def get_overview(repo: str | None = None, include: list[str] | None = None) -> dict:
    """Orientation for an unfamiliar repo: packages, entry points, riskiest files, top actions.

    Once per session; then use ``get_context`` or ``get_answer``. Compact by
    default; other blocks ship on request, named in ``more``.

    Args:
        repo: alias, path or ID; ``"all"`` for cross-repo links.
        include: ``content`` (full essay), ``outline``, ``tour``,
            ``decisions``, ``graph``, ``ownership``, ``components``,
            ``changes``, ``tools``, ``actions``, ``scope``.
    """
    return await answering("get_overview")(
        repo=repo,
        include=include,
    )
