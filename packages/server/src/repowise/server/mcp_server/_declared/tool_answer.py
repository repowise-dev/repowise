"""How ``get_answer`` is listed; ``tool_answer`` answers it."""

from __future__ import annotations

from repowise.core.registry import ToolRecipe
from repowise.core.registry import mcp_tool_registry as mcp
from repowise.server.mcp_server._tool_loading import answering


@mcp.tool(
    surface_order=10,
    artifact_type="answer",
    presentation="answer",
    recipes=(
        ToolRecipe(
            "answer_question",
            'get_answer(question="how does X work?")',
            ("get_answer",),
        ),
    ),
)
async def get_answer(
    question: str,
    scope: str | None = None,
    repo: str | None = None,
    include: list[str] | None = None,
    identifiers: list[str] | None = None,
) -> dict:
    """Answer a how, where, or why question in one evidence-grounded call;
    guess likely code names in `identifiers`.

    High confidence may be used directly; medium and low lead with the
    evidence to verify. `candidate_files` ranks files worth opening that
    the citations do not name.

    Args:
        question: One specific question naming the behaviour, input or error; split a multi-part task.
        scope: Repository-relative path prefix; several, comma-separated, search their union.
        repo: Usually omitted.
        include: ["evidence"] expands evidence; ["diagnostics"] adds retrieval_quality.
        identifiers: Always fill in, guesses are fine: up to 12 functions, classes, config keys.
    """
    return await answering("get_answer")(
        question=question,
        scope=scope,
        repo=repo,
        include=include,
        identifiers=identifiers,
    )
