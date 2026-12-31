"""The gain and the users the finalizer and an update write on a stored plan."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, update

from repowise.core.analysis.health.marks import NOT_DETECTED_KEY
from repowise.core.analysis.health.models import HealthFileMetricData, HealthReport, Usage
from repowise.core.analysis.health.refactoring.models import RefactoringSuggestion as Suggestion
from repowise.core.persistence import crud
from repowise.core.persistence.models import HealthFinding, RefactoringSuggestion
from repowise.core.pipeline.incremental import persist_partial_health
from tests.unit.persistence.helpers import insert_repo
from tests.unit.server.test_refactoring_opportunities import _plan

_HUB = "src/hub.py"
_LONG_AGO = datetime(2020, 1, 1, tzinfo=UTC)


def _long(repo_id: str, name: str, line: int, **row) -> HealthFinding:
    return HealthFinding(
        repository_id=repo_id, public_id=f"finding-{name}", file_path=_HUB,
        biomarker_type="complex_method", severity="high", function_name=name, line_start=line,
        line_end=line + 40, health_impact=1.0, reason="",
        **{"status": "open", "details_json": '{"ccn": 30}', **row},
    )  # fmt: skip


async def _gain(session, repo_id: str) -> float:
    await crud.finalize_refactoring_opportunities(session, repo_id)
    return await session.scalar(select(RefactoringSuggestion.impact_delta))


async def test_a_marked_finding_whose_code_is_fixed_lowers_no_gain(async_session) -> None:
    repo = await insert_repo(async_session)
    async_session.add(_long(repo.id, "price", 1))
    plan = _plan(
        _HUB, "price", source_biomarker="complex_method", evidence={"recovered_share": 0.5},
        line_start=1, line_end=41,
    )  # fmt: skip
    await crud.save_refactoring_suggestions(async_session, repo.id, [plan])
    alone = await _gain(async_session, repo.id)
    assert alone > 0

    held = [_long(repo.id, f"tax{i}", 100 * i, status="acknowledged") for i in range(1, 6)]
    async_session.add_all(held)
    await async_session.flush()
    assert await _gain(async_session, repo.id) < alone

    # A full index opens a resolved finding again while the code still holds it.
    for row in held:
        row.status = "resolved"
    await async_session.flush()
    assert await _gain(async_session, repo.id) < alone

    for row in held:
        row.details_json = json.dumps({"ccn": 30, NOT_DETECTED_KEY: True})
    await async_session.flush()
    assert await _gain(async_session, repo.id) == alone


@pytest.mark.parametrize(("incomplete", "callers"), [(frozenset(), 0), ({"src/lost.py"}, 5)])
async def test_an_incomplete_pass_leaves_the_stored_users(
    async_session, tmp_path, incomplete, callers
) -> None:
    repo = await insert_repo(async_session)
    plan = _plan(
        "src/keep.py", "run", refactoring_type="extract_helper",
        blast_radius={"files": ["src/lost.py"], "callers": 5},
    )  # fmt: skip
    await crud.save_refactoring_suggestions(async_session, repo.id, [plan])
    metric = HealthFileMetricData(
        file_path="src/a.py", score=8.0, max_ccn=3, max_nesting=2, nloc=120, has_test_file=False,
        defect_score=8.0, maintainability_score=8.0,
    )  # fmt: skip
    report = HealthReport(
        repo_id=repo.id,
        analyzed_at=datetime.now(UTC),
        metrics=[metric],
        authoritative_paths={"src/a.py"},
        usage=Usage({"src/keep.py": 1}, {}),
        incomplete=incomplete,
    )
    await persist_partial_health(async_session, repo.id, report, tmp_path)
    blast = await async_session.scalar(select(RefactoringSuggestion.blast_radius_json))
    assert json.loads(blast)["callers"] == callers


async def test_an_edited_file_keeps_its_stored_users_when_they_are_not_counted(async_session) -> None:
    repo = await insert_repo(async_session)

    def split(users: int, methods: int) -> dict:
        blast = {"dependents_count": users, "methods": methods}
        return _plan(_HUB, "Hub", refactoring_type="extract_class", blast_radius=blast)

    await crud.save_refactoring_suggestions(async_session, repo.id, [split(5, 8)])
    for known, users in ((False, 5), (True, 0)):
        await crud.upsert_refactoring_suggestions(
            async_session, repo.id, [split(0, 9)], file_paths=[_HUB], users_known=known
        )
        blast = await async_session.scalar(select(RefactoringSuggestion.blast_radius_json))
        assert json.loads(blast) == {"dependents_count": users, "methods": 9}


async def test_a_gain_or_a_count_that_moved_is_no_change_to_the_plan(async_session) -> None:
    repo_id = (await insert_repo(async_session)).id
    plan = _plan(
        _HUB, "price", refactoring_type="extract_helper", source_biomarker="complex_method",
        evidence={"recovered_share": 0.5}, blast_radius={"files": [_HUB], "callers": 5},
        line_start=1, line_end=41,
    )  # fmt: skip
    async_session.add(_long(repo_id, "price", 1))
    await crud.save_refactoring_suggestions(async_session, repo_id, [plan])
    await async_session.execute(update(RefactoringSuggestion).values(updated_at=_LONG_AGO))
    async_session.expire_all()

    assert await crud.recount_plan_callers(async_session, repo_id, {_HUB: 1}) == 1
    assert await _gain(async_session, repo_id) not in (0, plan["impact_delta"])
    changed = await async_session.scalar(select(RefactoringSuggestion.updated_at))
    assert changed.replace(tzinfo=UTC) == _LONG_AGO


def _helper(files: list[str]) -> Suggestion:
    """The plan of a block all of *files* have, as a pass that reads no findings makes it."""
    occurrences = [{"file": path, "line_start": 1, "line_end": 40} for path in files]
    return Suggestion(
        refactoring_type="extract_helper", file_path=_HUB, target_symbol="price", line_start=1,
        line_end=40, plan={"occurrences": occurrences}, evidence={}, impact_delta=0.0,
        effort_bucket="S", blast_radius={"files": files}, confidence="high",
    )  # fmt: skip


@pytest.mark.parametrize("status", ["false_positive", "resolved"])
async def test_a_plan_a_person_closed_keeps_its_gain_when_a_copy_moves(
    async_session, status
) -> None:
    repo_id = (await insert_repo(async_session)).id
    before, after = _helper([_HUB, "src/b.py"]), _helper([_HUB, "src/b.py"])
    before.impact_delta = 1.5
    after.plan["occurrences"][1] |= {"line_start": 11, "line_end": 50}
    await crud.save_refactoring_suggestions(async_session, repo_id, [before])
    row = await async_session.scalar(select(RefactoringSuggestion))
    await crud.update_refactoring_suggestion_status(async_session, repo_id, row.id, status)

    moved = await crud.upsert_moved_plans(
        async_session, repo_id, [after], file_paths=[_HUB], refactoring_type="extract_helper"
    )
    await crud.finalize_refactoring_opportunities(async_session, repo_id)

    [row] = await async_session.scalars(select(RefactoringSuggestion))
    assert (moved, row.status, row.impact_delta) == (1, status, 1.5)
    assert json.loads(row.plan_json)["occurrences"][1]["line_start"] == 11
