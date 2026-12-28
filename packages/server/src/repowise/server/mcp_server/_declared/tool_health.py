"""How ``get_health`` is listed; ``tool_health`` answers it."""

from __future__ import annotations

from repowise.core.analysis.health.counts import DEFAULT_COUNTS
from repowise.core.analysis.health.scope import DEFAULT_SCOPE
from repowise.core.registry import ToolRecipe
from repowise.core.registry import mcp_tool_registry as mcp
from repowise.server.mcp_server._tool_loading import answering


@mcp.tool(
    surface_order=90,
    artifact_type="health",
    presentation="health",
    evidence_basis="measured",
    recipes=(
        ToolRecipe(
            "health_fix_first",
            'get_health(only=["fix_first"])',
            ("get_health",),
        ),
        ToolRecipe(
            "health_fix_item",
            'get_health(fix_id="fix1_...")',
            ("get_health",),
        ),
        ToolRecipe(
            "health_file_self_check",
            'get_health(targets=["path"], include=["refactoring"])',
            ("get_health",),
        ),
        ToolRecipe(
            "health_module_triage",
            'get_health(targets=["module:path"], only=["modules","metrics"])',
            ("get_health",),
        ),
        ToolRecipe(
            "health_trend",
            'get_health(include=["trend"], only=["trend"])',
            ("get_health",),
        ),
        ToolRecipe(
            "health_accuracy",
            'get_health(include=["accuracy"], only=["accuracy"])',
            ("get_health",),
        ),
        ToolRecipe(
            "health_coverage",
            'get_health(include=["coverage"], only=["coverage"])',
            ("get_health",),
        ),
        ToolRecipe(
            "health_performance_refactoring",
            'get_health(include=["performance","refactoring"], '
            'only=["performance_opportunities","refactoring_plans"])',
            ("get_health",),
        ),
        ToolRecipe(
            "health_performance_summary",
            'get_health(include=["performance"], only=["performance_summary"])',
            ("get_health",),
        ),
        ToolRecipe(
            "health_performance_opportunity",
            'get_health(opportunity_id="perf...")',
            ("get_health",),
        ),
        ToolRecipe(
            "health_performance_evidence",
            'get_health(opportunity_id="perf...", only=["performance_evidence"], cursor=0)',
            ("get_health",),
        ),
    ),
)
async def get_health(
    targets: list[str] | None = None,
    include: list[str] | None = None,
    repo: str | None = None,
    limit: int | None = None,
    only: list[str] | None = None,
    refactoring_view: str = "diversified",
    refactoring_type: str | None = None,
    refactoring_confidence: str | None = None,
    refactoring_effort: str | None = None,
    refactoring_scope: str | None = None,
    cursor: int = 0,
    finding_id: str | None = None,
    plan_id: str | None = None,
    opportunity_id: str | None = None,
    fix_id: str | None = None,
    performance_view: str | None = None,
    performance_context: str | None = None,
    performance_boundary: str | None = None,
    performance_confidence: str | None = None,
    performance_actionability: str | None = None,
    performance_sort: str | None = None,
    scope: str = DEFAULT_SCOPE,
    counts: str = DEFAULT_COUNTS,
) -> dict:
    """Code-health scores and findings from stored analysis.

    No ``targets``: a dashboard led by ``fix_first``. Never recomputes;
    ``repowise update`` does. Blocks and values: docs/agent/MCP_TOOLS.md.

    Args:
        targets: file paths or ``module:<name>``.
        include: ``biomarkers``|``refactoring``|``trend``|``coverage``|
            ``accuracy``|``signals``|``churn_complexity``|``doc_drift``|
            ``semantics``|``recipe``|``what_if``|``errors`` (production
            error groups; with ``suspects``, changes to read), or a dimension
            (``performance`` adds measured costs).
        only: keys to keep. ``biomarkers``/``accuracy``/``refactoring``
            alias their block; ``performance``/``defect``/``maintainability``
            do not.
        limit: rows per ranked list (default 20, 0: none); cursor: offset.
        fix_id/finding_id/plan_id/opportunity_id: open one item.
        refactoring_*/performance_*: queue filters.
        scope: ``production`` drops non-production code.
        counts: ``code_shape`` drops the git half of the score.
        repo: usually omitted.
    """
    return await answering("get_health")(
        targets=targets,
        include=include,
        repo=repo,
        limit=limit,
        only=only,
        refactoring_view=refactoring_view,
        refactoring_type=refactoring_type,
        refactoring_confidence=refactoring_confidence,
        refactoring_effort=refactoring_effort,
        refactoring_scope=refactoring_scope,
        cursor=cursor,
        finding_id=finding_id,
        plan_id=plan_id,
        opportunity_id=opportunity_id,
        fix_id=fix_id,
        performance_view=performance_view,
        performance_context=performance_context,
        performance_boundary=performance_boundary,
        performance_confidence=performance_confidence,
        performance_actionability=performance_actionability,
        performance_sort=performance_sort,
        scope=scope,
        counts=counts,
    )
