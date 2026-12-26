"""How ``get_change_risk`` is listed; ``tool_change_risk`` answers it."""

from __future__ import annotations

from repowise.core.registry import mcp_tool_registry as mcp
from repowise.server.mcp_server._tool_loading import answering


@mcp.tool(
    surface_order=60,
    artifact_type="change_risk",
    presentation="change_risk",
    evidence_basis="measured",
)
async def get_change_risk(
    revspec: str | None = None,
    repo: str | None = None,
    extensions: list[str] | None = None,
    exclude_patterns: list[str] | None = None,
    include_paths: list[str] | str | None = None,
    baseline: int = 200,
    include: list[str] | None = None,
    finding_id: str | None = None,
    *,
    per_commit: bool = False,
) -> dict:
    """Review a commit, ``base..head`` range, or uncommitted work.

    Leads with ``directive`` (verdict in ``status``) and ``health_delta``
    (what this change newly made worse). ``risk_percentile`` and
    ``diff_shape`` measure diff size, not danger. ``impacted_tests`` names
    the tests to run.

    Args:
        revspec: commit or ``base..head``. Omit for uncommitted work, or
            ``HEAD`` when the tree is clean.
        per_commit: with a range, one compact row per commit (up to 30).
        include: ``"findings"`` (with changed symbols, their callers), ``"diagnostics"``,
            ``"scales"``, ``"tests"`` (why each runs).
        finding_id: expand one ``health_delta`` finding.
        extensions: file suffixes to count, e.g. ``[".py"]``.
        exclude_patterns, include_paths: gitignore-style paths to omit, keep
        (include_paths also takes one comma-separated string).
        baseline: commits sampled for the percentile; 0 disables it.
        repo: usually omitted.
    """
    return await answering("get_change_risk")(
        revspec=revspec,
        repo=repo,
        extensions=extensions,
        exclude_patterns=exclude_patterns,
        include_paths=include_paths,
        baseline=baseline,
        include=include,
        finding_id=finding_id,
        per_commit=per_commit,
    )
