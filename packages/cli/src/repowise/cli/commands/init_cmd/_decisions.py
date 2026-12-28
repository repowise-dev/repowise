"""Decision extraction of an init with a model: priced in the plan, run after the yes."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from repowise.cli.helpers import console, load_state, run_async
from repowise.cli.ui import progress_steps
from repowise.core.decision_lanes import DECISIONS_READ_KEY, IndexDecisions, plan_index_decisions

from ..decision_lanes import add_lane_cost, lane_estimate_line
from ._exit import add_warning_gap
from ._options import InitRun
from .persistence import build_resume_controller, open_repo_db

#: Why the model-only sources did not run after a declined price.
_DECLINED_REASON = "no model was approved for this run; `repowise generate` adds them"


@dataclass
class DecisionStep:
    """The decision extraction one repo's index left for after the price."""

    planned: IndexDecisions
    #: A model already read exactly this input; nothing to extract or pay for.
    already_read: bool
    #: What ``state.json`` records as read by a model, ``None`` until one has.
    read: str | None = None


def plan_decision_step(result: Any, repo_path: Path, *, force: bool) -> DecisionStep:
    """What is left to extract for *result*, and whether a model read the same input before."""
    planned = plan_index_decisions(repo_path, result)
    already_read = not getattr(result, "decisions_deferred", False) or (
        not force
        and load_state(repo_path).get(DECISIONS_READ_KEY) == planned.fingerprint
        and run_async(_store_has_pages(repo_path))
    )
    return DecisionStep(planned, already_read, planned.fingerprint if already_read else None)


async def _store_has_pages(repo_path: Path) -> bool:
    """Whether the store the state file describes is still there, not deleted for a rebuild."""
    from sqlalchemy import select

    from repowise.core.persistence import get_session
    from repowise.core.persistence.models import Page

    engine, sf, repo_id = await open_repo_db(repo_path)
    try:
        async with get_session(sf) as session:
            row = await session.execute(
                select(Page.id).where(Page.repository_id == repo_id).limit(1)
            )
            return row.first() is not None
    finally:
        await engine.dispose()


def price_decisions(est: Any, step: DecisionStep, provider: Any, *, indent: str) -> Any:
    """*est* plus the decision calls of this run, after one line that names them."""
    plan = None if step.already_read else step.planned.plan
    if plan is None:
        return est
    console.print(f"{indent}{lane_estimate_line(plan, provider)} Included in the price below.")
    return add_lane_cost(est, plan, provider)


async def extract_and_save(
    result: Any, repo_path: Path, step: DecisionStep, *, model: Any, progress: Any, checkpoint: bool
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
    report = result.decision_report
    if model is not None and report is not None and not report.failures:
        step.read = step.planned.fingerprint


def extract_decisions(run: InitRun) -> None:
    """The decisions indexing left out: with the model only once its price was accepted."""
    from repowise.cli.providers import flush_cost_tracker
    from repowise.core.pipeline import PhaseTimingRecorder

    from ._ingest import resume_command

    result, step = run.result, run.decision_step
    if step is None or step.already_read:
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
                step,
                model=model,
                progress=progress,
                # Without an index checkpoint the final persist writes every row.
                checkpoint=result.index_persisted_incrementally,
            )
        )
    if steps.warnings:
        run.run_warnings.extend(steps.warnings)
        add_warning_gap(run, len(steps.warnings), "reading decisions")
    if model is not None and run.cost_tracker is not None:
        flush_cost_tracker(run.cost_tracker)
        result.llm_cost_usd = run.cost_tracker.session_cost
