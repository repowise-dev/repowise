"""Rows an earlier index mined from a private file are not served, and unreviewed ones go."""

from __future__ import annotations

from sqlalchemy import select

from repowise.core.persistence.crud import (
    count_decisions_by_status,
    get_decision,
    get_decision_health_summary,
    list_decisions,
    purge_private_decisions,
)
from repowise.core.persistence.crud.authority import count_decisions_by_lane, list_candidates
from repowise.core.persistence.models import DecisionRecord
from tests.unit.persistence.helpers import insert_repo


async def _records(session) -> tuple[str, dict[str, str]]:
    repo = await insert_repo(session)
    ids = {}
    for title, source, file, status in (
        ("mined", "inline_marker", "deploy/secrets.yaml", "proposed"),
        ("mined and dismissed", "inline_marker", "deploy\\secrets.yaml", "dismissed"),
        ("said about the file", "session", ".npmrc", "proposed"),
        ("mined from code", "inline_marker", "src/app.py", "proposed"),
        ("no file", "cli", None, "proposed"),
    ):
        rec = DecisionRecord(
            repository_id=repo.id, title=title, source=source, evidence_file=file, status=status
        )
        session.add(rec)
        await session.flush()
        ids[title] = rec.id
    return repo.id, ids


SERVED = {"said about the file", "mined from code", "no file"}


async def test_reads_leave_them_out_and_counts_agree(async_session):
    repo_id, ids = await _records(async_session)
    rows = await list_decisions(async_session, repo_id, include_dismissed=True)
    assert {r.title for r in rows} == SERVED
    assert {r.title for r, _ in await list_candidates(async_session, repo_id)} == SERVED
    assert (await count_decisions_by_status(async_session, repo_id))["total"] == 3
    assert (await count_decisions_by_lane(async_session, repo_id))["total"] == 3
    health = await get_decision_health_summary(async_session, repo_id)
    assert {r.title for r in health["proposed_awaiting_review"]} == SERVED
    assert await get_decision(async_session, ids["mined"]) is None
    assert await get_decision(async_session, ids["said about the file"]) is not None


async def test_a_page_is_full_when_one_is_left_out(async_session):
    repo_id, _ = await _records(async_session)
    assert len(await list_decisions(async_session, repo_id, limit=3)) == 3


async def test_the_repair_deletes_only_unreviewed_ones(async_session):
    repo_id, _ = await _records(async_session)
    assert await purge_private_decisions(async_session, repo_id) == 1
    assert await purge_private_decisions(async_session, repo_id) == 0
    left = set(await async_session.scalars(select(DecisionRecord.title)))
    assert left == {*SERVED, "mined and dismissed"}
