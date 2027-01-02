"""Stored Extract Helper plans are on no list or count, whatever marker they answer."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from repowise.core.analysis.health.refactoring import RefactoringSuggestion, compose_opportunities
from repowise.core.analysis.health.refactoring.identity import refactoring_public_id
from repowise.core.persistence.crud.analysis import (
    count_refactoring_suggestions,
    get_refactoring_suggestion,
    get_refactoring_suggestions,
    save_refactoring_suggestions,
)
from tests.unit.persistence.helpers import insert_repo


def _plan(kind: str) -> RefactoringSuggestion:
    return RefactoringSuggestion(
        refactoring_type=kind,
        file_path="src/a.py",
        target_symbol="run",
        line_start=10,
        line_end=60,
        plan={},
        evidence={"co_change_count": 9},
        impact_delta=1.0,
        effort_bucket="S",
        blast_radius={},
        confidence="high",
        source_biomarker="complex_method",
    )


@pytest.mark.asyncio
async def test_a_stored_plan_is_not_listed_or_counted(async_session) -> None:
    repo = await insert_repo(async_session)
    plans = [_plan("extract_helper"), _plan("extract_method")]
    await save_refactoring_suggestions(async_session, repo.id, plans)

    for opted in (False, True):
        listed = await get_refactoring_suggestions(
            async_session, repo.id, include_unverified=opted
        )
        assert [p.refactoring_type for p in listed] == ["extract_method"]
        assert (
            await count_refactoring_suggestions(async_session, repo.id, include_unverified=opted)
            == 1
        )
    asked = await get_refactoring_suggestions(
        async_session, repo.id, refactoring_type="extract_helper"
    )
    assert asked == []


@pytest.mark.asyncio
async def test_a_stored_plan_still_answers_by_id(async_session) -> None:
    repo = await insert_repo(async_session)
    plan = _plan("extract_helper")
    await save_refactoring_suggestions(async_session, repo.id, [plan])
    row = await get_refactoring_suggestion(async_session, repo.id, refactoring_public_id(plan))
    assert row is not None and row.status == "open"


def test_no_opportunity_holds_one_as_step_or_evidence() -> None:
    (opportunity,) = compose_opportunities([_plan("extract_helper"), _plan("extract_method")])
    assert [s.refactoring_type for s in opportunity.steps] == ["extract_method"]
    assert opportunity.evidence == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["open", "acknowledged", "false_positive", "resolved"])
@pytest.mark.parametrize("older_index", [False, True])
async def test_the_plan_inventory_leaves_it_out_whatever_its_status(
    async_session, older_index, status
) -> None:
    from repowise.core.persistence.crud.analysis import get_refactoring_summary
    from repowise.core.persistence.crud.analysis.refactoring import (
        update_refactoring_suggestion_status,
    )
    from repowise.core.persistence.crud.analysis.refactoring_opportunities import (
        finalize_refactoring_opportunities,
        served_refactoring_rollup,
    )

    repo = await insert_repo(async_session)
    # As the detector writes it: the clone marker, which was hidden before the kind was.
    helper = replace(_plan("extract_helper"), source_biomarker="dry_violation")
    decided = replace(helper, file_path="src/c.py", plan={"snippet": "other"})
    cycle = replace(_plan("break_cycle"), file_path="src/b.py", source_biomarker="")
    plans = [helper, decided, _plan("extract_method"), cycle]
    await save_refactoring_suggestions(async_session, repo.id, plans)
    await update_refactoring_suggestion_status(
        async_session, repo.id, refactoring_public_id(decided), "false_positive"
    )
    await finalize_refactoring_opportunities(async_session, repo.id)

    summary = await get_refactoring_summary(async_session, repo.id)
    stored = json.loads(summary.summary_json)
    assert (stored["plans_total"], stored["unattached_plans_total"]) == (2, 1)
    if older_index:
        # It counted the open hidden plan, and nothing marks that it did.
        del stored["shown_inventory"]
        older = {**stored, "plans_total": 3, "unattached_plans_total": 2}
        summary.summary_json = json.dumps(older)
        await async_session.flush()
    await update_refactoring_suggestion_status(
        async_session, repo.id, refactoring_public_id(helper), status
    )
    await async_session.flush()
    served = await served_refactoring_rollup(async_session, repo.id)
    assert (served["plans_total"], served["unattached_plans_total"]) == (2, 1)
    assert "shown_inventory" not in served
