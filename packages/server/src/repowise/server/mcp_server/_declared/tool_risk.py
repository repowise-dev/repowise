"""How ``get_risk`` is listed; ``tool_risk`` answers it."""

from __future__ import annotations

from repowise.core.registry import ToolRecipe
from repowise.core.registry import mcp_tool_registry as mcp
from repowise.server.mcp_server._tool_loading import answering


@mcp.tool(
    surface_order=50,
    artifact_type="risk",
    presentation="risk",
    evidence_basis="measured",
    recipes=(
        ToolRecipe(
            "assess_hotspot",
            'get_risk(targets=["path"])',
            ("get_risk",),
        ),
        ToolRecipe(
            "review_change",
            'get_risk(targets=["path"], changed_files=["path"])',
            ("get_risk",),
        ),
    ),
)
async def get_risk(
    targets: list[str] | None = None,
    repo: str | None = None,
    changed_files: list[str] | None = None,
    include: list[str] | None = None,
    since: str | None = None,
) -> dict:
    """What history says about touching these files — bug fixes, churn, owners.

    Fuses git signals (``hotspot_score``/``owner_pct`` 0-1, trend, bus
    factor) with graph reach. ``dependents`` and ``co_change_partners`` are
    a floor and correlation, not proof of runtime breakage. Pass
    ``changed_files`` for PR mode: the response leads with ``directive``
    (may_break, missing_cochanges, missing_tests, tests_to_run); read it
    first. ``directive.reach`` is never a breakage probability. For a
    commit or range use ``get_change_risk`` if listed.

    Args:
        targets: file paths; defaults to changed_files.
        changed_files: PR-changed files for PR mode.
        include: "graph", "owners"; with changed_files only: "tests" (typed
            test rows), "blast".
        since: "YYYY-MM-DD" or "90d": count co_change_partners over commits
            since then (all indexed history, recency-weighted, by default).
        repo: usually omitted.
    """
    return await answering("get_risk")(
        targets=targets,
        repo=repo,
        changed_files=changed_files,
        include=include,
        since=since,
    )
