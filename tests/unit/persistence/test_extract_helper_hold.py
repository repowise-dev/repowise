"""Stored Extract Helper plans are on no list or count, whatever marker they answer."""

from __future__ import annotations

import pytest

from repowise.core.analysis.health.refactoring import RefactoringSuggestion, compose_opportunities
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
    from repowise.core.analysis.health.refactoring.identity import refactoring_public_id

    repo = await insert_repo(async_session)
    plan = _plan("extract_helper")
    await save_refactoring_suggestions(async_session, repo.id, [plan])
    row = await get_refactoring_suggestion(async_session, repo.id, refactoring_public_id(plan))
    assert row is not None and row.status == "open"


def test_no_opportunity_holds_one_as_step_or_evidence() -> None:
    (opportunity,) = compose_opportunities([_plan("extract_helper"), _plan("extract_method")])
    assert [s.refactoring_type for s in opportunity.steps] == ["extract_method"]
    assert opportunity.evidence == ()
