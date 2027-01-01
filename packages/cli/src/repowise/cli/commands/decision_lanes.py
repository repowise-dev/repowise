"""The decision lanes a keyless index skipped, as ``generate`` and ``update --full`` run them.

Every helper takes ``None`` for "nothing pending" so a caller needs no branch of
its own around the lanes.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import structlog

from repowise.cli.helpers import console
from repowise.core.decision_lanes import (
    DecisionLaneOutcome,
    DecisionLanePlan,
    lanes_label,
    run_decision_lanes,
)

logger = structlog.get_logger(__name__)


def with_lane_plan(cost_plans: list[Any], plan: DecisionLanePlan | None) -> list[Any]:
    """*cost_plans* plus the decision calls, so one estimate prices both."""
    return [*cost_plans, plan.cost_plan()] if plan else list(cost_plans)


def lane_estimate(plan: DecisionLanePlan, provider: Any) -> Any:
    """The plan's estimate, priced for *provider* (unpriced when it is ``None``)."""
    from repowise.core.cost_estimator import estimate_cost

    if provider is None:
        return estimate_cost([plan.cost_plan()], "none", "")
    return estimate_cost([plan.cost_plan()], provider.provider_name, provider.model_name)


def add_lane_cost(est: Any, plan: DecisionLanePlan, provider: Any) -> Any:
    """The page estimate *est* with the decision calls in its price, tokens and call count."""
    from repowise.core.cost_estimator import CostRange

    lanes = lane_estimate(plan, provider)
    pages, extra = est.cost_range, lanes.cost_range
    return replace(
        est,
        plans=with_lane_plan(est.plans, plan),
        estimated_input_tokens=est.estimated_input_tokens + lanes.estimated_input_tokens,
        estimated_output_tokens=est.estimated_output_tokens + lanes.estimated_output_tokens,
        estimated_cost_usd=est.estimated_cost_usd + lanes.estimated_cost_usd,
        cost_range=pages
        and CostRange(
            low=pages.low + extra.low,
            median=pages.median + extra.median,
            high=pages.high + extra.high,
        ),
    )


def print_lane_estimate(plan: DecisionLanePlan | None, provider: Any) -> None:
    """Print :func:`lane_estimate_line` for a run that has lanes to fill."""
    if plan is not None:
        console.print(lane_estimate_line(plan, provider))


def lane_estimate_line(plan: DecisionLanePlan, provider: Any) -> str:
    """``Decisions from PRs, history and comments: about N tokens (M model calls), $X.``"""
    est = lane_estimate(plan, provider)
    tokens = est.estimated_input_tokens + est.estimated_output_tokens
    # Unpriced without a model; the caller says so once for the whole run.
    price = "" if provider is None else f", ${est.estimated_cost_usd:.2f}"
    calls = f"{plan.calls} model call{'s' if plan.calls != 1 else ''}"
    return (
        f"Decisions from {lanes_label(plan.lanes)}: about [bold]{tokens:,}[/bold] tokens "
        f"({calls}){price}."
    )


def still_pending_after(outcome: DecisionLaneOutcome | None) -> tuple[str, ...] | None:
    """Lanes left after a run, or ``None`` when no lanes ran (leave state alone)."""
    return outcome.still_pending if outcome is not None else None


def _report_lane_error(exc: Exception) -> None:
    # Do not expose exception messages, which can include paths or credentials.
    if isinstance(exc, TimeoutError):
        console.print("[yellow]Decision processing timed out.[/yellow]")
    elif isinstance(exc, PermissionError):
        console.print("[yellow]Permission denied during decision processing.[/yellow]")
    elif isinstance(exc, ConnectionError):
        console.print("[yellow]Connection failed during decision processing.[/yellow]")


async def run_and_report_lanes(
    session_factory: Any,
    repo_id: str,
    repo_path: Path,
    plan: DecisionLanePlan | None,
    *,
    provider: Any,
    inputs: Any,
    vector_store: Any = None,
    cost_tracker: Any = None,
) -> DecisionLaneOutcome | None:
    """Run the planned lanes on *provider*'s tracker and print what they found.

    ``None`` when nothing was planned.
    """
    if plan is None:
        return None
    if cost_tracker is not None:
        provider._cost_tracker = cost_tracker
    label = lanes_label(plan.lanes)
    console.print(f"Reading decisions from {label}...")
    try:
        outcome = await run_decision_lanes(
            session_factory,
            repo_id,
            repo_path,
            plan,
            provider=provider,
            inputs=inputs,
            vector_store=vector_store,
        )
    except Exception as exc:
        # Broad on purpose: the pages are already written, so any store or model
        # failure here must leave the lanes pending, not lose the run's state write.
        logger.warning("decision_lanes_failed", error_type=type(exc).__name__)
        _report_lane_error(exc)
        outcome = DecisionLaneOutcome(found=0, still_pending=plan.lanes)
    if cost_tracker is not None:
        await cost_tracker.flush()
    completed = tuple(lane for lane in plan.lanes if lane not in outcome.still_pending)
    if completed:
        console.print(f"Decisions from {lanes_label(completed)}: [bold]{outcome.found}[/bold] found.")
    if outcome.still_pending:
        console.print(
            f"[yellow]Decision extraction failed for {lanes_label(outcome.still_pending)}.[/yellow] "
            "New architectural decisions from these sources may be missing. "
            "Failed sources remain pending."
        )
    return outcome
