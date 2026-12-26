"""How ``get_why`` is listed; ``tool_why`` answers it."""

from __future__ import annotations

from typing import Any

from repowise.core.registry import ToolRecipe
from repowise.core.registry import mcp_tool_registry as mcp
from repowise.server.mcp_server._tool_loading import answering


@mcp.tool(
    surface_order=70,
    artifact_type="decisions",
    presentation="decision_evidence",
    evidence_basis="inferred",
    recipes=(
        ToolRecipe(
            "read_rationale",
            'get_why(targets=["path"])',
            ("get_why",),
        ),
    ),
)
async def get_why(
    query: str | None = None,
    targets: list[str] | None = None,
    repo: str | None = None,
    id: str | None = None,
    reference: dict[str, Any] | None = None,
    include: list[str] | None = None,
) -> dict:
    """Why this code is shaped this way: decision records and evidence commits.

    Call before a refactor or pattern divergence. A path gets the rules in
    force first, then labelled background records. `authority: accepted`
    means somebody signed the decision; `answer_basis` names the strongest
    evidence lane, and only `decision` is a ruling.

    Args:
        query: A question, a file or module path, or omit for the decision dashboard.
        targets: File paths to anchor a question.
        id: Decision or `ev_...` evidence id from any tool.
        reference: Structured evidence reference.
        repo: Usually omitted.
        include: ["history"]: a path's origin story, commits, episodes.
    """
    return await answering("get_why")(
        query=query,
        targets=targets,
        repo=repo,
        id=id,
        reference=reference,
        include=include,
    )
