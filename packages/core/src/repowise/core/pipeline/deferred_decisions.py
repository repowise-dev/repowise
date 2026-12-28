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
    fingerprint: str | None = None,
) -> bool:
    """Extract the decisions *result* still lacks, with *llm_client* or without a model.

    True when a model read all of the input, whose *fingerprint* is then saved with
    the rows. With *resume_controller* they are saved at once, so a run interrupted
    later does not pay for them again. Without one the caller persists *result*.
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
    report = result.decision_report
    if report is None:
        return False
    failed = sum(report.failed_calls.values())
    if failed and progress:
        progress.on_message(
            "warning",
            f"Decisions: {failed:,} model call(s) failed; the next `repowise init` "
            "with a model reads them again",
        )
    read_all = llm_client is not None and not report.failures and not failed
    if resume_controller is None:
        return read_all
    saved = await resume_controller.checkpoint_decision_backfill(
        report,
        progress=progress,
        git_metadata_list=result.git_metadata_list,
        vector_store=result.vector_store,
        repo_path=str(repo_path),
        decisions_read=fingerprint if read_all else None,
    )
    if not saved:
        # The final persist writes the analysis rows again, these among them.
        result.analysis_persisted_incrementally = False
    return read_all
