"""Decision extraction of an init with a model: priced in the plan, run after the yes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from repowise.cli.helpers import console, load_state, run_async
from repowise.cli.ui import progress_steps
from repowise.core.decision_lanes import DecisionLanePlan, decisions_read_at, plan_index_decisions

from ..decision_lanes import add_lane_cost, lane_estimate_line
from ._options import InitRun
from .persistence import build_resume_controller

#: Why the model-only sources did not run after a declined price.
_DECLINED_REASON = "no model was approved for this run; `repowise generate` adds them"


def decisions_need_no_run(result: Any, repo_path: Path, commit: str | None, *, force: bool) -> bool:
    """Whether a model already read this commit's decisions, in this run's index or before it."""
    if not getattr(result, "decisions_deferred", False):
        return True
    return not force and decisions_read_at(load_state(repo_path), repo_path, commit)


def price_decisions(
    est: Any, result: Any, provider: Any, repo_path: Path, *, already_read: bool, indent: str
) -> Any:
    """*est* plus the decision calls of this run, after one line that names them."""
    plan: DecisionLanePlan | None = None if already_read else plan_index_decisions(repo_path, result)
    if plan is None:
        return est
    console.print(f"{indent}{lane_estimate_line(plan, provider)} Included in the price below.")
    return add_lane_cost(est, plan, provider)


async def extract_and_save(
    result: Any, repo_path: Path, *, model: Any, progress: Any, checkpoint: bool
) -> None:
    """Extract the deferred decisions with *model*, or without one, and save them if asked."""
    from repowise.core.pipeline.deferred_decisions import extract_deferred_decisions

    controller = engine = None
    if checkpoint:
        controller, engine = await build_resume_controller(repo_path, resume=False)
    try:
        await extract_deferred_decisions(
            result,
            repo_path,
            llm_client=model,
            progress=progress,
            no_model_reason=_DECLINED_REASON,
            resume_controller=controller,
        )
    finally:
        if engine is not None:
            await engine.dispose()


def extract_decisions(run: InitRun) -> None:
    """The decisions indexing left out: with the model only once its price was accepted."""
    from repowise.cli.providers import flush_cost_tracker
    from repowise.core.pipeline import PhaseTimingRecorder

    from ._ingest import resume_command

    result = run.result
    if run.decisions_read or not getattr(result, "decisions_deferred", False):
        return
    model = run.provider if run.spend_accepted else None
    with progress_steps(
        console, cost=model is not None, resume_command=resume_command(run)
    ) as steps:
        progress = PhaseTimingRecorder(steps, run.recorder.table)
        run_async(
            extract_and_save(
                result,
                run.repo_path,
                model=model,
                progress=progress,
                # Without an index checkpoint the final persist writes every row.
                checkpoint=result.index_persisted_incrementally,
            )
        )
        run.run_warnings.extend(steps.warnings)
    if model is not None and run.cost_tracker is not None:
        flush_cost_tracker(run.cost_tracker)
        result.llm_cost_usd = run.cost_tracker.session_cost
