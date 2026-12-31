"""Materialized performance opportunities: one writer, indexed readers.

Grouping runs once per health persistence transaction over the authoritative
stored findings, and everything that serves the queue reads the result. That is
the whole point of this module: a request should cost its page, not the
repository.

The writer is deliberately the only place that decides lifecycle. A cause that
stops being observed is resolved rather than deleted, so an id an agent is
holding keeps answering, and rows minted by an older model version are resolved
for the same reason - they can no longer describe the current tree.
"""

from __future__ import annotations

import asyncio
import json
import logging
from bisect import bisect_left
from collections.abc import Collection, Iterable, Mapping
from datetime import datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, NamedTuple

from sqlalchemy import case, false, func, not_, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from ....utc import as_utc
from ...batches import chunked, scalars_in
from ...models import (
    HealthFileMetric,
    HealthFinding,
    PerformanceOpportunity,
    PerformanceSummary,
    RefactoringSuggestion,
    _new_uuid,
    _now_utc,
)
from ...sql import json_text, order_by, rule_predicate
from .refactoring import finalize_refactoring_suggestions, plan_is_gone
from .shown import gated_counts, ungated

if TYPE_CHECKING:
    from ....analysis.execution_roles import ExecutionRoles
    from ....analysis.health.perf.opportunities import (
        PerformanceOpportunity as OpportunityModel,
    )
    from ....analysis.health.refactoring.performance_fix import PerformancePlanPolicy
    from ....evidence.measured_fold import MeasuredFold

_PLAN_TYPE = "performance_fix"

logger = logging.getLogger(__name__)

_EVIDENCE_LIMIT = 8
"""Evidence rows folded into a persisted plan's affected-location list.

Serving reads evidence from the findings table by opportunity, so this bounds
the plan payload only.
"""

# A finding's queue judgement: its cause's, written by the finalizer.
_QUEUE_COLUMNS = (
    HealthFinding.queue_eligible,
    HealthFinding.queue_reason,
    HealthFinding.queue_value,
    HealthFinding.queue_tier,
)
# Columns the causal model reads off a row. Narrower than the ORM entity on
# purpose: the finalizer walks every open performance finding, and ``severity``
# and ``health_impact`` are not inputs to grouping.
_OBSERVATION_COLUMNS = (
    HealthFinding.id,
    HealthFinding.public_id,
    HealthFinding.file_path,
    HealthFinding.biomarker_type,
    HealthFinding.function_name,
    HealthFinding.line_start,
    HealthFinding.line_end,
    HealthFinding.reason,
    HealthFinding.details_json,
    HealthFinding.dimension,
    HealthFinding.opportunity_id,
)


