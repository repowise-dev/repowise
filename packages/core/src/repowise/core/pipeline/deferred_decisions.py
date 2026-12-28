"""Decision extraction for a run that left it out of the index (``defer_decisions``)."""

from __future__ import annotations

from pathlib import Path
from typing import Any


async def extract_deferred_decisions(
    result: Any,
    repo_path: Path,
    *,
    llm_client: Any | None,
    progress: Any | None = None,
    no_model_reason: str | None = None,
    resume_controller: Any | None = None,
) -> None:
    """Extract the decisions *result* still lacks, with *llm_client* or without a model.

    With *resume_controller* they are saved at once, so a run interrupted later
    does not pay for them again. Without one the caller persists *result*.
    """
    from repowise.core.pipeline import orchestrator as _orch

    result.decision_report = await _orch._run_decision_extraction(
        repo_path,
        llm_client=llm_client,
        graph_builder=result.graph_builder,
        git_meta_map=result.git_meta_map,
        parsed_files=result.parsed_files,
        source_map=result.source_map,
        progress=progress,
        no_model_reason=no_model_reason,
    )
    if resume_controller is None or result.decision_report is None:
        return
    saved = await resume_controller.checkpoint_decision_backfill(
        result.decision_report,
        progress=progress,
        git_metadata_list=result.git_metadata_list,
        vector_store=result.vector_store,
        repo_path=str(repo_path),
        by_model=llm_client is not None,
    )
    if not saved:
        # The final persist writes the analysis rows again, these among them.
        result.analysis_persisted_incrementally = False
