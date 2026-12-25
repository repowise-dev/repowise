"""How ``get_context`` is listed; ``tool_context`` answers it."""

from __future__ import annotations

from repowise.core.registry import ToolRecipe
from repowise.core.registry import mcp_tool_registry as mcp
from repowise.server.mcp_server._tool_loading import answering


@mcp.tool(
    surface_order=20,
    artifact_type="context",
    presentation="context",
    recipes=(
        ToolRecipe(
            "read_file_shape",
            'get_context(targets=["path"], include=["skeleton"])',
            ("get_context",),
        ),
    ),
)
async def get_context(
    targets: list[str],
    include: list[str] | None = None,
    compact: bool = True,
    repo: str | None = None,
    symptom: str | None = None,
    rename_to: str | None = None,
) -> dict:
    """Triage card for files, modules or symbols: relationships, not source bytes.

    Returns summary, signatures with lines, hotspot, fix_history and
    decision titles; either risk cue means get_risk if listed. Batch targets
    in one call. Whole file, body-elided and line-verified: include=["skeleton"]
    in ONE call, or Read it; never one call per signature. Rename:
    include=["references"] is the whole edit set when `complete`. Which
    files in a directory lack tests: include=["files"] on it.

    Args:
        targets: Paths, "path::Symbol", "component:<name>", "change:<pr-123 or sha>",
            "package:<name>".
        include: callers | callees | references | skeleton | files | symbols
            | decisions | full_doc | ownership | last_change | health | doc_drift
            | changes | suspects (pass symptom=) | errors.
        compact: False adds structure, imports, docstrings.
        symptom: Issue text or stack trace.
        rename_to: New name: adds references with old/new text per line.
        repo: Usually omitted.
    """
    return await answering("get_context")(
        targets=targets,
        include=include,
        compact=compact,
        repo=repo,
        symptom=symptom,
        rename_to=rename_to,
    )