def opportunity_details(
    opportunity: OpportunityModel, plan: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The explanatory half of one opportunity, the half no query filters on.

    Everything a column already holds is deliberately absent, so the row and
    the payload cannot drift into disagreeing about the same fact. *plan* is
    the stored plan's validation and economics, resolved once at finalize.
    """
    from ....analysis.health.perf.actionability import LEADS_WITH_STEP

    return {
        **({"plan": plan} if plan else {}),
        "biomarker_types": list(opportunity.biomarker_types),
        "intervention_kind": opportunity.intervention_kind,
        "terminal_sinks": list(opportunity.terminal_sinks),
        "shared_path_suffix": list(opportunity.shared_path_suffix),
        "resource_fingerprints": list(opportunity.resource_fingerprints),
        "reliable_entry_reachability": opportunity.reliable_entry_reachability,
        "provenance": opportunity.provenance,
        "facets": dict(opportunity.facets),
        "actionability_reason": opportunity.actionability_reason,
        "prerequisites": list(opportunity.prerequisites),
        "rank_factors": dict(opportunity.rank_factors),
        "why_ranked": [dict(entry) for entry in opportunity.why_ranked],
        "fix_rationale": opportunity.fix.rationale if opportunity.fix else None,
        "may_lead": opportunity.may_lead,
        **({"fix_api": opportunity.fix.api} if opportunity.fix and opportunity.fix.api else {}),
        "siblings": [dict(entry) for entry in opportunity.siblings],
        **(
            {"measured_row": opportunity.measured_row}
            if opportunity.measured_row is not None
            else {}
        ),
        # Top level, so SQL can tell a measured item that leads (``agent_hidden``).
        **({LEADS_WITH_STEP: step["rule"]} if (step := _lead_step(opportunity)) else {}),
    }


def _lead_step(opportunity: OpportunityModel) -> dict[str, Any] | None:
    """A measured row's next step when the item may lead with it."""
    if not opportunity.may_lead or opportunity.measured_row is None:
        return None
    return opportunity.measured_row.get("next_step") or None


def agent_hidden(model: Any = PerformanceOpportunity) -> Any:
    """SQL: a cause the agent surfaces leave out, a measured hotspot with no
    next step to lead with, stored ``investigate`` at finalize
    (``perf.opportunities._measured_hotspot``; Python twin
    ``perf.actionability.to_investigate``). One that leads Fix first with a
    next step and a verify command is work an agent can do, so ``get_health``
    (Fix first, the perf page, the headline counts) and ``get_overview``'s Do
    next keep it. A hotspot stored before the state was (``plan_ready``, no
    step stored) reads as hidden until the next update."""
    from ....analysis.health.perf.actionability import LEADS_WITH_STEP, MEASURED_HOTSPOT

    # CASE, so PostgreSQL parses the details of measured hotspots only.
    return case(
        (
            model.biomarker_type == MEASURED_HOTSPOT,
            or_(
                model.actionability_state == "investigate",
                json_text(model.details_json, LEADS_WITH_STEP).is_(None),
            ),
        ),
        else_=false(),
    )


def _row_kwargs(
    opportunity: OpportunityModel,
    *,
    position: int,
    plan_state: str,
    analyzed_commit: str | None,
    plan: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from ....analysis.health.perf.serving import intervention_file
    from ....analysis.health.queue.counts import perf_judgement
    from ....analysis.health.queue.eligibility import queue_proof
    from ....analysis.health.worth import static_cost

    fix = opportunity.fix
    row = {
        "opportunity_id": opportunity.opportunity_id,
        "performance_model_version": opportunity.performance_model_version,
        "status": "open",
        "rank_position": position,
        "rank_score": opportunity.rank_score,
        "execution_context": opportunity.execution_context,
        "boundary_kind": opportunity.boundary_kind,
        "biomarker_type": opportunity.biomarker_type,
        "actionability_state": opportunity.actionability_state,
        "evidence_confidence": opportunity.confidence,
        "plan_state": plan_state,
        "cost_proof": queue_proof(opportunity),
        "static_cost": static_cost(opportunity.biomarker_type, opportunity.facets),
        "execution_role": opportunity.facets.get("execution_role", "unknown"),
        "fix_strategy": fix.strategy if fix else None,
        "fix_safety": fix.safety if fix else None,
        "file_path": intervention_file(opportunity),
        "intervention_symbol": opportunity.intervention_symbol,
        "terminal_sink": opportunity.terminal_sink,
        "observations_total": opportunity.observations_total,
        "affected_call_sites_total": opportunity.affected_call_sites_total,
        "affected_files_total": opportunity.affected_files_total,
        "details_json": json.dumps(opportunity_details(opportunity, plan), separators=(",", ":")),
        "analyzed_commit": analyzed_commit,
    }
    # Judged on the row as stored, which Fix first reads the same way.
    judged = {
        **row,
        "facets": opportunity.facets,
        "actionability_reason": opportunity.actionability_reason,
        "prerequisites": opportunity.prerequisites,
    }
    return {**row, **perf_judgement(judged, opportunity.facets, plan or {}).columns()}


def _summary_payload(
    opportunities: list[OpportunityModel],
    plan_states: dict[str, str],
    plans: dict[str, dict[str, Any]] | None = None,
) -> dict:
    """The compact current headline, written once and read by primary key."""
    from ....analysis.health.perf.serving import intervention_file
    from ....analysis.health.queue.eligibility import (
        perf_confident_verdict,
        perf_queue_counts,
        queue_proof,
    )

    counts: dict[str, int] = {}
    contexts: dict[str, int] = {}
    boundaries: dict[str, int] = {}
    proofs: dict[str, int] = {}
    for item in opportunities:
        counts[item.actionability_state] = counts.get(item.actionability_state, 0) + 1
        contexts[item.execution_context] = contexts.get(item.execution_context, 0) + 1
        key = item.boundary_kind or "none"
        boundaries[key] = boundaries.get(key, 0) + 1
        proof = queue_proof(item)
        proofs[proof] = proofs.get(proof, 0) + 1
    # The lead is the first confident cause of the default queue; never a marker
    # whose measured precision is below the bar for leading.
    lead = next(
        (o for o in opportunities if perf_confident_verdict(o).eligible and o.may_lead),
        None,
    )
    return {
        "default_queue": perf_queue_counts(opportunities),
        "actionability": counts,
        "context": contexts,
        "boundary": boundaries,
        "proof": proofs,
        "with_plan_total": sum(1 for state in plan_states.values() if state == "available"),
        "lead": None
        if lead is None
        else {
            "opportunity_id": lead.opportunity_id,
            "actionability_state": lead.actionability_state,
            "biomarker_type": lead.biomarker_type,
            "boundary_kind": lead.boundary_kind,
            "execution_context": lead.execution_context,
            "intervention_symbol": lead.intervention_symbol,
            "terminal_sink": lead.terminal_sink,
            "file_path": intervention_file(lead),
            "observations_total": lead.observations_total,
            "affected_call_sites_total": lead.affected_call_sites_total,
            "affected_files_total": lead.affected_files_total,
            "plan_state": plan_states.get(lead.opportunity_id, "no_safe_plan"),
            "why_ranked": [dict(entry) for entry in lead.why_ranked],
            "prerequisites": list(lead.prerequisites),
            "actionability_reason": lead.actionability_reason,
            **({"plan": plan} if (plan := (plans or {}).get(lead.opportunity_id)) else {}),
        },
    }


async def finalize_performance_opportunities(
    session: AsyncSession,
    repository_id: str,
    *,
    analyzed_commit: str | None = None,
    plan_policy: PerformancePlanPolicy | None = None,
    execution_roles: ExecutionRoles | None = None,
) -> int:
    """Rebuild this repository's performance read model from stored findings.

    Called by both the repo-wide and the per-path health writers, after their
    own rows land and inside their transaction, so the queue can never describe
    a set of findings that was never committed. Returns the number of open
    opportunities.

    *execution_roles* is this run's role map over the whole graph. A role can
    change in a file the run did not rescan (a seed or call moved elsewhere),
    so every stored finding is restamped from it before grouping.
    """
    # Deferred throughout this module: the analysis package imports
    # persistence, so a module-level import here would close the cycle.
    from ....analysis.health.perf.opportunities import build_performance_opportunities
    from ....analysis.health.refactoring.performance_fix import PerformancePlanPolicy

    policy = plan_policy or PerformancePlanPolicy()
    rows = list(
        (
            await session.execute(
                select(*_OBSERVATION_COLUMNS, *_QUEUE_COLUMNS).where(
                    HealthFinding.repository_id == repository_id,
                    HealthFinding.status == "open",
                    HealthFinding.dimension == "performance",
                )
            )
        ).all()
    )
    if execution_roles is not None:
        rows = await _restamp_roles(session, repository_id, rows, execution_roles)
    measured = await measured_functions(session, repository_id)
    opportunities = build_performance_opportunities(
        rows,
        evidence_limit=_EVIDENCE_LIMIT,
        origins=await _unknown_context_origins(session, repository_id, rows),
        measured=measured.measured,
        hot=measured.hot,
        in_tests=measured.in_tests,
        hot_in_tests=measured.hot_in_tests,
        ranks=measured.ranks,
        queries=await query_readings(session, repository_id),
        measured_rows=await hotspot_rows(session, repository_id, measured),
        statement_rows=await _statement_led_rows(session, repository_id),
    )

    plan_states, plans = await _reconcile_plans(session, repository_id, opportunities, policy)
    verdicts = await _reconcile_opportunities(
        session, repository_id, opportunities, plan_states, analyzed_commit, plans
    )
    await _restamp_findings(session, repository_id, rows, verdicts)
    await _write_summary(
        session,
        repository_id,
        opportunities,
        plan_states,
        analyzed_commit,
        plans,
        workloads=measured.workloads,
    )
    return len(opportunities)


async def _restamp_roles(
    session: AsyncSession, repository_id: str, rows: list[Any], roles: ExecutionRoles
) -> list[Any]:
    """Each stored finding with its loop owner's current role; changed rows are written.

    A row stored before ``role_owner`` existed gets its owner found the way
    the analysis finds it, and keeps it from then on.
    """
    out: list[Any] = []
    changed = []
    for row in rows:
        details = json.loads(row.details_json or "{}")
        if "role_owner" in details:
            owner = details["role_owner"]
        else:
            owner = roles.owner_of(row.file_path, row.line_start, details)
        role = roles.role_of(owner, row.file_path)
        if details.get("execution_role") == role and "role_owner" in details:
            out.append(row)
            continue
        stamped = {**details, "execution_role": role, "role_owner": owner}
        details_json = json.dumps(stamped, separators=(",", ":"))
        changed.append({"id": row.id, "details_json": details_json})
        out.append(SimpleNamespace(**{**row._mapping, "details_json": details_json}))
    if changed:
        await session.execute(
            update(HealthFinding), changed, execution_options={"repository_id": repository_id}
        )
    return out


async def measured_functions(session: AsyncSession, repository_id: str) -> MeasuredFold:
    """What the leading and ``unit_test`` workloads measured, per function
    (``evidence.measured_fold.fold_measured``).

    Read off ``workload_hotness``, which the health writers rebuild before
    this runs, so it describes the current code. One indexed lookup without
    evidence.
    """
    from ....evidence.measured_fold import fold_measured
    from .evidence import ranked_by_workload

    return fold_measured(await ranked_by_workload(session, repository_id))


async def hotspot_rows(
    session: AsyncSession, repository_id: str, measured: MeasuredFold
) -> dict[str, dict[str, Any]]:
    """The action row (``evidence.action_row``, JSON form) of each function a
    leading workload measured above the lead bar, from the run ``measured``
    names for it: what a measured hotspot carries onto Fix first and the
    performance queue. Built by :func:`measured_costs`, the reader every
    measured surface uses, so the item and the measured table say the same.
    Nothing is read when no function is hot. A read that fails leaves every
    hotspot without a row (listed, never leading), never the health write.

    Ceiling: the row is stored as of this finalize, which runs before a
    full index writes function blame, before the per-test map and before this finalize
    reconciles the causes, so its ``owner``, ``last_change``, map-backed
    ``tests`` and ``on_static_findings`` can lag one update (none of them
    decides the step or the lead; Fix first shows no owner). No ``slower``:
    comparisons are read per request. Upgrade path: build the rows after the
    blame and map writes.
    """
    if not measured.hot:
        return {}
    try:
        async with session.begin_nested():
            view = await measured_costs(
                session, repository_id, limit=len(measured.hot), symbol_ids=measured.hot
            )
    except Exception as exc:  # best effort: the row is an addition to the item
        logger.warning("measured hotspot rows unavailable: %s", exc)
        return {}
    block = (view or {}).get("measured") or {}
    workload = {run["run_id"]: run["workload_name"] for run in block.get("runs", ())}
    return {
        row["symbol_id"]: row
        for row in block.get("rows", ())
        if workload.get(row["run_id"]) == measured.measured.get(row["symbol_id"])
    }


async def _statement_led_rows(
    session: AsyncSession, repository_id: str
) -> dict[str, tuple[str, dict[str, Any]]]:
    """The workload name and statement row (``evidence.action_row``, JSON
    form) of each function whose production statement row carries the
    per-item step (``evidence.statement_step.PER_ITEM``: an N+1 a loop sends),
    by symbol id: what confirms and leads its database loop cause on Fix
    first (``perf.opportunities.build_performance_opportunities``). Built by
    :func:`measured_costs`, so the item and the statements table say the same;
    its step also holds ``line``, the statement's site, which picks the loop
    cause and the item's first step.

    Only that rule: it was right on every prod row it fired on, where the
    index and database-function readings were not, so no other statement
    reading confirms a cause (decision a32439c7). A function two windows name
    keeps the row with the larger share. Nothing more is read without a
    statement window; a read that fails leaves every cause as it was.
    """
    try:
        async with session.begin_nested():
            return await _read_statement_led(session, repository_id)
    except Exception as exc:  # best effort: the row is an addition to the cause
        logger.warning("statement rows unavailable: %s", exc)
        return {}


async def _read_statement_led(
    session: AsyncSession, repository_id: str
) -> dict[str, tuple[str, dict[str, Any]]]:
    """:func:`_statement_led_rows`'s reads, unguarded."""
    from ....evidence.statement_step import PER_ITEM
    from .evidence import _statement_facts, statement_costs

    windows = await statement_costs(session, repository_id)
    issuers = {r.symbol_id for found in windows for r in found.rows}
    if not issuers:
        return {}
    view = await measured_costs(session, repository_id, limit=len(issuers), symbol_ids=issuers)
    block = (view or {}).get("statements") or {}
    led = _larger_share(
        r for r in block.get("rows", ()) if (r.get("next_step") or {}).get("rule") == PER_ITEM
    )
    facts = await _statement_facts(session, {(r["run_id"], s) for s, r in led.items()})
    names = {run["run_id"]: run["workload_name"] for run in block.get("runs", ())}
    out: dict[str, tuple[str, dict[str, Any]]] = {}
    for symbol_id, row in led.items():
        # The step names the costliest statement (it holds most of the time).
        held = facts.get((row["run_id"], symbol_id), ())
        top = max(held, key=lambda f: f.total_ms or 0.0, default=None)
        step = {**row["next_step"], "line": top.site_line if top is not None else None}
        out[symbol_id] = (names.get(row["run_id"]) or "", {**row, "next_step": step})
    return out


def _larger_share(rows: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Each function's row with the larger share, by symbol id."""
    kept: dict[str, dict[str, Any]] = {}
    for row in rows:
        held = kept.get(row["symbol_id"])
        if held is None or (row.get("share") or 0.0) > (held.get("share") or 0.0):
            kept[row["symbol_id"]] = row
    return kept


async def query_readings(session: AsyncSession, repository_id: str) -> dict[str, Any]:
    """Each call site's query-count reading (``evidence.query_counts``), by symbol id.

    ``evidence.measured_fold.fold_query_readings`` over this repository's
    ``query_count`` runs, reading rows only for the runs it keeps. Two
    statements, the second only when such a run exists.
    """
    from ....evidence.measured_fold import fold_query_readings, query_runs_to_read
    from ...models import EvidenceQueryCount, EvidenceRun

    runs = list(
        (
            await session.execute(
                select(EvidenceRun).where(
                    EvidenceRun.repository_id == repository_id, EvidenceRun.kind == "query_count"
                )
            )
        ).scalars()
    )
    keep = query_runs_to_read(runs)
    if not keep:
        return {}
    q = EvidenceQueryCount
    columns = (q.run_id, q.scope_kind, q.site_symbol_id, q.statement_fp, q.scope_items)
    points: list[Any] = []
    for batch in chunked(keep):
        result = await session.execute(
            select(*columns, q.query_count).where(
                q.repository_id == repository_id, q.run_id.in_(batch)
            )
        )
        points.extend(tuple(row) for row in result)
    return fold_query_readings(runs, points)


async def _unknown_context_origins(
    session: AsyncSession, repository_id: str, rows: list[Any]
) -> dict[str, str | None]:
    """The stored ``code_origin`` of each file whose code context is ``unknown``."""
    from ....analysis.health.perf.causal import execution_context

    paths = sorted(p for p in {r.file_path for r in rows} if execution_context(p) == "unknown")
    origins: dict[str, str | None] = {}
    m = HealthFileMetric
    for batch in chunked(paths):
        result = await session.execute(
            select(m.file_path, m.code_origin).where(
                m.repository_id == repository_id, m.file_path.in_(batch)
            )
        )
        origins.update(result.tuples().all())
    return origins


async def _restamp_findings(
    session: AsyncSession,
    repository_id: str,
    rows: list[Any],
    verdicts: dict[str, dict[str, Any]],
) -> None:
    """Point every stored observation at its cause, give it a public id, and
    write its cause's queue judgement on it.

    The causal key reads one observation's own facts, so the link only ever
    changes for rows written before the column existed or under an older model.
    """

    from ....analysis.health.finding_identity import finding_public_id
    from ....analysis.health.perf.opportunities import opportunity_id_for_finding

    changed = []
    for row in rows:
        opportunity_id = opportunity_id_for_finding(row)
        values = {
            name: value
            for name, value in verdicts.get(opportunity_id, {}).items()
            if getattr(row, name) != value
        }
        if opportunity_id != row.opportunity_id:
            values["opportunity_id"] = opportunity_id
        if not row.public_id:
            # A store written before the column existed. Backfilling here is
            # what lets its evidence carry a quotable reference without a
            # separate migration pass over the table.
            values["public_id"] = finding_public_id(row)
        if values:
            changed.append({"id": row.id, **values})
    if changed:
        await session.execute(
            update(HealthFinding), changed, execution_options={"repository_id": repository_id}
        )


async def _reconcile_plans(
    session: AsyncSession,
    repository_id: str,
    opportunities: list[OpportunityModel],
    policy: PerformancePlanPolicy,
) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    """Reconcile the authoritative plans; report each opportunity's plan state and facts.

    Plans are generated here rather than from an analysis report because the
    report sees one run's findings while this sees the merged stored set, and a
    partial run must not be allowed to publish a plan built from a subset. The
    writer every plan type shares stores them, so what a person decided about a
    plan is kept here too. The state says that a plan exists, not what was
    decided about it.
    """

    from ....analysis.health.refactoring.performance_fix import performance_fix_suggestions

    suggestions = (
        performance_fix_suggestions(opportunities, min_confidence=policy.min_confidence)
        if policy.enabled
        else []
    )
    await finalize_refactoring_suggestions(
        session, repository_id, suggestions, refactoring_type=_PLAN_TYPE
    )
    states = {
        item.opportunity_id: ("no_safe_plan" if item.fix is None else "not_persisted")
        for item in opportunities
    }
    planned = [suggestion.plan["opportunity_id"] for suggestion in suggestions]
    states.update(dict.fromkeys(planned, "available"))
    stored = await get_performance_plan_rows(session, repository_id, planned)
    rows = [stored[opportunity_id] for opportunity_id in planned]
    return states, await _plan_facts(session, repository_id, rows)


async def _plan_facts(
    session: AsyncSession, repository_id: str, rows: list[Any]
) -> dict[str, dict[str, Any]]:
    """Validation and economics per plan, resolved once here rather than per read.

    Serving one plan cannot afford the test-reachability walk, and without this
    it fell back to an empty profile that read as "no tests" for every plan.
    """
    from ....analysis.health.refactoring.recommendations import steps_with_verify
    from .refactoring_recommendations import hydrate_recommendations, repository_checkout

    if not rows:
        return {}
    facts: dict[str, dict[str, Any]] = {}
    checkout = await repository_checkout(session, repository_id)
    for recommendation in await hydrate_recommendations(
        session, repository_id, rows, step_verify=True, checkout=checkout
    ):
        suggestion = recommendation.suggestion
        facts[suggestion.plan["opportunity_id"]] = {
            "steps": steps_with_verify(
                (suggestion.plan or {}).get("steps") or [], recommendation.validation
            ),
            "effort_bucket": suggestion.effort_bucket,
            "benefit": recommendation.benefit,
            "cost": recommendation.cost,
            "risk": recommendation.risk,
            "validation": recommendation.validation.detail_dict(),
        }
    return facts


async def _reconcile_opportunities(
    session: AsyncSession,
    repository_id: str,
    opportunities: list[OpportunityModel],
    plan_states: dict[str, str],
    analyzed_commit: str | None,
    plans: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Update, insert, and resolve, in one pass over the stored rows. Returns
    each open cause's queue judgement columns, by opportunity id."""
    stored = {
        (row.performance_model_version, row.opportunity_id): row
        for row in (
            await session.execute(
                select(PerformanceOpportunity).where(
                    PerformanceOpportunity.repository_id == repository_id
                )
            )
        )
        .scalars()
        .all()
    }
    seen: set[tuple[int, str]] = set()
    verdicts: dict[str, dict[str, Any]] = {}
    now = _now_utc()
    for position, item in enumerate(opportunities):
        key = (item.performance_model_version, item.opportunity_id)
        seen.add(key)
        values = _row_kwargs(
            item,
            position=position,
            plan_state=plan_states.get(item.opportunity_id, "no_safe_plan"),
            analyzed_commit=analyzed_commit,
            plan=(plans or {}).get(item.opportunity_id),
        )
        verdicts[item.opportunity_id] = {c.key: values[c.key] for c in _QUEUE_COLUMNS}
        row = stored.get(key)
        if row is None:
            session.add(
                PerformanceOpportunity(id=_new_uuid(), repository_id=repository_id, **values)
            )
            continue
        for name, value in values.items():
            setattr(row, name, value)
        row.updated_at = now
    for key, row in stored.items():
        # A cause nobody observed this run, or one an older model minted, is
        # resolved rather than removed: a held id must keep answering, and it
        # must not keep reading as current.
        if key not in seen and row.status != "resolved":
            row.status = "resolved"
            row.updated_at = now
    await session.flush()
    return verdicts


def fill_static_costs(connection: Any) -> int:
    """Store ``static_cost`` on every opportunity row written before the column.

    Read from each row's own marker and stored facets, the inputs the writer
    uses, so no analysis reruns. Sync so both Alembic and the SQLite schema
    reconciler can run it, once, when the column is added. Returns the number
    of rows filled.
    """
    from ....analysis.health.worth import static_cost

    rows = connection.execute(
        text(
            "SELECT id, biomarker_type, details_json FROM performance_opportunities "
            "WHERE static_cost IS NULL"
        )
    ).all()
    fills: list[dict[str, Any]] = []
    for row_id, marker, details_json in rows:
        try:
            details = json.loads(details_json or "{}")
        except ValueError:
            details = {}
        facets = details.get("facets") if isinstance(details, dict) else None
        facets = facets if isinstance(facets, dict) else {}
        fills.append({"id": row_id, "cost": static_cost(marker, facets)})
    if fills:
        connection.execute(
            text("UPDATE performance_opportunities SET static_cost = :cost WHERE id = :id"),
            fills,
        )
    return len(fills)


async def _write_summary(
    session: AsyncSession,
    repository_id: str,
    opportunities: list[OpportunityModel],
    plan_states: dict[str, str],
    analyzed_commit: str | None,
    plans: dict[str, dict[str, Any]] | None = None,
    *,
    workloads: tuple[str, ...] = (),
) -> None:

    from ....analysis.health.perf.opportunities import PERFORMANCE_MODEL_VERSION

    summary = _summary_payload(opportunities, plan_states, plans)
    if workloads:
        # Only with runtime evidence, so a repo without any stores what it did.
        # The causes were judged against these runs: a run added since is not
        # in their facets until the next index, so it is not named either.
        summary["evidence_workloads"] = list(workloads)
    payload = json.dumps(summary, separators=(",", ":"))
    row = await session.get(PerformanceSummary, repository_id)
    if row is None:
        row = PerformanceSummary(repository_id=repository_id)
        session.add(row)
    row.performance_model_version = PERFORMANCE_MODEL_VERSION
    row.opportunities_total = len(opportunities)
    row.summary_json = payload
    row.analyzed_commit = analyzed_commit
    row.updated_at = _now_utc()
    await session.flush()


# ---------------------------------------------------------------------------
# Indexed readers
# ---------------------------------------------------------------------------


async def get_performance_summary(
    session: AsyncSession, repository_id: str
) -> PerformanceSummary | None:
    """The current headline, by primary key. One statement, no scan."""
    return await session.get(PerformanceSummary, repository_id)


async def get_performance_opportunity(
    session: AsyncSession, repository_id: str, opportunity_id: str
) -> PerformanceOpportunity | None:
    """One materialized opportunity, current model or resolved older one."""
    result = await session.execute(
        select(PerformanceOpportunity)
        .where(
            PerformanceOpportunity.repository_id == repository_id,
            PerformanceOpportunity.opportunity_id == opportunity_id,
        )
        .order_by(PerformanceOpportunity.performance_model_version.desc())
        .limit(1)
    )
    return result.scalars().first()


def _predicates(
    repository_id: str,
    *,
    include_unverified: bool = False,
    include_measured_hotspots: bool = True,
    **params: Any,
) -> list[Any]:
    """The ``WHERE`` for *params* over open rows, built from the serving layer's filter table.

    Opportunities on a file of a language the registry gates for performance
    are left out unless ``include_unverified``; causes minted from runtime
    evidence alone with no next step to lead with (:func:`agent_hidden`)
    unless ``include_measured_hotspots``.
    """
    from ....analysis.health.perf.serving import FILTERS
    from ....analysis.health.queue_rules import active_filters

    return [
        PerformanceOpportunity.repository_id == repository_id,
        *(() if include_measured_hotspots else (not_(agent_hidden()),)),
        ungated(
            "performance",
            PerformanceOpportunity.file_path,
            PerformanceOpportunity.biomarker_type,
            include_unverified=include_unverified,
        ),
        *(
            rule_predicate(PerformanceOpportunity, rule, value)
            for rule, value in active_filters(FILTERS, {"status": "open", **params})
        ),
    ]


async def list_performance_opportunities(
    session: AsyncSession,
    repository_id: str,
    *,
    contexts: frozenset[str] | None = None,
    boundary: str | None = None,
    confidence: str | None = None,
    actionabilities: frozenset[str] | None = None,
    proofs: frozenset[str] | None = None,
    static_costs: frozenset[str] | None = None,
    roles: frozenset[str] | None = None,
    queue_eligible: bool | None = None,
    file_paths: tuple[str, ...] | None = None,
    area_prefix: str | None = None,
    sort: str = "rank",
    limit: int = 20,
    offset: int = 0,
    include_unverified: bool = False,
    include_measured_hotspots: bool = True,
) -> tuple[list[PerformanceOpportunity], int]:
    """One page in the requested order, plus the exact total behind it.

    Both statements are index-driven and the fetched rows are the page, so cost
    tracks the page rather than the repository.
    """
    from ....analysis.health.perf.serving import sort_keys

    where = _predicates(
        repository_id,
        contexts=contexts,
        boundary=boundary,
        confidence=confidence,
        actionabilities=actionabilities,
        proofs=proofs,
        static_costs=static_costs,
        roles=roles,
        queue_eligible=queue_eligible,
        file_paths=file_paths,
        area_prefix=area_prefix,
        include_unverified=include_unverified,
        include_measured_hotspots=include_measured_hotspots,
    )
    total = int(
        (
            await session.execute(
                select(func.count()).select_from(PerformanceOpportunity).where(*where)
            )
        ).scalar_one()
    )
    rows = (
        (
            await session.execute(
                select(PerformanceOpportunity)
                .where(*where)
                .order_by(*order_by(PerformanceOpportunity, sort_keys(sort)))
                .offset(offset)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return list(rows), total


async def performance_facet_counts(
    session: AsyncSession,
    repository_id: str,
    *,
    file_paths: tuple[str, ...] | None = None,
    include_unverified: bool = False,
    scoped: bool = False,
    area_prefix: str | None = None,
    include_measured_hotspots: bool = True,
) -> list[tuple[Any, ...]]:
    """Grouped counts over every open opportunity, in one aggregate statement.

    Returned pre-aggregation, one ``(*FACET_FIELDS, count)`` tuple per group,
    so ``perf.serving.fold_facets`` can cross-filter: a facet must be counted
    with every filter applied *except* its own, or choosing one value would
    erase the alternatives.
    """
    from ....analysis.health.perf.serving import FACET_FIELDS, SCOPED_GROUP_FIELDS

    # ``scoped`` also groups by the stored queue verdict, for scope-aware facets.
    fields = SCOPED_GROUP_FIELDS if scoped else FACET_FIELDS
    columns = tuple(getattr(PerformanceOpportunity, name) for name in fields)
    result = await session.execute(
        select(*columns, func.count())
        .where(
            *_predicates(
                repository_id,
                file_paths=file_paths,
                area_prefix=area_prefix,
                include_unverified=include_unverified,
                include_measured_hotspots=include_measured_hotspots,
            )
        )
        .group_by(*columns)
    )
    return [tuple(row) for row in result.all()]


class PerformanceHeadline(NamedTuple):
    """The performance headline every surface prints, in the Performance
    view's three scopes: the default queue (worth fixing now) leads, and every
    production cause and every cause give it context."""

    now: int
    production: int
    all: int
    per_10k_loc: float | None
    """Every cause per 10K lines a performance detector ran on; ``None`` with none."""
    investigate: int = 0
    """Causes the queue holds that a person reads before acting: measured
    hotspots with no next step, stored ``investigate`` (:func:`agent_hidden`),
    which Fix first labels ``investigate``. Not in ``now``; 0 on a surface
    that leaves them out."""

    def as_dict(self) -> dict[str, Any]:
        out = self._asdict()
        # Only when there are some, so a surface without them reads as before.
        if not self.investigate:
            del out["investigate"]
        return out


async def measured_hotspot_ids(
    session: AsyncSession, repository_id: str, *, without_step: bool = False
) -> frozenset[str]:
    """The open causes minted from runtime evidence alone
    (``perf.opportunities.measured_hotspots``), for a surface that shows no
    evidence. One indexed lookup.

    ``without_step=True`` keeps only those an agent surface leaves out
    (:func:`agent_hidden`): no rule fired on what their run measured, so
    their one step is "profile it". The generated agent files, a push, leave
    out every one.
    """
    from ....analysis.health.perf.actionability import MEASURED_HOTSPOT

    which = (
        agent_hidden()
        if without_step
        else PerformanceOpportunity.biomarker_type == MEASURED_HOTSPOT
    )
    result = await session.execute(
        select(PerformanceOpportunity.opportunity_id).where(
            PerformanceOpportunity.repository_id == repository_id,
            PerformanceOpportunity.status == "open",
            which,
        )
    )
    return frozenset(result.scalars().all())


class MeasuredHotspotCounts(NamedTuple):
    """The causes an agent surface leaves out (:func:`agent_hidden`) that a
    language gate does not hold back."""

    open: int
    queued: int
    """In the default queue: only a row stored before the state moved."""
    held: int
    """Stored ``investigate``, so out of the default queue under
    ``no_strategy`` while Fix first lists them."""

    @property
    def investigate(self) -> int:
        """What the headline and the Performance view count ``investigate``."""
        return self.queued + self.held


async def measured_hotspot_counts(
    session: AsyncSession,
    repository_id: str,
    *,
    include_unverified: bool = False,
    file_paths: tuple[str, ...] | None = None,
) -> MeasuredHotspotCounts:
    """:class:`MeasuredHotspotCounts`, to take out of a stored rollup and to
    count ``investigate`` apart from ``now``. One aggregate."""
    p = PerformanceOpportunity
    row = (
        await session.execute(
            select(
                func.count(),
                func.count().filter(p.queue_eligible.is_(True)),
                func.count().filter(
                    p.queue_eligible.is_not(True), p.actionability_state == "investigate"
                ),
            ).where(
                *_predicates(
                    repository_id, include_unverified=include_unverified, file_paths=file_paths
                ),
                agent_hidden(),
            )
        )
    ).one()
    return MeasuredHotspotCounts(int(row[0]), int(row[1]), int(row[2]))


async def performance_headline(
    session: AsyncSession,
    repository_id: str,
    *,
    covered_nloc: int,
    include_unverified: bool = False,
    include_measured_hotspots: bool = True,
) -> PerformanceHeadline:
    """The one count of open performance causes, read by every surface.

    The scope sizes the Performance view's scope control shows, from the same
    grouped aggregate, so a headline never states a number that view
    contradicts. *covered_nloc* is the caller's ``PerfCoverage.covered_nloc``.
    ``include_measured_hotspots=False`` leaves out the causes an agent surface
    does not show (:func:`agent_hidden`). Otherwise those the queue holds are
    counted as ``investigate`` (their stored state keeps them out of
    ``now``), as Fix first labels them; ``production`` and ``all`` count them.
    """
    from ....analysis.health.perf.serving import scope_counts
    from .queue_counts import any_unjudged

    judged = not await any_unjudged(session, repository_id, "causes")

    async def scopes_of(with_hotspots: bool) -> dict[str, int]:
        groups = await performance_facet_counts(
            session,
            repository_id,
            include_unverified=include_unverified,
            scoped=True,
            include_measured_hotspots=with_hotspots,
        )
        return scope_counts(groups, judged=judged)

    # ``now`` without them: the same count once stored ``investigate``, and
    # right on a store from before the state moved (still ``plan_ready``).
    leading = await scopes_of(False)
    scopes = await scopes_of(True) if include_measured_hotspots else leading
    investigate = 0
    if include_measured_hotspots:
        counts = await measured_hotspot_counts(
            session, repository_id, include_unverified=include_unverified
        )
        investigate = counts.investigate
    every = scopes["all"]
    return PerformanceHeadline(
        now=leading["now"],
        production=scopes["production"],
        all=every,
        per_10k_loc=round(10000.0 * every / covered_nloc, 2) if covered_nloc > 0 else None,
        investigate=investigate,
    )


async def performance_area_counts(
    session: AsyncSession,
    repository_id: str,
    *,
    include_unverified: bool = False,
    **filters: Any,
) -> list[tuple[str, str, int]]:
    """``(file_path, actionability_state, count)`` over the rows *filters*
    (the serving layer's ``store_filters``) list, for the area facet."""
    result = await session.execute(
        select(
            PerformanceOpportunity.file_path,
            PerformanceOpportunity.actionability_state,
            func.count(),
        )
        .where(*_predicates(repository_id, include_unverified=include_unverified, **filters))
        .group_by(PerformanceOpportunity.file_path, PerformanceOpportunity.actionability_state)
    )
    return [(row[0], row[1], int(row[2])) for row in result.all()]


_ACTIONABILITY_STATES = ("plan_ready", "advisory", "investigate", "expected")
"""The states a rollup breaks down. Named, so a fifth cannot vanish silently."""


class PerformanceFileRollup(NamedTuple):
    """One file's open performance burden, folded from the grouped counts."""

    file_path: str
    opportunities: int
    observations: int
    plan_ready: int
    advisory: int
    investigate: int
    expected: int
    best_rank: int
    """Lowest ``rank_position`` on the file, so a map can rank files by cause."""
    queued: int = 0
    """Causes in the default queue: what a map colours, as the headline leads with them."""
    queued_states: frozenset[str] = frozenset()
    """The actionability states among those queued causes."""


async def gated_performance_counts(
    session: AsyncSession, repository_id: str, *, include_unverified: bool = False
) -> dict[str, dict]:
    """The open opportunities a language gate holds back, by language."""
    return await gated_counts(
        session,
        "performance",
        PerformanceOpportunity,
        PerformanceOpportunity.repository_id == repository_id,
        PerformanceOpportunity.status == "open",
        kind_col=PerformanceOpportunity.biomarker_type,
        include_unverified=include_unverified,
    )


def fold_rollups(groups: Any) -> list[PerformanceFileRollup]:
    """One rollup per file from the grouped ``performance_file_rollups`` rows."""
    folded: dict[str, dict[str, int]] = {}
    queued_states: dict[str, set[str]] = {}
    for path, state, count, observations, best_rank, eligible in groups:
        if not path:
            continue
        # The stored verdict: a row stored before causes were judged counts as
        # not queued until the next index judges it.
        if eligible:
            queued_states.setdefault(path, set()).add(state)
        row = folded.setdefault(
            path,
            {
                "opportunities": 0,
                "observations": 0,
                "plan_ready": 0,
                "advisory": 0,
                "investigate": 0,
                "expected": 0,
                "best_rank": best_rank or 0,
                "queued": 0,
            },
        )
        row["queued"] += int(count or 0) if eligible else 0
        row["opportunities"] += int(count or 0)
        row["observations"] += int(observations or 0)
        if state in _ACTIONABILITY_STATES:
            row[state] += int(count or 0)
        row["best_rank"] = min(row["best_rank"], int(best_rank or 0))
    rollups = [
        PerformanceFileRollup(
            file_path=path,
            opportunities=row["opportunities"],
            observations=row["observations"],
            plan_ready=row["plan_ready"],
            advisory=row["advisory"],
            investigate=row["investigate"],
            expected=row["expected"],
            best_rank=row["best_rank"],
            queued=row["queued"],
            queued_states=frozenset(queued_states.get(path, ())),
        )
        for path, row in folded.items()
    ]
    return rollups


async def performance_file_rollups(
    session: AsyncSession,
    repository_id: str,
    *,
    file_paths: tuple[str, ...] | None = None,
) -> list[PerformanceFileRollup]:
    """Per-file burden for every file carrying an open opportunity.

    One indexed aggregate over ``(repository_id, status, file_path)`` returning
    a few rows per file rather than one per observation, so a caller
    that needs the whole repository still pays a grouped scan and not a
    per-file query. Ordered best-rank first, which is the order a bounded map
    feed admits files in.
    """
    where = _predicates(repository_id, file_paths=file_paths)
    result = await session.execute(
        select(
            PerformanceOpportunity.file_path,
            PerformanceOpportunity.actionability_state,
            func.count(),
            func.sum(PerformanceOpportunity.observations_total),
            func.min(PerformanceOpportunity.rank_position),
            PerformanceOpportunity.queue_eligible,
        )
        .where(*where)
        .group_by(
            PerformanceOpportunity.file_path,
            PerformanceOpportunity.actionability_state,
            PerformanceOpportunity.queue_eligible,
        )
    )
    rollups = fold_rollups(result.all())
    # Best rank first, then path, so the order a cap is applied against is
    # total and does not move between two reads of the same store.
    rollups.sort(key=lambda r: (r.best_rank, r.file_path))
    return rollups


async def get_performance_plan_rows(
    session: AsyncSession, repository_id: str, opportunity_ids: list[str]
) -> dict[str, RefactoringSuggestion]:
    """The plans the last analysis built for these opportunities, whatever a
    person decided about them, in one indexed batch per id chunk."""
    rows = await scalars_in(
        session,
        select(RefactoringSuggestion).where(
            RefactoringSuggestion.repository_id == repository_id,
            RefactoringSuggestion.refactoring_type == _PLAN_TYPE,
        ),
        RefactoringSuggestion.opportunity_id,
        opportunity_ids,
    )
    matches: dict[str, RefactoringSuggestion] = {}
    # A plan someone decided under an older plan model stays stored beside the
    # current one; the newest model's row is the plan.
    for row in sorted(rows, key=lambda row: (row.model_version, row.id)):
        if not plan_is_gone(row.status, row.status_reason):
            matches[row.opportunity_id] = row
    return matches


async def list_opportunity_evidence(
    session: AsyncSession,
    repository_id: str,
    opportunity_id: str,
    *,
    limit: int = 8,
    offset: int = 0,
    total: int | None = None,
) -> tuple[list[Any], int]:
    """One page of the observations behind a cause, and their exact total.

    A caller holding the opportunity row already knows the total, and it is the
    same number over the same rows in the same transaction, so passing it in
    saves a count.
    """
    where = [
        HealthFinding.repository_id == repository_id,
        HealthFinding.status == "open",
        HealthFinding.dimension == "performance",
        HealthFinding.opportunity_id == opportunity_id,
    ]
    if total is None:
        total = int(
            (
                await session.execute(select(func.count()).select_from(HealthFinding).where(*where))
            ).scalar_one()
        )
    rows = (
        await session.execute(
            select(*_OBSERVATION_COLUMNS)
            .where(*where)
            .order_by(
                HealthFinding.file_path.asc(),
                HealthFinding.line_start.asc(),
                HealthFinding.id.asc(),
            )
            .offset(offset)
            .limit(limit)
        )
    ).all()
    return list(rows), total


async def list_evidence_for_opportunities(
    session: AsyncSession,
    repository_id: str,
    opportunity_ids: list[str],
    *,
    per_opportunity: int = 3,
) -> dict[str, list[Any]]:
    """A few evidence rows for each opportunity on a page, in one statement.

    Ranked inside the database rather than fetched and trimmed afterwards, so
    a page containing one very large cause still reads a bounded number of
    rows. Both supported backends implement the window function this uses.
    """
    if not opportunity_ids or per_opportunity <= 0:
        return {}
    ranked = (
        select(
            *_OBSERVATION_COLUMNS,
            func.row_number()
            .over(
                partition_by=HealthFinding.opportunity_id,
                order_by=(
                    HealthFinding.file_path.asc(),
                    HealthFinding.line_start.asc(),
                    HealthFinding.id.asc(),
                ),
            )
            .label("position"),
        )
        .where(
            HealthFinding.repository_id == repository_id,
            HealthFinding.status == "open",
            HealthFinding.dimension == "performance",
            HealthFinding.opportunity_id.in_(opportunity_ids),
        )
        .subquery()
    )
    rows = (await session.execute(select(ranked).where(ranked.c.position <= per_opportunity))).all()
    grouped: dict[str, list[Any]] = {}
    for row in sorted(rows, key=lambda item: item.position):
        grouped.setdefault(row.opportunity_id, []).append(row)
    return grouped


async def get_health_finding_by_public_id(
    session: AsyncSession, repository_id: str, public_id: str
) -> HealthFinding | None:
    """One finding by its quoted public id, through the index."""
    result = await session.execute(
        select(HealthFinding)
        .where(
            HealthFinding.repository_id == repository_id,
            HealthFinding.public_id == public_id,
        )
        .limit(1)
    )
    return result.scalars().first()


# ---------------------------------------------------------------------------
# Measured costs: what stored runs measured, beside the static causes
# ---------------------------------------------------------------------------

_MEASURED_TESTS = 3


async def measured_costs(
    session: AsyncSession,
    repository_id: str,
    *,
    limit: int = 10,
    now: datetime | None = None,
    run_id: str | None = None,
    comparisons: Iterable[Any] = (),
    symbol_ids: Collection[str] | None = None,
) -> dict[str, Any] | None:
    """What each workload's newest stored run that ranks any function
    measured, ranked by what it costs.

    *run_id* keeps that one run (a workload's listed run); any other id ranks
    nothing here and gives ``None``. *symbol_ids* keeps those functions' rows
    only, before the *limit* cut (the rows a measured hotspot carries); each
    group's ``total`` then counts the kept rows.

    Read at request time from ``workload_hotness``, which every ingest and
    update rebuilds, so nothing new is stored and an index without evidence
    pays one indexed lookup. ``None`` when no function is ranked: callers add
    nothing then, and every output stays as it was.

    - ``measured``: one block per run in a workload class that may lead
      (``evidence.hotness.LEAD_CLASSES``), newest run first, each with at most
      *limit* of its ranked functions, best rank first. A function two
      workloads rank is listed under each.
    - ``measured_in_tests``: the same for ``unit_test`` runs, listed apart and
      never leading.
    - ``statements``: each production statement workload's newest run
      (``crud.statement_costs``) with the functions that issue its statements,
      by statement time: a row's ``share`` is of the window's stored
      statement time and its ``statements`` holds calls, total and mean ms.
      Only a statement the join put on exactly one function counts toward
      it; each run counts the rest by label in ``unattributed``. A run whose
      statements joined no function is listed with no rows (not with
      *symbol_ids*), so its ``unattributed`` still shows. A row whose costliest
      statement a loop sends once per item carries that next step
      (``evidence.statement_step``); such a row confirms and leads the
      function's database loop cause on Fix first (:func:`_statement_led_rows`),
      never mints a hotspot of its own, and no other statement row leads; its
      ``verify`` is the next production window, never a benchmark (a local
      benchmark does not measure a production statement).
    - ``routes``: the same for each production route workload's newest run
      (``crud.route_costs``): one row per handler the route join named, by
      request time; a row's ``share`` is of the window's stored request time
      and its ``routes`` holds requests, total, mean and p95 ms, errors and
      its routes. Each run counts the routes on no handler in
      ``unattributed``. Listed, never leading, as statements are.
    - Each group carries ``total``: its ranked rows before the *limit* cut.

    Each run names its basis (workload class and name, commit, age, samples)
    and where its time went (``repo_self_share``, ``wait_share``,
    ``library_share``, ``unattributed_share``). A run listed in place of its
    workload's newer run, which ranks nothing, names that run and why in
    ``newer_run`` (``crud.newer_unranked``). Each row's ``share`` is the function's self time (its
    cost: built-ins and libraries it called included, waits excluded) with its
    interval; ``inclusive`` is context. A row carries the function's
    lines, production callers (the ones the run measured first, with the share
    each drove), owner, tests (``tests_basis``: the
    per-test map's tests that ran it, else nearest by call graph), its
    ``next_step`` from what the run measured inside it, one ``verify`` command
    (a benchmark that measures it, else its workload's rerun:
    ``evidence.action_row.row_verify``) and, when an open static performance
    cause sits on it and that cause's evidence runs in production code,
    ``on_static_findings`` with the cause ids. *comparisons*
    (``evidence.compare``), when the host read them, add ``slower`` to a row
    they name. A profile row whose function issues statements the join put on
    it carries ``database`` (``evidence.measured_fold.database_time``): their
    share of the newest production window's statement time, beside its self
    share, never ranked with it. Each row is
    ``evidence.action_row.action_row``'s JSON form. Stale evidence and code
    outside production are never rows.
    """
    from ....evidence.action_row import route_facts
    from ....evidence.hotness import LEAD_CLASSES
    from ....evidence.measured_fold import database_time
    from ....ingestion.symbol_identity import file_of_symbol
    from .evidence import (
        newer_unranked,
        ranked_by_workload,
        route_costs,
        statement_costs,
        step_findings,
    )

    ranked = await ranked_by_workload(session, repository_id)
    # A relationship row names first the readers a leading run measured,
    # however the request filters the runs, so the row reads the same.
    shares = _self_shares(
        [(run, rows) for run, rows in ranked if run.workload_class in LEAD_CLASSES]
    )
    if run_id is not None:
        ranked = [(run, rows) for run, rows in ranked if run.id == run_id]
    # A verdict reads its whole run (a caller or helper may sit past the cut).
    whole = [(run, rows) for run, rows in ranked if run.workload_class in LEAD_CLASSES]
    changed = await _changed_since(session, repository_id, whole)
    if symbol_ids is not None:
        ranked = [(run, [r for r in rows if r.symbol_id in symbol_ids]) for run, rows in ranked]
    # A window whose statements joined no function still lists its run, so
    # where its time went (``unattributed``) shows; a hotspot's rows do not.
    all_statements = await statement_costs(session, repository_id)
    all_routes = await route_costs(session, repository_id)
    # Whether production windows name the calls, read before any filter so a
    # run's note does not move with one.
    windows = bool(all_statements or all_routes)
    # Each function's database time, from the newest window naming it, before
    # any filter: a profile row carries it beside its self share.
    database = database_time(all_statements)
    statements = _window_runs(all_statements, run_id, symbol_ids, keep_unjoined=True)
    routes = _window_runs(all_routes, run_id, symbol_ids)
    benchmarks = await _benchmark_group(session, repository_id, limit, now, run_id)
    groups: dict[str, list[tuple[Any, list[Any]]]] = {"measured": [], "measured_in_tests": []}
    for run, rows in ranked:
        if run.workload_class in LEAD_CLASSES:
            groups["measured"].append((run, rows))
        elif run.workload_class == "unit_test":
            groups["measured_in_tests"].append((run, rows))
    if not any(groups.values()) and not statements and not routes:
        return {"benchmarks": benchmarks} if benchmarks else None
    # ``limit=0`` keeps each group's runs and total with no rows.
    shown = {
        key: [(run, rows[: max(limit, 0)]) for run, rows in runs] for key, runs in groups.items()
    }
    statement_rows = [r for found in statements for r in found.rows[: max(limit, 0)]]
    # A relationship's row names no function: no lines, callers, tests or step.
    function_rows = [r for r in statement_rows if r.issuer == "function"]
    route_rows = [r for found in routes for r in found.rows[: max(limit, 0)]]
    ids = sorted(
        {r.symbol_id for runs in shown.values() for _, rows in runs for r in rows}
        | {r.symbol_id for r in function_rows}
        | {r.symbol_id for r in route_rows}
    )
    spans = await _symbol_spans(session, repository_id, {file_of_symbol(i) for i in ids})
    covered = await _static_causes_on(session, repository_id, set(ids), spans)
    context = await _function_context(session, repository_id, ids, spans)
    pairs = {(r.run_id, r.symbol_id) for runs in shown.values() for _, rows in runs for r in rows}
    # Every ranked row of a leading run, so a verdict never moves with the limit.
    # Bounded: a run ranks at most ``evidence.rank_top_n`` functions (10 by default).
    pairs |= {(r.run_id, r.symbol_id) for _, rows in whole for r in rows}
    costs = await _run_costs(session, repository_id, pairs)
    # The static findings a next step reads, for the rows whose run measured inside them.
    findings = await step_findings(
        session,
        repository_id,
        [
            _Costed(sid, drivers, inside, run)
            for (run, sid), (inside, drivers) in costs.items()
            if inside
        ],
    )
    by_run = {run.id: run for run, _ in ranked}
    found = {
        pair: _explain(pair[1], by_run[pair[0]], costs.get(pair, (None, None)), findings)
        for pair in pairs
    }
    coverings = await _coverings(session, repository_id, whole)
    verdicts = _run_verdicts(whole, found, costs, coverings)
    verdicts = await _template_loads(
        session, repository_id, whole, found, verdicts, all_statements, costs
    )
    through = await driven_through(
        session,
        repository_id,
        {(r.run_id, r.symbol_id) for runs in shown.values() for _, rows in runs for r in rows},
    )
    no_calls = await _runs_without_calls(session, whole)
    comparisons = list(comparisons)
    listed = [run for runs in groups.values() for run, _ in runs]
    newer = await newer_unranked(session, repository_id, listed)
    at = now or _now_utc()
    view: dict[str, Any] = {}
    for key, runs in shown.items():
        if runs:
            view[key] = {
                "runs": [
                    _measured_run(
                        run,
                        rows,
                        at,
                        newer.get(run.id),
                        changed.get(run.id),
                        windows=_names_calls(run, windows) if key == "measured" else None,
                        covering=coverings.get(run.id),
                        calls_recorded=run.id not in no_calls,
                    )
                    for run, rows in groups[key]
                ],
                "rows": [
                    _measured_row(
                        r,
                        run,
                        spans,
                        context,
                        covered,
                        costs.get((r.run_id, r.symbol_id), (None, None)),
                        found[(r.run_id, r.symbol_id)],
                        verdicts.get((r.run_id, r.symbol_id)),
                        comparisons,
                        through.get((r.run_id, r.symbol_id)),
                        # Production work only: a unit-test run's row stays apart.
                        database.get(r.symbol_id) if key == "measured" else None,
                    )
                    for run, rows in runs
                    for r in rows
                ],
                "total": sum(len(rows) for _, rows in groups[key]),
            }
    if statements:
        view["statements"] = await _statement_group(
            session,
            repository_id,
            statements,
            statement_rows,
            (spans, context, covered),
            at,
            shares,
        )
    if routes:
        by_run = {found.run.id: found.run for found in routes}
        view["routes"] = {
            "runs": [_route_run(found, at) for found in routes],
            "rows": [
                _window_row(r, by_run[r.run_id], spans, context, covered, routes=route_facts(r))
                for r in route_rows
            ],
            "total": sum(len(found.rows) for found in routes),
        }
    if benchmarks:
        view["benchmarks"] = benchmarks
    return view or None


async def _benchmark_group(
    session: AsyncSession,
    repository_id: str,
    limit: int,
    now: datetime | None,
    run_id: str | None,
) -> dict[str, Any] | None:
    """Each workload's newest benchmark run: per result, the benchmark, the
    production function it measures and its numbers per operation
    (``evidence.benchmarks``). ``None`` when no benchmark result is stored."""
    from ....evidence.benchmarks import benchmark_view
    from ....evidence.benchmarks import measured_functions as benchmarked_functions
    from ....evidence.hotness import newest_runs
    from .evidence import benchmark_callees, benchmark_results, benchmark_runs

    # Only each workload's newest run speaks, as for profiles: an older id keeps nothing.
    runs = await benchmark_runs(session, repository_id)
    newest = newest_runs(runs)
    runs = [run for run in runs if run.id in newest and run_id in (None, run.id)]
    if not runs:
        return None
    results = await benchmark_results(session, sorted(run.id for run in runs))
    callees = await benchmark_callees(session, repository_id, {r.symbol_id for r in results})
    view = benchmark_view(
        runs, results, benchmarked_functions(list(callees), callees), limit=max(limit, 0)
    )
    if view is None:
        return None
    at = now or _now_utc()
    by_id = {run.id: run for run in runs}
    return {
        "runs": [_benchmark_run(by_id[i], at) for i in view["run_ids"]],
        "rows": view["rows"],
        "total": view["total"],
    }


def _run_age(run: Any, at: datetime) -> dict[str, Any]:
    """``measured_at`` and ``age_days`` of *run* at *at*: both null when the run
    stored no measurement time, since its ingest time is not when it ran (a
    profile can be added weeks after it was recorded)."""
    measured_at = as_utc(run.measured_at)
    return {
        "measured_at": measured_at.isoformat() if measured_at else None,
        "age_days": max((at - measured_at).days, 0) if measured_at else None,
    }


def _benchmark_run(run: Any, at: datetime) -> dict[str, Any]:
    """A benchmark run's basis: workload, commit and age."""
    return {
        "run_id": run.id,
        "workload_class": run.workload_class,
        "workload_name": run.workload_name,
        "commit": run.commit_sha,
        **_run_age(run, at),
    }


async def _symbol_spans(
    session: AsyncSession, repository_id: str, paths: set[str]
) -> dict[str, list[Any]]:
    """Every indexed symbol's span and kind in *paths*, per file."""
    from ...models import WikiSymbol

    out: dict[str, list[Any]] = {}
    for batch in chunked(sorted(paths)):
        result = await session.execute(
            select(
                WikiSymbol.file_path,
                WikiSymbol.symbol_id,
                WikiSymbol.start_line,
                WikiSymbol.end_line,
                WikiSymbol.kind,
            ).where(WikiSymbol.repository_id == repository_id, WikiSymbol.file_path.in_(batch))
        )
        for row in result:
            out.setdefault(row.file_path, []).append(row)
    return out


async def _static_causes_on(
    session: AsyncSession,
    repository_id: str,
    symbol_ids: set[str],
    spans: dict[str, list[Any]],
) -> dict[str, set[str]]:
    """The open static performance causes on each of *symbol_ids* that has one.

    On a function means the cause's edit site is the function, or an open
    performance finding's line falls inside it and in no narrower symbol.
    A finding with no line names no function, and one with no cause id has
    no listed cause to carry the measurement, so neither covers a function.
    Only a cause whose evidence runs in production code links: a cause seen
    only from tests says nothing about a production measurement.
    """
    from ....analysis.health.perf.actionability import MEASURED_HOTSPOT
    from ....symbol_spans import symbol_at

    out: dict[str, set[str]] = {}
    for batch in chunked(sorted(symbol_ids)):
        result = await session.execute(
            select(
                PerformanceOpportunity.intervention_symbol, PerformanceOpportunity.opportunity_id
            ).where(
                PerformanceOpportunity.repository_id == repository_id,
                PerformanceOpportunity.status == "open",
                PerformanceOpportunity.intervention_symbol.in_(batch),
                # A cause the measurement itself minted is no static cause.
                PerformanceOpportunity.biomarker_type != MEASURED_HOTSPOT,
            )
        )
        for symbol_id, opportunity_id in result:
            out.setdefault(symbol_id, set()).add(opportunity_id)
    for batch in chunked(sorted(spans)):
        result = await session.execute(
            select(
                HealthFinding.file_path, HealthFinding.line_start, HealthFinding.opportunity_id
            ).where(
                HealthFinding.repository_id == repository_id,
                HealthFinding.dimension == "performance",
                HealthFinding.status == "open",
                HealthFinding.file_path.in_(batch),
            )
        )
        for path, line, opportunity_id in result:
            held = symbol_at(spans[path], line) if line else None
            if opportunity_id and held is not None and held.symbol_id in symbol_ids:
                out.setdefault(held.symbol_id, set()).add(opportunity_id)
    production: set[str] = set()
    for batch in chunked(sorted({i for ids in out.values() for i in ids})):
        result = await session.execute(
            select(PerformanceOpportunity.opportunity_id).where(
                PerformanceOpportunity.repository_id == repository_id,
                PerformanceOpportunity.status == "open",
                PerformanceOpportunity.execution_context == "production",
                PerformanceOpportunity.opportunity_id.in_(batch),
            )
        )
        production.update(result.scalars())
    linked = {sid: ids & production for sid, ids in out.items()}
    return {sid: ids for sid, ids in linked.items() if ids}


class _FunctionContext(NamedTuple):
    callers_total: dict[str, int]
    callers: dict[str, list[str]]
    # Owner and last change from the function's own lines (``git_function_blame``).
    history: dict[str, dict[str, Any]]
    tests: dict[str, Any]
    # The command rerunning the benchmarks that measure the function.
    benchmark: dict[str, str]
    # Per constructor, the callers reaching it only by constructing its class.
    constructs: dict[str, set[str]]
    # The callers whose every link to the function is a guess.
    guessed: dict[str, set[str]]


class _Costed(NamedTuple):
    """A shown row as ``step_findings`` reads it: the function, what its run
    measured calling it and inside it, and the run (a loop must have run in it)."""

    symbol_id: str
    drivers_json: str | None
    inside_json: str | None
    run_id: str


async def _function_context(
    session: AsyncSession,
    repository_id: str,
    symbol_ids: list[str],
    spans: dict[str, list[Any]],
) -> _FunctionContext:
    """Callers, owner, last change, tests and benchmark command of *symbol_ids*,
    from the stores ``get_context`` reads: graph edges, function blame, the
    per-test map and the function test map. *spans* are the indexed symbols'
    lines per file.

    Only production callers (``code_origin``) are listed and counted: a
    measured production function's callers say who pays for it in production,
    and test, tooling, generated or example code does not. ``callers`` keeps
    every one, best first; each row lists the ones its run measured first.
    Tests are the ones the per-test map saw run the function's lines (*spans*),
    or its nearest by call graph where the map lacks its file
    (``evidence.function_tests.row_tests``). A benchmark that calls the
    function or ran its lines is its verify command, never a test.
    """
    from ....evidence.function_tests import benchmark_command, is_benchmark, row_tests
    from ....evidence.ingest import load_origins
    from ....ingestion.models import CALLER_EDGE_TYPES
    from ....ingestion.symbol_identity import file_of_symbol
    from ..git import function_owner_history
    from ..graph import get_node_degree_counts_bulk
    from .function_facts import tests_for_functions
    from .health import health_exclude_spec

    if not symbol_ids:
        return _FunctionContext({}, {}, {}, {}, {}, {}, {})
    # Which functions the graph knows: an unknown one has no caller count at all.
    exclude_spec = await health_exclude_spec(session, repository_id)
    degrees = await get_node_degree_counts_bulk(
        session,
        repository_id,
        symbol_ids,
        edge_types=sorted(CALLER_EDGE_TYPES),
        exclude_spec=exclude_spec,
    )
    constructs: dict[str, set[str]] = {}
    guessed: dict[str, set[str]] = {}
    sources = await _callers_of(session, repository_id, symbol_ids, constructs, guessed)
    origins = await load_origins(
        session, repository_id, {file_of_symbol(s) for found in sources.values() for s in found}
    )
    production = {
        # A guess after every known caller.
        sid: sorted(
            (s for s in found if origins.get(file_of_symbol(s)) == "production"),
            key=guessed[sid].__contains__,
        )
        for sid, found in sources.items()
    }
    # A benchmark reaches a function by its direct calls, as before constructions were listed.
    direct = {
        sid: [s for s in found if s not in constructs.get(sid, ())]
        for sid, found in sources.items()
    }
    reach, ran = await _benchmark_reach(session, repository_id, symbol_ids, spans, direct)
    near = await tests_for_functions(session, repository_id, symbol_ids)
    # The nearest tests are asked too, so a stored benchmark there is never listed as a test.
    listed = {t.selector for found in near.values() for t in found}
    stored = await _stored_benchmarks(session, repository_id, set().union(listed, *reach.values()))
    benchmark = {
        sid: command
        for sid, found in reach.items()
        if (command := benchmark_command(b for b in found if is_benchmark(b, stored)))
    }
    return _FunctionContext(
        callers_total={i: len(production.get(i, ())) for i in symbol_ids if i in degrees},
        callers={sid: found for sid, found in production.items() if found},
        history=await function_owner_history(
            session,
            repository_id,
            [
                (s.symbol_id, s.start_line, s.end_line)
                for i in symbol_ids
                for s in spans.get(file_of_symbol(i), ())
                if s.symbol_id == i
            ],
        ),
        tests={
            sid: row_tests(ran.get(sid), near.get(sid), k=_MEASURED_TESTS, benchmarks=stored)
            for sid in symbol_ids
        },
        benchmark=benchmark,
        constructs=constructs,
        guessed=guessed,
    )


async def _benchmark_reach(
    session: AsyncSession,
    repository_id: str,
    symbol_ids: list[str],
    spans: dict[str, list[Any]],
    sources: dict[str, list[str]],
) -> tuple[dict[str, set[str]], dict[str, Any]]:
    """``(reach, ran)``: per function, the selectors that may benchmark it (its
    direct callers, *sources*, and the tests the per-test map saw run its lines
    in *spans*), and what the map read (``crud.tests_running_spans``)."""
    from ....evidence.function_tests import runnable_test
    from .coverage_map import tests_running_spans

    wanted = set(symbol_ids)
    lines = {
        s.symbol_id: (path, s.start_line, s.end_line)
        for path, held in spans.items()
        for s in held
        if s.symbol_id in wanted and s.start_line and s.end_line
    }
    ran = await tests_running_spans(session, repository_id, lines)
    ran_tests = {sid: {runnable_test(t, f) for t, f, _ in found} for sid, found in ran.items()}
    # A benchmark is a direct caller or a test that ran the function's lines.
    reach = {sid: {*sources.get(sid, ()), *ran_tests.get(sid, ())} for sid in symbol_ids}
    return reach, ran


#: Symbol kinds a change's measured functions are read from: function level only.
_CALLABLE_KINDS = ("function", "method", "constructor")


async def measured_in_change(
    session: AsyncSession, repository_id: str, changed: dict[str, set[int]]
) -> list[Any]:
    """The production functions *changed* (``{path: new-side lines}``) edits
    that a measurement speaks for, each with its verify command
    (``evidence.change_measured.measured_changes``): ranked by a workload in a
    class that may lead, or measured by a benchmark with stored results.

    A function is edited when a changed line falls inside it and in no
    narrower callable. Lines are the change's new side, read against the
    indexed spans: a change far ahead of the index can miss a function that
    moved (the upgrade is moving the lines to the indexed commit's numbers
    with ``indexed_lines``). Functions outside
    production code (``code_origin``) are never measured. Empty when the
    index holds no evidence, after two one-row reads.
    """
    from ....evidence.change_measured import Ranked, measured_changes
    from ....evidence.function_tests import benchmark_command
    from ....evidence.ingest import load_origins
    from ....symbol_spans import symbol_at
    from ...models import EvidenceBenchmarkResult, EvidenceRun, WorkloadHotness

    if not await _holds_any(session, repository_id, (WorkloadHotness, EvidenceBenchmarkResult)):
        return []
    origins = await load_origins(session, repository_id, changed)
    files = {p for p in changed if origins.get(p) == "production"}
    if not files:
        return []
    spans = await _symbol_spans(session, repository_id, files)
    edited: list[str] = []
    for path, held in spans.items():
        lines = sorted(changed[path])
        touched = [s for s in held if s.kind in _CALLABLE_KINDS and _holds_a_line(s, lines)]
        # Each line is charged to the narrowest callable holding it, so an
        # outer function edited in its own body stays edited beside a nested one.
        here = {span.symbol_id for n in lines if (span := symbol_at(touched, n)) is not None}
        edited += sorted(here)
    if not edited:
        return []
    ranked: list[tuple[str, Ranked]] = []
    for batch in chunked(sorted(set(edited))):
        result = await session.execute(
            select(
                WorkloadHotness.symbol_id,
                EvidenceRun.workload_name,
                EvidenceRun.workload_class,
                WorkloadHotness.rank,
                EvidenceRun.workload_command,
            )
            .join(EvidenceRun, EvidenceRun.id == WorkloadHotness.run_id)
            .where(
                WorkloadHotness.repository_id == repository_id,
                WorkloadHotness.symbol_id.in_(batch),
            )
        )
        ranked += [
            (sid, Ranked(name, cls, rank, command))
            for sid, name, cls, rank, command in result.tuples()
        ]
    sources = await _callers_of(session, repository_id, edited)
    reach, ran = await _benchmark_reach(session, repository_id, edited, spans, sources)
    # Measured means a stored result: a benchmark nobody ran measured nothing yet.
    stored = await _stored_benchmarks(session, repository_id, set().union(*reach.values()))
    benchmarks = {
        sid: command
        for sid, found in reach.items()
        if (command := benchmark_command(b for b in found if b in stored))
    }
    tests = await _rerun_tests(session, repository_id, ranked, benchmarks, ran, stored)
    return measured_changes(edited, ranked, benchmarks, tests)


async def function_row_tests(
    session: AsyncSession, repository_id: str, symbol_ids: Collection[str]
) -> dict[str, Any]:
    """The tests of each of *symbol_ids* as a measured row names them
    (``evidence.function_tests.row_tests``: the per-test map's tests that ran
    its lines, else its nearest by call graph; benchmarks never), for a
    surface that lists a function beside what it covers (an error group's
    ``raised_in``). ``{symbol id: RowTests}``."""
    from ....evidence.function_tests import row_tests, runnable_test
    from ....ingestion.symbol_identity import file_of_symbol
    from .coverage_map import tests_running_spans
    from .function_facts import tests_for_functions

    wanted = sorted(set(symbol_ids))
    if not wanted:
        return {}
    spans = await _symbol_spans(session, repository_id, {file_of_symbol(s) for s in wanted})
    lines = {
        s.symbol_id: (path, s.start_line, s.end_line)
        for path, held in spans.items()
        for s in held
        if s.symbol_id in wanted and s.start_line and s.end_line
    }
    ran = await tests_running_spans(session, repository_id, lines)
    near = await tests_for_functions(session, repository_id, wanted)
    # As the measured row does: a stored benchmark among them is never a test.
    named = {t.selector for found in near.values() for t in found} | {
        runnable_test(t, f) for found in ran.values() for t, f, _ in found
    }
    stored = await _stored_benchmarks(session, repository_id, named)
    return {
        sid: row_tests(ran.get(sid), near.get(sid), k=_MEASURED_TESTS, benchmarks=stored)
        for sid in wanted
    }


async def _rerun_tests(
    session: AsyncSession,
    repository_id: str,
    ranked: list[tuple[str, Any]],
    benchmarks: dict[str, str],
    ran: dict[str, Any],
    stored: set[str],
) -> dict[str, list[str]]:
    """The tests of each function an entry point ranks and no benchmark
    measures, as its measured row names them (``evidence.function_tests.row_tests``):
    the ones its ``perf measure`` verify runs as the behaviour check."""
    from ....evidence.function_tests import row_tests
    from .function_facts import tests_for_functions

    wanted = sorted(
        {sid for sid, row in ranked if row.workload_class == "entry_point"} - set(benchmarks)
    )
    if not wanted:
        return {}
    near = await tests_for_functions(session, repository_id, wanted)
    # As the row does: a stored benchmark among the nearest tests is never a test.
    listed = {t.selector for found in near.values() for t in found}
    stored = stored | await _stored_benchmarks(session, repository_id, listed)
    out: dict[str, list[str]] = {}
    for sid in wanted:
        found = row_tests(ran.get(sid), near.get(sid), k=_MEASURED_TESTS, benchmarks=stored)
        if found.tests:
            out[sid] = found.tests
    return out


def _holds_a_line(span: Any, lines: list[int]) -> bool:
    """Whether *span* holds one of the sorted *lines*: a bisect, not a scan."""
    i = bisect_left(lines, span.start_line)
    return i < len(lines) and lines[i] <= span.end_line


async def _holds_any(session: AsyncSession, repository_id: str, tables: tuple[Any, ...]) -> bool:
    """Whether any of *tables* has a row for the repository."""
    for table in tables:
        found = await session.execute(
            select(table.repository_id).where(table.repository_id == repository_id).limit(1)
        )
        if found.first() is not None:
            return True
    return False


async def _stored_benchmarks(
    session: AsyncSession, repository_id: str, symbol_ids: set[str]
) -> set[str]:
    """The symbols among *symbol_ids* a stored benchmark result names."""
    from ...models import EvidenceBenchmarkResult

    out: set[str] = set()
    for batch in chunked(sorted(symbol_ids)):
        result = await session.execute(
            select(EvidenceBenchmarkResult.symbol_id)
            .where(
                EvidenceBenchmarkResult.repository_id == repository_id,
                EvidenceBenchmarkResult.symbol_id.in_(batch),
            )
            .distinct()
        )
        out.update(result.scalars())
    return out


async def _callers_of(
    session: AsyncSession,
    repository_id: str,
    symbol_ids: list[str],
    constructs: dict[str, set[str]] | None = None,
    guessed: dict[str, set[str]] | None = None,
) -> dict[str, list[str]]:
    """Every caller of each of *symbol_ids*, once each, most confident first.

    One statement per chunk of ids for all of them, so the cost is the callers
    the shown functions have, not one query each.
    Given *constructs*, a Python ``__init__`` is also called by whatever
    constructs its class (``crud.construction_edges``), listed after its
    direct callers, and those reaching it only that way go into *constructs*.
    Given *guessed*, it gets the callers whose every link to the function is a guess.
    """
    from ....ingestion.models import CALLER_EDGE_TYPES
    from ....ingestion.resolution_basis import is_guess
    from ..graph import construction_edges, get_links_into

    out: dict[str, list[str]] = {}
    known: dict[str, set[str]] = {}
    for link in await get_links_into(session, repository_id, symbol_ids, CALLER_EDGE_TYPES):
        out.setdefault(link.target, []).append(link.source)
        if not is_guess(link.origin, link.source):
            known.setdefault(link.target, set()).add(link.source)
    built = (
        await construction_edges(session, repository_id, symbol_ids)
        if constructs is not None
        else {}
    )
    for target, edges in built.items():
        direct = set(out.get(target, ()))
        added = [e.source_node_id for e in edges if e.source_node_id not in direct]
        known.setdefault(target, set()).update(
            e.source_node_id
            for e in edges
            if not is_guess(e.resolution_origin, e.source_node_id)
        )
        out.setdefault(target, []).extend(added)
        if added:
            constructs[target] = set(added)
    if guessed is not None:
        guessed.update({t: set(found) - known.get(t, set()) for t, found in out.items()})
    # One caller per function, whichever edge types link them.
    return {target: list(dict.fromkeys(found)) for target, found in out.items()}


async def _run_costs(
    session: AsyncSession, repository_id: str, pairs: set[tuple[str, str]]
) -> dict[tuple[str, str], tuple[str | None, str | None]]:
    """``{(run id, symbol id): (inside_json, drivers_json)}``: what each shown
    row's own run measured inside the function and calling it
    (``evidence_symbol_costs``), where it recorded either.

    One statement per chunk of symbol ids, narrowed to the shown runs.
    """
    from ...models import EvidenceSymbolCost

    if not pairs:
        return {}
    runs = sorted({run for run, _ in pairs})
    out: dict[tuple[str, str], tuple[str | None, str | None]] = {}
    for batch in chunked(sorted({symbol for _, symbol in pairs})):
        result = await session.execute(
            select(
                EvidenceSymbolCost.run_id,
                EvidenceSymbolCost.symbol_id,
                EvidenceSymbolCost.inside_json,
                EvidenceSymbolCost.drivers_json,
            ).where(
                EvidenceSymbolCost.repository_id == repository_id,
                EvidenceSymbolCost.run_id.in_(runs),
                EvidenceSymbolCost.symbol_id.in_(batch),
                or_(
                    EvidenceSymbolCost.inside_json.is_not(None),
                    EvidenceSymbolCost.drivers_json.is_not(None),
                ),
            )
        )
        for run_id, symbol_id, inside_json, drivers_json in result:
            if (run_id, symbol_id) in pairs:
                out[(run_id, symbol_id)] = (inside_json, drivers_json)
    return out


def _measured_run(
    run: Any,
    rows: list[Any],
    at: datetime,
    newer: dict[str, Any] | None,
    changed: list[dict[str, Any]] | None = None,
    *,
    windows: bool | None = None,
    covering: list[Any] | None = None,
    calls_recorded: bool = True,
) -> dict[str, Any]:
    """A run's basis: workload, commit, age, samples and where its time went.

    *rows* are all the run's ranked functions, not the ones a limit kept;
    *newer* is the workload's newer run this one is listed in place of. A
    production run also names its ``window`` (``evidence.status.production_window``).
    A run that may lead (*windows* not ``None``: whether production statement
    or route rows are listed) under ``evidence.status.REPO_BOUND`` repo code
    itself says why in ``note``; *changed* (:func:`_changed_since`) names the
    functions it measured whose code changed since, as ``changed_since``;
    *covering* (:func:`_coverings`) the functions that hold its time through
    one path while ranking for none of it, as ``covering``. A leading run
    that stored no calls (*calls_recorded* false, :func:`_runs_without_calls`)
    says so in ``note`` too (``evidence.status.NO_CALLS_NOTE``). Each key only
    when it holds something, so other runs do not grow.
    """
    from ....evidence.hotness import run_samples
    from ....evidence.status import (
        NO_CALLS_NOTE,
        production_window,
        run_note,
        time_split,
        unattributed_share,
    )

    out = {
        "run_id": run.id,
        "workload_class": run.workload_class,
        "workload_name": run.workload_name,
        "commit": run.commit_sha,
        **_run_age(run, at),
        "samples": run_samples(run),
        **time_split(run),
        "unattributed_share": unattributed_share(run),
        "outside_production": run.unlisted_symbols,
        "value_kind": run.value_kind,
        "ordering_only": any(r.ordering_only for r in rows),
        "newer_run": newer,
    }
    # An entry point's verify runs it, and so does a unit-test run's when a
    # question names it (``action_row.run_verify``); only when stored, so
    # other runs do not grow.
    if run.workload_command and run.workload_class in ("entry_point", "unit_test"):
        out["workload_command"] = run.workload_command
    # Production only, so other runs do not grow.
    window = production_window(run)
    if window is not None:
        out["window"] = window
    notes = [
        run_note(out, window_evidence=windows) if windows is not None else None,
        None if calls_recorded else NO_CALLS_NOTE,
    ]
    if any(notes):
        out["note"] = "; ".join(n for n in notes if n)
    if changed:
        out["changed_since"] = changed
    if covering:
        out["covering"] = [c.as_dict() for c in covering]
    return out


async def _runs_without_calls(
    session: AsyncSession, whole: list[tuple[Any, list[Any]]]
) -> set[str]:
    """The leading runs that ranked a function and stored no call inside or
    into any function they measured (no ``inside_json`` and no
    ``drivers_json`` on any of their cost rows): a run stored before calls were
    recorded, or a format file without them. Read per run, not per ranked row,
    so a function renamed since (its hotness row under the new id, its cost
    row under the old) never reads as silent, and a limit or a *symbol_ids*
    filter never moves it. One statement over the leading runs' primary key."""
    from ...models import EvidenceSymbolCost

    ids = sorted(run.id for run, rows in whole if rows)
    if not ids:
        return set()
    cost = EvidenceSymbolCost
    recorded: set[str] = set()
    for batch in chunked(ids):
        result = await session.execute(
            select(cost.run_id)
            .where(
                cost.run_id.in_(batch),
                or_(cost.inside_json.is_not(None), cost.drivers_json.is_not(None)),
            )
            .distinct()
        )
        recorded.update(result.scalars())
    return set(ids) - recorded


def _names_calls(run: Any, windows: bool) -> bool:
    """Whether production statement or route windows name the calls a production
    run waits on; another class's run is not the production traffic they saw."""
    return windows and run.workload_class == "production"


#: Functions ``changed_since`` names per run, costliest first.
_CHANGED_CAP = 3


async def _changed_since(
    session: AsyncSession, repository_id: str, ranked: list[tuple[Any, list[Any]]]
) -> dict[str, list[dict[str, Any]]]:
    """``{run id: [{symbol_id, share}]}``: functions each run measured at a cost
    its ranked rows reach (its smallest ranked self share or more) whose body
    changed since, so the run no longer ranks them (``evidence.hotness``
    freshness ``stale``). Costliest first, :data:`_CHANGED_CAP` per run.
    Ceilings: read from ``symbol_hotness``, one row per function from its
    basis run, so a function another run measured fresh is not named here; and
    a run none of whose functions still rank is not listed at all (the block's
    ``stale`` status or ``newer_run`` says so instead). ``stale`` also covers a
    function moved or deleted with no lineage, so surfaces say "changed"."""
    from ...models import SymbolHotness

    # A wait owner's row holds no self time (``evidence.hotness``): it sets no floor.
    floor = {
        run.id: min((r.self_share for r in rows if r.self_share), default=None)
        for run, rows in ranked
    }
    if not floor:
        return {}
    found = (
        await session.execute(
            select(SymbolHotness.run_id, SymbolHotness.symbol_id, SymbolHotness.self_share)
            .where(
                SymbolHotness.repository_id == repository_id,
                SymbolHotness.run_id.in_(sorted(floor)),
                SymbolHotness.freshness == "stale",
                SymbolHotness.self_share.is_not(None),
            )
            .order_by(SymbolHotness.self_share.desc(), SymbolHotness.symbol_id)
        )
    ).all()
    out: dict[str, list[dict[str, Any]]] = {}
    for run_id, symbol_id, share in found:
        least = floor.get(run_id)
        kept = out.setdefault(run_id, [])
        if least is not None and share >= least and len(kept) < _CHANGED_CAP:
            kept.append({"symbol_id": symbol_id, "share": round(share, 4)})
    return {k: v for k, v in out.items() if v}


def _measured_row(
    row: Any,
    run: Any,
    spans: dict[str, list[Any]],
    context: _FunctionContext,
    covered: dict[str, set[str]],
    costs: tuple[str | None, str | None],
    found: Any,
    verdict: Any,
    comparisons: list[Any],
    through: dict[str, dict[str, Any]] | None = None,
    database: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One ranked row of *run* as ``evidence.action_row`` builds it; *costs*
    are what its run measured inside the function and calling it, *found*
    its next step or why it has none (:func:`_explain`), *verdict* its
    run's verdict on it (:func:`_run_verdicts`), *through* the callers
    driving its caller on one path with it (:func:`driven_through`) and
    *database* its statements' time (``evidence.measured_fold.database_time``)."""
    from ....evidence.action_row import action_row
    from ....evidence.next_step import NextStep
    from ....ingestion.symbol_identity import file_of_symbol

    symbol_id = row.symbol_id
    held = spans.get(file_of_symbol(symbol_id), ())
    span = next((s for s in held if s.symbol_id == symbol_id), None)
    inside_json, drivers_json = costs
    step = found if isinstance(found, NextStep) else None
    return action_row(
        row,
        lines=(span.start_line, span.end_line) if span is not None else None,
        workload_name=run.workload_name,
        workload_class=run.workload_class,
        workload_command=run.workload_command,
        next_step=step,
        callers=context.callers.get(symbol_id, ()),
        callers_total=context.callers_total.get(symbol_id),
        constructors=context.constructs.get(symbol_id, ()),
        guessed=context.guessed.get(symbol_id, ()),
        drivers_json=drivers_json,
        tests=context.tests[symbol_id],
        history=context.history.get(symbol_id),
        benchmark=context.benchmark.get(symbol_id),
        compare=comparisons,
        static_causes=covered.get(symbol_id, ()),
        verdict=verdict,
        driven_through=through,
        inside_json=inside_json,
        database=database,
    ).as_dict()


async def _template_loads(
    session: AsyncSession,
    repository_id: str,
    whole: list[tuple[Any, list[Any]]],
    found: Mapping[tuple[str, str], Any],
    verdicts: dict[tuple[str, str], Any],
    statements: list[Any],
    costs: Mapping[tuple[str, str], tuple[str | None, str | None]],
) -> dict[tuple[str, str], Any]:
    """*verdicts* with each template row whose Jinja attribute access is one
    relationship's lazy load read through to it (``evidence.template_loads``):
    its reason names the load, its ``symbol`` the relationship's key, so the
    statement row of that relationship reads as this line's. The line is read
    as it was at the run's commit; a run with none, or a repository whose
    checkout git cannot read, reads nothing through."""
    from ....evidence.payloads import json_list
    from ....evidence.template_loads import look_through, read_through
    from ....evidence.verdict import INVESTIGATE, Verdict
    from ...models import Repository

    rows = _reading_rows(whole, found, verdicts)
    loads = await _lazy_loads(session, repository_id, statements) if rows else []
    repo = await session.get(Repository, repository_id) if loads else None
    if repo is None:
        return verdicts
    reader = _file_reader(repo.local_path)

    def look() -> list[Any]:
        return [
            read_through(
                sid,
                json_list(costs.get((run.id, sid), (None, None))[1]) or [],
                lambda path, commit=run.commit_sha: reader(commit, path),
                loads,
            )
            for run, sid in rows
        ]

    out = dict(verdicts)
    # ``git show`` blocks: off the event loop, one call per file and commit.
    for (run, symbol_id), load in zip(rows, await asyncio.to_thread(look), strict=True):
        if load is not None:
            reason = look_through(found[(run.id, symbol_id)], load)
            out[(run.id, symbol_id)] = Verdict(INVESTIGATE, reason, load.key)
    return out


def _reading_rows(
    whole: list[tuple[Any, list[Any]]],
    found: Mapping[tuple[str, str], Any],
    verdicts: Mapping[tuple[str, str], Any],
) -> list[tuple[Any, str]]:
    """``(run, template row id)`` of each template row whose verdict is
    ``investigate`` (no other row covers it, it does not wait) and whose time
    is mostly in Jinja's attribute access, in a run that names its commit."""
    from ....evidence.format_v1 import template_row_line
    from ....evidence.template_loads import reads_attribute_access
    from ....evidence.verdict import INVESTIGATE

    return [
        (run, r.symbol_id)
        for run, ranked in whole
        if run.commit_sha
        for r in ranked
        if getattr(verdicts.get((run.id, r.symbol_id)), "kind", None) == INVESTIGATE
        and template_row_line(r.symbol_id) is not None
        and reads_attribute_access(found.get((run.id, r.symbol_id)))
    ]


async def _lazy_loads(
    session: AsyncSession, repository_id: str, statements: list[Any]
) -> list[Any]:
    """The relationship rows of *statements* (``StatementRun``) whose
    relationship loads on access (its stored site's ``on_access``), as
    ``evidence.template_loads.RelationshipLoad``, each with the
    subquery-eager loads it sets off in its window
    (``template_loads.set_off_loads``)."""
    from ....evidence.template_loads import one_to_many_loads, set_off_loads, window_loads
    from ..statement_sites import relationship_loads

    def rows(window: Any) -> list[tuple[str, int, float | None, str | None]]:
        return [
            (c.symbol_id, c.calls, c.self_share, window.run.workload_name)
            for c in window.rows
            if c.issuer == "relationship"
        ]

    keys = {row[0] for window in statements for row in rows(window)}
    held = await relationship_loads(session, repository_id, keys)
    on_access = [k for k, s in held.items() if s.relationship and s.relationship.on_access]
    if not on_access:
        return []
    # Every relationship: a load two of them could send sets off nothing.
    sites = await relationship_loads(session, repository_id, None)
    parents = one_to_many_loads((s.name, s.relationship) for s in sites.values() if s.relationship)
    set_off = set_off_loads(await _relationship_statements(session, statements), parents)
    return [
        load
        for window in statements
        for load in window_loads(
            rows(window),
            on_access,
            {key: found for (run, key), found in set_off.items() if run == window.run.id},
        )
    ]


async def _relationship_statements(
    session: AsyncSession, statements: list[Any]
) -> list[tuple[str, str, str | None, float | None]]:
    """Each statement the join put on a relationship in *statements*' windows:
    ``(run id, relationship key, stored text, share of the window's
    statement time)``."""
    from ...models import EvidenceStatementStats as Stats

    windows = {w.run.id: w for w in statements}
    result = await session.execute(
        select(Stats.run_id, Stats.symbol_id, Stats.query_text, Stats.total_ms).where(
            Stats.run_id.in_(sorted(windows)),
            Stats.issuer == "relationship",
            Stats.symbol_id.is_not(None),
        )
    )
    out = []
    for run_id, key, stored, ms in result:
        whole = windows[run_id].total_ms
        share = (ms or 0.0) / whole if whole > 0 else None
        out.append((run_id, key, stored, share))
    return out


def _file_reader(root: str) -> Any:
    """``read(commit, path)``: a repo file's lines as they were at *commit* in
    the checkout at *root*; None when git cannot read it. One ``git show``
    per file and commit."""
    import subprocess
    from pathlib import Path

    from ....analysis.git_cli import run_git

    files: dict[tuple[str, str], list[str] | None] = {}

    def read(commit: str, path: str) -> list[str] | None:
        if (commit, path) not in files:
            try:
                proc = run_git(["show", f"{commit}:./{path}"], Path(root), text=False)
                ok = proc.returncode == 0
                files[(commit, path)] = (
                    proc.stdout.decode("utf-8", errors="replace").splitlines() if ok else None
                )
            except (OSError, ValueError, subprocess.SubprocessError):
                files[(commit, path)] = None
        return files[(commit, path)]

    return read


def _explain(
    symbol_id: str, run: Any, costs: tuple[str | None, str | None], findings: list[dict[str, Any]]
) -> Any:
    """A ranked row's next step, or why it has none (``evidence.action_row.row_explain``)."""
    from ....evidence.action_row import row_explain
    from ....evidence.payloads import json_list

    inside_json, drivers_json = costs
    return row_explain(
        symbol_id,
        json_list(inside_json),
        json_list(drivers_json),
        run.workload_name,
        run.workload_class,
        findings,
        run.workload_command,
        run.id,
    )


def _run_verdicts(
    whole: list[tuple[Any, list[Any]]],
    found: dict[tuple[str, str], Any],
    costs: dict[tuple[str, str], tuple[str | None, str | None]],
    coverings: dict[str, list[Any]],
) -> dict[tuple[str, str], Any]:
    """``{(run id, symbol id): Verdict}`` over each leading run's whole ranked
    list (``evidence.verdict.run_verdicts``), so a row's verdict does not move
    with the limit that shows it; a row a covering function drives reads
    covered by it (``evidence.verdict.covered_by``)."""
    from ....evidence.payloads import json_list
    from ....evidence.verdict import RunRow, covered_by, run_verdicts

    out: dict[tuple[str, str], Any] = {}
    for run, rows in whole:
        facts = [
            RunRow(
                r.symbol_id,
                found[(run.id, r.symbol_id)],
                json_list(costs.get((run.id, r.symbol_id), (None, None))[1]) or (),
            )
            for r in rows
        ]
        verdicts = run_verdicts(facts, run.workload_class)
        for symbol_id, verdict in covered_by(verdicts, coverings.get(run.id, ())).items():
            out[(run.id, symbol_id)] = verdict
    return out


async def _coverings(
    session: AsyncSession, repository_id: str, whole: list[tuple[Any, list[Any]]]
) -> dict[str, list[Any]]:
    """``{run id: [evidence.covering.Covering]}``: per leading run, the functions
    that hold its time through one shared helper while ranking for none of it.

    Named only when current production code with evidence (``symbol_hotness``)
    whose body is the one the run measured (the digest the run stored equals
    the indexed one) and more than a wrapper (``function_facts`` body tokens),
    read for the few functions over ``MIN_SHARE`` only."""
    from ....evidence.covering import MIN_SHARE, covering_callers

    out: dict[str, list[Any]] = {}
    for run, rows in whole:
        if not run.total_value:
            continue
        costs, digests = await _run_cost_rows(session, run, rows)
        ranked = {r.symbol_id for r in rows}
        named = sorted(
            c.symbol_id for c in costs if c.inclusive >= MIN_SHARE and c.symbol_id not in ranked
        )
        if not named:
            continue
        eligible, bodies = await _namable(session, repository_id, named, digests)
        held = covering_callers(costs, eligible=eligible, ranked=ranked, bodies=bodies)
        if held:
            out[run.id] = held
    return out


async def rows_driven_by(
    session: AsyncSession, rows: Iterable[tuple[str, str]], callers: Collection[str]
) -> set[tuple[str, str]]:
    """Of *rows* (``(run id, symbol id)`` of ranked profile rows), those one of
    *callers* drives at least ``evidence.covering.DRIVES`` of, over the stored
    driver paths (``evidence.covering.driven_share``), or drives at least
    ``evidence.covering.HOLDS_PART`` of and whose self time under it holds that
    share of the caller's inclusive time
    (``evidence.covering.part_under``: a cost every request runs, such as an ORM
    event listener, that this caller drives part of). Each run's functions are
    read with :func:`_run_cost_rows` at its least floor (``_WALK_FLOOR`` of the
    run): a row or a function on its path cheaper than that ends the path, so
    such a row reads as under no caller. The route row and the profile rows
    may come from different runs: the handler's code is what drives them."""
    from ...models import EvidenceRun

    by_run: dict[str, list[str]] = {}
    for run_id, symbol_id in rows:
        by_run.setdefault(run_id, []).append(symbol_id)
    out: set[tuple[str, str]] = set()
    # One read per run: a view lists a run per leading workload, a handful.
    for run_id, symbol_ids in sorted(by_run.items()):
        run = await session.get(EvidenceRun, run_id)
        if run is None or run.kind != "profile" or not run.total_value:
            continue
        costs, _ = await _run_cost_rows(session, run, [])
        by_id = {c.symbol_id: c for c in costs}
        out.update(
            (run_id, sid) for sid in symbol_ids if any(_under(sid, c, by_id) for c in callers)
        )
    return out


#: Most hops :func:`run_cost_shares` follows from a function down whole drivers.
_WHOLE_HOPS = 24


async def run_cost_shares(
    session: AsyncSession, repository_id: str, run_id: str, symbol_id: str, *, whole: float
) -> tuple[float, float, dict[str, float]] | None:
    """*symbol_id*'s ``(self, inclusive)`` shares of profile run *run_id* from
    its stored costs, as ``evidence.hotness`` gives a ranked row of the run its
    ``self_share`` and ``total_share``, and the functions it drives whole in
    the run, ranked or not: ``{symbol id: self share}``, each reached down
    stored measured callers (``drivers``) holding *whole* or more of its time
    (a driver's share is of a function's inclusive time, so only a whole one
    puts all of the function's self time under it), hop by hop.

    ``None`` where hotness gives no share or would not rank the row: a run
    that is not a profile with a total, a run that counts calls (its rows only
    order), no cost stored under *symbol_id* (an id the function had at the
    run's commit, since renamed, is not followed), or a stale body (the run is
    not at the indexed commit and the body digest it stored is not the
    indexed one). A driven function with a stale body is left out."""
    from ...models import EvidenceRun, EvidenceSymbolCost

    run = await session.get(EvidenceRun, run_id)
    if run is None or run.kind != "profile" or not run.total_value:
        return None
    cost = await session.get(EvidenceSymbolCost, (run_id, symbol_id))
    if cost is None or cost.self_value is None or cost.total_value is None:
        return None
    if await _counts_calls(session, run_id):
        return None
    rows = (
        await session.execute(
            select(
                EvidenceSymbolCost.symbol_id,
                EvidenceSymbolCost.self_value,
                EvidenceSymbolCost.drivers_json,
                EvidenceSymbolCost.body_digest,
            ).where(
                EvidenceSymbolCost.run_id == run_id, EvidenceSymbolCost.drivers_json.is_not(None)
            )
        )
    ).all()
    fresh = await _fresh_bodies(session, repository_id, run, [cost, *rows])
    if symbol_id not in fresh:
        return None
    # A body changed since the run may drive other code now: the walk stops there.
    driven = _driven_whole([r for r in rows if r.symbol_id in fresh], symbol_id, whole)
    return (
        _run_share(cost.self_value, run),
        _run_share(cost.total_value, run),
        {r.symbol_id: _run_share(r.self_value, run) for r in driven},
    )


def _run_share(value: float | None, run: Any) -> float:
    """*value* as a share of *run*'s total, as ``evidence.hotness`` gives it."""
    return min((value or 0.0) / run.total_value, 1.0)


async def _counts_calls(session: AsyncSession, run_id: str) -> bool:
    """Whether *run_id* counts calls (a tracer's): its rows only order."""
    from ...models import EvidenceSymbolCost

    found = await session.scalar(
        select(EvidenceSymbolCost.symbol_id)
        .where(EvidenceSymbolCost.run_id == run_id, EvidenceSymbolCost.call_count.is_not(None))
        .limit(1)
    )
    return found is not None


def _driven_whole(rows: list[Any], caller: str, whole: float) -> list[Any]:
    """The cost *rows* under *caller* through stored measured callers each
    driving *whole* or more of a row's time, at most :data:`_WHOLE_HOPS` hops
    down."""
    from ....evidence.payloads import json_list

    up = {
        row.symbol_id: {
            _driver_id(d)
            for d in json_list(row.drivers_json) or ()
            if isinstance(d, Mapping) and float(d.get("share") or 0) >= whole
        }
        - {None}
        for row in rows
    }
    under = {caller}
    for _ in range(_WHOLE_HOPS):
        found = {sid for sid, drivers in up.items() if drivers & under} - under
        if not found:
            break
        under |= found
    return [row for row in rows if row.symbol_id in under and row.symbol_id != caller]


def _driver_id(driver: Mapping[str, Any]) -> str | None:
    """A stored driver's symbol; a template line's driver, stored by its path
    and ``<path>:<line>`` name only, as its template row (``<path>::<template>:<line>``)."""
    from ....evidence.format_v1 import template_row_id

    if driver.get("symbol"):
        return str(driver["symbol"])
    path, name = driver.get("path"), str(driver.get("name") or "")
    line = name[len(path) + 1 :] if path and name.startswith(f"{path}:") else ""
    return template_row_id(path, int(line)) if line.isdigit() else None


async def _fresh_bodies(
    session: AsyncSession, repository_id: str, run: Any, costs: Iterable[Any]
) -> set[str]:
    """The symbol ids of *costs* whose body is the one *run* measured: every
    one when the run is at the indexed commit, else those whose stored body
    digest is the indexed one (``evidence.hotness`` freshness)."""
    from ....analysis.health.coverage.freshness import coverage_freshness
    from ...models import FunctionFact, Repository
    from .function_facts import in_index

    costs = list(costs)
    repo = await session.get(Repository, repository_id)
    if coverage_freshness(run.commit_sha, repo.head_commit if repo else None) == "current":
        return {c.symbol_id for c in costs}
    ids = sorted({c.symbol_id for c in costs})
    indexed: dict[str, str | None] = {}
    # Chunked: an IN list past the database's bound-parameter limit fails.
    for start in range(0, len(ids), 500):
        found = await session.execute(
            select(FunctionFact.symbol_id, FunctionFact.body_digest).where(
                FunctionFact.repository_id == repository_id,
                FunctionFact.symbol_id.in_(ids[start : start + 500]),
                in_index(),
            )
        )
        indexed.update(found.all())
    return {
        c.symbol_id for c in costs if c.body_digest and c.body_digest == indexed.get(c.symbol_id)
    }


def _under(symbol_id: str, caller: str, by_id: Mapping[str, Any]) -> bool:
    """Whether *caller* drives most of *symbol_id* or a part of its own time
    (:func:`rows_driven_by`)."""
    from ....evidence.covering import DRIVES, HOLDS_PART, driven_share, part_under

    driven = driven_share(symbol_id, caller, by_id)
    return driven >= DRIVES or (
        driven >= HOLDS_PART and part_under(symbol_id, caller, by_id, driven) >= HOLDS_PART
    )


async def driven_through(
    session: AsyncSession, repository_id: str, pairs: Collection[tuple[str, str]]
) -> dict[tuple[str, str], dict[str, dict[str, Any]]]:
    """``{(run id, symbol id): {caller: {"drivers": ..., "via": ...}}}``: for each of *pairs*
    (ranked profile rows), its measured caller on one path with it and the
    callers driving that one (``evidence.covering.pass_through_drivers``).
    Pairs with none are left out.

    Read up the stored driver chain one level per statement, only past callers
    on one path, so a row with none costs one read of its callers' costs. Each ``CostRow`` holds raw values, not shares: the fold
    compares a function with its caller in the same run only.
    """
    from ....evidence.covering import ONE_PATH, pass_through_drivers

    if not pairs:
        return {}
    known: dict[tuple[str, str], Any] = {}
    await _read_cost_rows(session, repository_id, set(pairs), known)
    walk = {pair for pair in pairs if pair in known}
    walked: set[tuple[str, str]] = set()
    # One read per level of the chain, never per row: a bounded walk up.
    while walk:
        walked |= walk
        await _read_cost_rows(session, repository_id, _callers(walk, known) - known.keys(), known)
        walk = _one_path_callers(walk, known, ONE_PATH) - walked
    by_run: dict[str, dict[str, Any]] = {}
    for (run_id, sid), row in known.items():
        by_run.setdefault(run_id, {})[sid] = row
    out: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    for run_id, sid in pairs:
        held = pass_through_drivers(sid, by_run.get(run_id, {}))
        if held:
            out[(run_id, sid)] = held
    return out


def _callers(walk: set[tuple[str, str]], known: dict[tuple[str, str], Any]) -> set[tuple[str, str]]:
    """Each measured caller with a symbol of the functions in *walk*, by run."""
    return {
        (run_id, str(d["symbol"]))
        for run_id, sid in walk
        for d in known[(run_id, sid)].drivers
        if d.get("symbol")
    }


def _one_path_callers(
    walk: set[tuple[str, str]], known: dict[tuple[str, str], Any], one_path: float
) -> set[tuple[str, str]]:
    """The callers of *walk* on one path with the function under them
    (``evidence.covering``): driving *one_path* of it, with *one_path* of
    their own time there."""
    out = set()
    for run_id, sid in walk:
        below = known[(run_id, sid)]
        for d in below.drivers:
            caller = (run_id, str(d.get("symbol") or ""))
            held = known.get(caller)
            drives = float(d.get("share") or 0.0)
            if held is not None and drives >= one_path <= below.inclusive / max(
                held.inclusive, 1e-12
            ):
                out.add(caller)
    return out


async def _read_cost_rows(
    session: AsyncSession,
    repository_id: str,
    pairs: Collection[tuple[str, str]],
    into: dict[tuple[str, str], Any],
) -> None:
    """Each of *pairs*' stored cost as an ``evidence.covering.CostRow`` of raw
    values (inclusive and self), with its ``drivers``, into *into*."""
    from ....evidence.covering import CostRow
    from ....evidence.payloads import json_list
    from ...models import EvidenceSymbolCost

    runs = sorted({run for run, _ in pairs})
    for batch in chunked(sorted({sid for _, sid in pairs})):
        found = await session.execute(
            select(
                EvidenceSymbolCost.run_id,
                EvidenceSymbolCost.symbol_id,
                EvidenceSymbolCost.self_value,
                EvidenceSymbolCost.total_value,
                EvidenceSymbolCost.inside_json,
                EvidenceSymbolCost.drivers_json,
            ).where(
                EvidenceSymbolCost.repository_id == repository_id,
                EvidenceSymbolCost.run_id.in_(runs),
                EvidenceSymbolCost.symbol_id.in_(batch),
            )
        )
        # ``inside`` says whether a driver only passes requests on (a middleware).
        for run_id, sid, own, total, inside, drivers in found:
            if (run_id, sid) in pairs:
                into[(run_id, sid)] = CostRow(
                    sid, total or 0.0, own or 0.0, json_list(inside) or (), json_list(drivers) or ()
                )


async def _run_cost_rows(
    session: AsyncSession, run: Any, rows: list[Any]
) -> tuple[list[Any], dict[str, str | None]]:
    """The run's functions that could take part in a covering fold, as
    ``evidence.covering.CostRow`` shares of the run, and the body digest the
    run stored for each.

    A covering function's child holds at least ``MIN_SHARE * ONE_PATH`` of the
    run, and every function on the walk up from a ranked row holds at least
    ``COVERS`` of that row's self share, never under :data:`_WALK_FLOOR` of the
    run (a ranked row cheaper than that is not walked: the ceiling that bounds
    the read)."""
    from ....evidence.covering import COVERS, MIN_SHARE, ONE_PATH, CostRow
    from ....evidence.payloads import json_list
    from ...models import EvidenceSymbolCost

    least = min((r.self_share for r in rows if r.self_share), default=0.0)
    floor = max(min(MIN_SHARE * ONE_PATH, COVERS * least), _WALK_FLOOR) * run.total_value
    found = await session.execute(
        select(
            EvidenceSymbolCost.symbol_id,
            EvidenceSymbolCost.self_value,
            EvidenceSymbolCost.total_value,
            EvidenceSymbolCost.inside_json,
            EvidenceSymbolCost.drivers_json,
            EvidenceSymbolCost.body_digest,
        ).where(EvidenceSymbolCost.run_id == run.id, EvidenceSymbolCost.total_value >= floor)
    )
    costs, digests = [], {}
    for sid, own, total, inside, drivers, digest in found:
        costs.append(
            CostRow(
                sid,
                (total or 0.0) / run.total_value,
                (own or 0.0) / run.total_value,
                json_list(inside) or (),
                json_list(drivers) or (),
            )
        )
        digests[sid] = digest
    return costs, digests


async def _namable(
    session: AsyncSession,
    repository_id: str,
    named: list[str],
    digests: dict[str, str | None],
) -> tuple[set[str], dict[str, int | None]]:
    """Of *named*, the functions a run may name (current production code with
    evidence that is not stale, whose indexed body digest is the one the run
    stored), and each one's body tokens."""
    from ...models import FunctionFact, SymbolHotness
    from .function_facts import in_index

    hot: set[str] = set()
    facts: dict[str, tuple[int | None, str | None]] = {}
    for batch in chunked(named):
        hot.update(
            (
                await session.execute(
                    select(SymbolHotness.symbol_id).where(
                        SymbolHotness.repository_id == repository_id,
                        SymbolHotness.symbol_id.in_(batch),
                        or_(SymbolHotness.freshness.is_(None), SymbolHotness.freshness != "stale"),
                    )
                )
            ).scalars()
        )
        found = await session.execute(
            select(
                FunctionFact.symbol_id, FunctionFact.body_tokens, FunctionFact.body_digest
            ).where(
                FunctionFact.repository_id == repository_id,
                FunctionFact.symbol_id.in_(batch),
                in_index(),
            )
        )
        facts.update({sid: (tokens, digest) for sid, tokens, digest in found})
    eligible = {
        sid for sid in hot if digests.get(sid) and facts.get(sid, (None, None))[1] == digests[sid]
    }
    return eligible, {sid: tokens for sid, (tokens, _) in facts.items()}


#: Least share of the run a function on the walk from a ranked row up to its
#: covering function holds when read: bounds the read on a run with a long tail.
_WALK_FLOOR = 0.01


def _statement_run(found: Any, at: datetime) -> dict[str, Any]:
    """A production statement run's basis: workload, commit, age, its window,
    the statement time it stored and the statements on no single function
    (``evidence.measured_fold.StatementRun``)."""
    from ....evidence.status import production_window

    run = found.run
    basis = _benchmark_run(run, at)
    return {
        **basis,
        "window_start": _iso(run.window_start),
        "window_end": _iso(run.window_end),
        "total_ms": found.total_ms,
        "statements": found.statements,
        "unattributed": found.unattributed,
        "window": production_window(run),
    }


def _route_run(found: Any, at: datetime) -> dict[str, Any]:
    """A production route run's basis: workload, commit, age, its window, the
    request time, requests and routes it stored and the routes on no handler
    (``evidence.measured_fold.RouteRun``)."""
    from ....evidence.status import production_window

    run = found.run
    return {
        **_benchmark_run(run, at),
        "window_start": _iso(run.window_start),
        "window_end": _iso(run.window_end),
        "total_ms": found.total_ms,
        "requests": found.requests,
        "routes": found.routes,
        "unattributed": found.unattributed,
        "window": production_window(run),
    }


async def _statement_group(
    session: AsyncSession,
    repository_id: str,
    statements: list[Any],
    rows: list[Any],
    functions: tuple[dict[str, list[Any]], _FunctionContext, dict[str, set[str]]],
    at: datetime,
    shares: Mapping[str, float],
) -> dict[str, Any]:
    """The ``statements`` group of :func:`measured_costs`: each window run and
    its shown *rows*, a function's with its context (*functions*: its spans,
    callers and tests, static causes) and next step, a relationship's with
    where it is declared and who reads it (:func:`_relationship_row`), the
    readers a leading run measured first (*shares*, by self share)."""
    from ....evidence.action_row import statement_facts
    from ..statement_sites import relationship_loads
    from .evidence import statement_steps

    spans, context, covered = functions
    by_run = {found.run.id: found.run for found in statements}
    steps = await statement_steps(
        session,
        repository_id,
        [r for r in rows if r.issuer == "function"],
        {rid: (run.workload_name, run.workload_class) for rid, run in by_run.items()},
    )
    loads = await relationship_loads(
        session, repository_id, {r.symbol_id for r in rows if r.issuer != "function"}
    )
    return {
        "runs": [_statement_run(found, at) for found in statements],
        "rows": [
            _window_row(
                r,
                by_run[r.run_id],
                spans,
                context,
                covered,
                statements=statement_facts(r),
                step=steps.get((r.run_id, r.symbol_id)),
            )
            if r.issuer == "function"
            else _relationship_row(r, by_run[r.run_id], loads.get(r.symbol_id), shares)
            for r in rows
        ],
        "total": sum(len(found.rows) for found in statements),
    }


def _self_shares(runs: list[tuple[Any, list[Any]]]) -> dict[str, float]:
    """Each ranked function's largest self share over the leading *runs*."""
    shares: dict[str, float] = {}
    for _, rows in runs:
        for r in rows:
            if r.self_share is not None and r.self_share > shares.get(r.symbol_id, 0.0):
                shares[r.symbol_id] = r.self_share
    return shares


def _relationship_row(
    cost: Any, run: Any, site: Any, shares: Mapping[str, float]
) -> dict[str, Any]:
    """A relationship's production statements (``StatementCost`` with issuer
    ``relationship``) as a measured row: its numbers, the relationship
    (``evidence.action_row.relationship_facts``, from its stored site; only its
    name when the index no longer holds it) and the next window as its verify.
    No function issued them, so no lines, callers, tests, owner or step."""
    from ....evidence.action_row import action_row, relationship_facts, statement_facts

    return action_row(
        cost,
        workload_name=run.workload_name,
        workload_class=run.workload_class,
        statements=statement_facts(cost),
        relationship=relationship_facts(cost.symbol_id, site, shares),
    ).as_dict()


def _window_runs(
    found: list[Any],
    run_id: str | None,
    symbol_ids: Collection[str] | None,
    *,
    keep_unjoined: bool = False,
) -> list[Any]:
    """Production window runs (``StatementRun`` or ``RouteRun``) kept to
    *run_id* and *symbol_ids* as :func:`measured_costs` reads them; a run
    left naming no function is dropped, unless *keep_unjoined* and no
    *symbol_ids* filter applies (a statement window that joined no function)."""
    kept = [
        f._replace(rows=[r for r in f.rows if symbol_ids is None or r.symbol_id in symbol_ids])
        for f in found
        if run_id in (None, f.run.id)
    ]
    return [f for f in kept if f.rows or (keep_unjoined and symbol_ids is None)]


def _iso(at: datetime | None) -> str | None:
    at = as_utc(at)
    return at.isoformat() if at is not None else None


def _window_row(
    cost: Any,
    run: Any,
    spans: dict[str, list[Any]],
    context: _FunctionContext,
    covered: dict[str, set[str]],
    *,
    statements: dict[str, Any] | None = None,
    routes: dict[str, Any] | None = None,
    step: Any = None,
) -> dict[str, Any]:
    """One function's production statements (``evidence.measured_fold.StatementCost``,
    with *statements*) or requests (``RouteCost``, with *routes*) as
    ``evidence.action_row`` builds it: *step* is a statement row's next step
    (``evidence.statement_step``: a per-item statement a loop sends), a route
    row has none; the next window as its verify, never a benchmark,
    and no ``slower`` (comparisons measure profiles, not windows).

    Ceiling: the function is the one the join named when the run was stored;
    one renamed or removed since keeps its row with ``lines`` null (it did
    issue the statements or serve the requests in that window). Upgrade
    path: re-join window rows on update, as profile rows get a freshness."""
    from ....evidence.action_row import action_row
    from ....ingestion.symbol_identity import file_of_symbol

    symbol_id = cost.symbol_id
    held = spans.get(file_of_symbol(symbol_id), ())
    span = next((s for s in held if s.symbol_id == symbol_id), None)
    return action_row(
        cost,
        lines=(span.start_line, span.end_line) if span is not None else None,
        workload_name=run.workload_name,
        workload_class=run.workload_class,
        callers=context.callers.get(symbol_id, ()),
        callers_total=context.callers_total.get(symbol_id),
        constructors=context.constructs.get(symbol_id, ()),
        guessed=context.guessed.get(symbol_id, ()),
        tests=context.tests[symbol_id],
        history=context.history.get(symbol_id),
        static_causes=covered.get(symbol_id, ()),
        statements=statements,
        routes=routes,
        next_step=step,
    ).as_dict()


#: The earlier private names, kept for code that still imports them.
_measured_functions = measured_functions
_query_readings = query_readings
_fold_rollups = fold_rollups

__all__ = [
    "PerformanceHeadline",
    "agent_hidden",
    "driven_through",
    "fill_static_costs",
    "finalize_performance_opportunities",
    "fold_rollups",
    "function_row_tests",
    "gated_performance_counts",
    "get_health_finding_by_public_id",
    "get_performance_opportunity",
    "get_performance_plan_rows",
    "get_performance_summary",
    "hotspot_rows",
    "list_evidence_for_opportunities",
    "list_opportunity_evidence",
    "list_performance_opportunities",
    "measured_costs",
    "measured_functions",
    "measured_in_change",
    "opportunity_details",
    "performance_facet_counts",
    "performance_headline",
    "query_readings",
    "rows_driven_by",
]
