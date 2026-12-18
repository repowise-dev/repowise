"""Whether the last run that tried the dead-code pass raised."""

from __future__ import annotations

import json
from types import SimpleNamespace

from repowise.core.components.store import dead_code_failed, dead_code_ran
from repowise.core.persistence.crud import replace_dead_code_findings, save_dead_code_findings
from repowise.core.persistence.crud.repository import ANALYSIS_RAN_KEY, upsert_repository
from repowise.core.pipeline.persist import persist_analysis
from tests.unit.persistence.helpers import insert_repo, make_repo_kwargs


def _result(**overrides):
    base = {
        "dead_code_report": None,
        "decision_report": None,
        "doc_drift_report": None,
        "health_report": None,
        "vector_store": None,
        "git_metadata_list": [],
        "repo_path": None,
    }
    return SimpleNamespace(**{**base, **overrides})


async def test_an_index_that_never_stamped_is_not_failed(async_session):
    # Indexes written before stamps existed keep their clean reply.
    repo = await insert_repo(async_session)
    assert not await dead_code_failed(async_session, repo.id)


async def test_a_failed_pass_keeps_its_last_success_until_the_next_one(async_session):
    repo = await insert_repo(async_session)
    await save_dead_code_findings(async_session, repo.id, [])
    assert not await dead_code_failed(async_session, repo.id)

    await persist_analysis(_result(dead_code_failed=True), async_session, repo.id)
    assert await dead_code_ran(async_session, repo.id)
    assert await dead_code_failed(async_session, repo.id)
    # A settings replace (the next run's upsert) carries the failure.
    await upsert_repository(async_session, **make_repo_kwargs(settings={"x": 1}))
    assert await dead_code_failed(async_session, repo.id)

    await save_dead_code_findings(async_session, repo.id, [])
    assert not await dead_code_failed(async_session, repo.id)
    stamps = json.loads(repo.settings_json)[ANALYSIS_RAN_KEY]
    assert set(stamps) == {"dead_code"}


async def test_a_result_with_no_dead_code_pass_records_nothing(async_session):
    # Decision lanes persist with no dead-code report and no failure.
    repo = await insert_repo(async_session)
    await save_dead_code_findings(async_session, repo.id, [])
    await persist_analysis(_result(), async_session, repo.id)
    assert not await dead_code_failed(async_session, repo.id)


async def test_both_update_writers_record_a_failed_pass(async_session):
    from repowise.cli.commands.update_cmd.full_persist import FULL_UPDATE_STEPS
    from repowise.core.pipeline.incremental.persist_index import (
        DEAD_CODE_FAILED_STEP,
        INCREMENTAL_STEPS,
    )

    assert DEAD_CODE_FAILED_STEP in INCREMENTAL_STEPS
    assert DEAD_CODE_FAILED_STEP in FULL_UPDATE_STEPS
    assert not DEAD_CODE_FAILED_STEP.when(SimpleNamespace(dead_code_failed=False))

    repo = await insert_repo(async_session)
    await save_dead_code_findings(async_session, repo.id, [])
    ctx = SimpleNamespace(session=async_session, repo_id=repo.id, dead_code_failed=True)
    assert DEAD_CODE_FAILED_STEP.when(ctx)
    await DEAD_CODE_FAILED_STEP.run(ctx)
    assert await dead_code_failed(async_session, repo.id)


async def test_a_scoped_write_leaves_the_failure_standing(async_session):
    repo = await insert_repo(async_session)
    await persist_analysis(_result(dead_code_failed=True), async_session, repo.id)
    await replace_dead_code_findings(async_session, repo.id, [], scope=frozenset({"a.py"}))
    assert await dead_code_failed(async_session, repo.id)
    await replace_dead_code_findings(async_session, repo.id, [])
    assert not await dead_code_failed(async_session, repo.id)
