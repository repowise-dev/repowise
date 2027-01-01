"""How ``get_dead_code`` is listed; ``tool_dead_code`` answers it."""

from __future__ import annotations

from repowise.core.analysis.dead_code.risk_factors import LIST_FLOOR
from repowise.core.registry import mcp_tool_registry as mcp
from repowise.server.mcp_server._tool_loading import answering


@mcp.tool(
    surface_order=100,
    artifact_type="dead_code",
    presentation="dead_code",
    evidence_basis="inferred",
)
async def get_dead_code(
    repo: str | None = None,
    kind: str | None = None,
    min_confidence: float | str = LIST_FLOOR,
    safe_only: bool = False,
    limit: int = 10,
    tier: str | None = None,
    directory: str | None = None,
    owner: str | None = None,
    group_by: str | None = None,
    include_internals: bool = False,
    include_zombie_packages: bool = True,
    no_unreachable: bool = False,
    no_unused_exports: bool = False,
    finding_id: str | None = None,
    include_unverified: bool = False,
) -> dict:
    """Unused exports, unreachable files, zombie packages — tiered by confidence.

    For a cleanup sweep, not a targeted fix. Production code only; the
    summary counts the rest by origin. Unbound call sites are not counted;
    summary.call_resolution_basis names only languages with 10%+ guessed edges.

    Args:
        kind: unreachable_file | unused_export | unused_internal | unused_method |
            zombie_package.
        min_confidence: default 0.5, or a tier name; "high" is not "safe to delete".
        tier: "high" | "medium" | "low" (needs a look, only counted by default).
        safe_only: only what is safe to delete.
        limit: max findings per tier (up to 25).
        directory, owner: path-prefix or primary-owner filter.
        group_by: "directory" | "owner".
        include_internals: private symbols (withheld: only the CLI lists them).
        include_zombie_packages, no_unreachable, no_unused_exports,
            include_unverified: switch finding kinds on or off.
        finding_id: one finding by its ``id``, any status, every field.
        repo: usually omitted.
    """
    return await answering("get_dead_code")(
        repo=repo,
        kind=kind,
        min_confidence=min_confidence,
        safe_only=safe_only,
        limit=limit,
        tier=tier,
        directory=directory,
        owner=owner,
        group_by=group_by,
        include_internals=include_internals,
        include_zombie_packages=include_zombie_packages,
        no_unreachable=no_unreachable,
        no_unused_exports=no_unused_exports,
        finding_id=finding_id,
        include_unverified=include_unverified,
    )
