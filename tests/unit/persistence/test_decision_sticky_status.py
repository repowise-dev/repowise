"""Sticky decision statuses across reindexes (#751).

``dismiss`` keeps a tombstone row instead of deleting, and
``bulk_upsert_decisions`` must never walk a human-set status back to
``proposed``: without these guards every reindex resurrected dismissed
comment proposals and flipped confirmed decisions back into the review queue.
Also covers the one-shot purge that drains still-proposed rows of a retired
extraction source.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from repowise.core.persistence.crud import (
    bulk_upsert_decisions,
    get_decision_health_summary,
    list_decision_evidence,
    list_decisions,
    purge_proposed_decisions_by_source,
    purge_proposed_decisions_outside_files,
    update_decision_status,
)
from repowise.core.persistence.crud.authority import latest_acceptance
from repowise.core.persistence.models import DecisionEvidence, DecisionRecord
from tests.unit.persistence.helpers import insert_repo


def _decision(title: str, *, source: str = "changelog", status: str = "proposed") -> dict:
    return {
        "title": title,
        "decision": f"{title} because reasons",
        # A reason, so these records can be accepted: the decision body is not one.
        "rationale": f"{title} was the cheaper of the two options",
        "source": source,
        "status": status,
        # A scope, so these records can be accepted: acceptance is what the
        # sticky-status guard has to protect, and a record with none cannot be.
        "affected_files": [f"{title.lower().replace(' ', '_')}.py"],
        "evidence_file": f"{title.lower().replace(' ', '_')}.py",
        "confidence": 0.6,
        "verification": "exact",
        "source_quote": f"{title} because reasons",
    }


async def _only_row(session, repo_id) -> DecisionRecord:
    result = await session.execute(
        select(DecisionRecord).where(DecisionRecord.repository_id == repo_id)
    )
    rows = list(result.scalars().all())
    assert len(rows) == 1
    return rows[0]


async def test_dismissed_decision_survives_reindex_untouched(async_session):
    repo = await insert_repo(async_session)
    await bulk_upsert_decisions(async_session, repo.id, [_decision("Use Redis")])
    rec = await _only_row(async_session, repo.id)

    dismissed = await update_decision_status(async_session, rec.id, "dismissed")
    assert dismissed is not None and dismissed.status == "dismissed"
    evidence_before = len(await list_decision_evidence(async_session, rec.id))

    # The next reindex re-extracts the identical decision.
    touched = await bulk_upsert_decisions(async_session, repo.id, [_decision("Use Redis")])

    rec = await _only_row(async_session, repo.id)
    assert rec.status == "dismissed"
    assert rec.id not in touched
    # Tombstones accrete nothing.
    assert len(await list_decision_evidence(async_session, rec.id)) == evidence_before


async def test_deprecated_candidate_survives_reindex_untouched(async_session):
    from repowise.core.persistence.crud.authority import deprecate_decision

    repo = await insert_repo(async_session)
    await bulk_upsert_decisions(async_session, repo.id, [_decision("Use Kafka")])
    rec = await _only_row(async_session, repo.id)
    await deprecate_decision(async_session, rec, reason="replaced", accepter="tester")

    await bulk_upsert_decisions(async_session, repo.id, [_decision("Use Kafka")])

    rec = await _only_row(async_session, repo.id)
    assert rec.status == "deprecated"


async def test_confirmed_decision_not_walked_back_to_proposed(async_session):
    repo = await insert_repo(async_session)
    await bulk_upsert_decisions(async_session, repo.id, [_decision("Use Redis")])
    rec = await _only_row(async_session, repo.id)
    await update_decision_status(async_session, rec.id, "active")

    # Re-harvest ties the stored source rank, so the headline branch runs.
    await bulk_upsert_decisions(async_session, repo.id, [_decision("Use Redis")])

    rec = await _only_row(async_session, repo.id)
    assert rec.status == "active"


async def test_accepted_adr_promotes_a_proposal(async_session):
    """A committed ADR is the one artifact that can accept without a person.

    It still has to meet the acceptance contract, so the ADR must say what the
    decision governs; the resulting ``active`` is a projection of the recorded
    acceptance rather than a status extraction wrote for itself.
    """
    repo = await insert_repo(async_session)
    await bulk_upsert_decisions(async_session, repo.id, [_decision("Use Redis")])

    adr = _decision("Use Redis", source="adr", status="active")
    adr["affected_files"] = ["src/cache.py"]
    adr["evidence_file"] = "docs/adr/0002-redis.md"
    await bulk_upsert_decisions(async_session, repo.id, [adr])

    rec = await _only_row(async_session, repo.id)
    assert rec.status == "active"
    acceptance = await latest_acceptance(async_session, rec.id)
    assert acceptance is not None and acceptance.artifact == "docs/adr/0002-redis.md"


async def test_extraction_alone_never_reaches_active(async_session):
    """The same ADR without a scope stays a candidate."""
    repo = await insert_repo(async_session)
    adr = _decision("Use Redis", source="adr", status="active")
    adr["evidence_file"] = "docs/adr/0002-redis.md"
    adr.pop("affected_files")
    await bulk_upsert_decisions(async_session, repo.id, [adr])

    rec = await _only_row(async_session, repo.id)
    assert rec.status == "proposed"
    assert await latest_acceptance(async_session, rec.id) is None


async def test_update_decision_status_accepts_dismissed(async_session):
    repo = await insert_repo(async_session)
    await bulk_upsert_decisions(async_session, repo.id, [_decision("Use Redis")])
    rec = await _only_row(async_session, repo.id)
    updated = await update_decision_status(async_session, rec.id, "dismissed")
    assert updated is not None and updated.status == "dismissed"
    with pytest.raises(ValueError):
        await update_decision_status(async_session, rec.id, "nonsense")


async def test_list_decisions_hides_dismissed_by_default(async_session):
    repo = await insert_repo(async_session)
    await bulk_upsert_decisions(
        async_session, repo.id, [_decision("Use Redis"), _decision("Use Postgres")]
    )
    rows = await list_decisions(async_session, repo.id)
    redis = next(r for r in rows if r.title == "Use Redis")
    await update_decision_status(async_session, redis.id, "dismissed")

    default_titles = {r.title for r in await list_decisions(async_session, repo.id)}
    assert default_titles == {"Use Postgres"}
    dismissed = await list_decisions(async_session, repo.id, status="dismissed")
    assert {r.title for r in dismissed} == {"Use Redis"}

    summary = (await get_decision_health_summary(async_session, repo.id))["summary"]
    assert summary["dismissed"] == 1
    assert all(
        d.title != "Use Redis"
        for d in (await get_decision_health_summary(async_session, repo.id))[
            "proposed_awaiting_review"
        ]
    )


async def test_purge_drains_proposed_rows_of_source_only(async_session):
    repo = await insert_repo(async_session)
    await bulk_upsert_decisions(
        async_session,
        repo.id,
        [
            _decision("Legacy comment one", source="code_comment"),
            _decision("Legacy comment two", source="code_comment"),
            _decision("Real changelog decision", source="changelog"),
        ],
    )
    rows = await list_decisions(async_session, repo.id)
    keeper = next(r for r in rows if r.title == "Legacy comment two")
    await update_decision_status(async_session, keeper.id, "active")

    deleted = await purge_proposed_decisions_by_source(async_session, repo.id, "code_comment")
    assert deleted == 1

    remaining = {r.title for r in await list_decisions(async_session, repo.id)}
    assert remaining == {"Legacy comment two", "Real changelog decision"}

    # Child evidence rows of the purged record are gone too.
    orphan_evidence = await async_session.execute(
        select(DecisionEvidence)
        .join(
            DecisionRecord,
            DecisionEvidence.decision_id == DecisionRecord.id,
            isouter=True,
        )
        .where(DecisionRecord.id.is_(None))
    )
    assert list(orphan_evidence.scalars().all()) == []


async def test_scope_prune_removes_only_unreviewed_decisions(async_session):
    repo = await insert_repo(async_session)
    await bulk_upsert_decisions(
        async_session,
        repo.id,
        [_decision("Excluded proposal"), _decision("Accepted history")],
    )
    rows = await list_decisions(async_session, repo.id)
    accepted = next(row for row in rows if row.title == "Accepted history")
    await update_decision_status(async_session, accepted.id, "active")

    deleted = await purge_proposed_decisions_outside_files(
        async_session, repo.id, {"kept.py"}
    )

    assert deleted == 1
    assert {row.title for row in await list_decisions(async_session, repo.id)} == {
        "Accepted history"
    }


async def test_a_purged_record_hands_its_vector_id_to_the_run(async_session):
    """The run drops the ``decision:`` vector of every record a purge deleted."""
    from repowise.core.persistence.crud import take_deleted_decision_vector_ids

    repo = await insert_repo(async_session)
    await bulk_upsert_decisions(
        async_session, repo.id, [_decision("Legacy comment", source="code_comment")]
    )
    purged = (await _only_row(async_session, repo.id)).id

    await purge_proposed_decisions_by_source(async_session, repo.id, "code_comment")

    assert await take_deleted_decision_vector_ids(async_session) == {f"decision:{purged}"}
    # Consumed: a second read hands nothing over twice.
    assert await take_deleted_decision_vector_ids(async_session) == set()


async def test_a_purged_record_written_again_keeps_its_vector(async_session):
    """A purge followed by a re-mine under the same id is not a deletion."""
    from repowise.core.persistence.crud import take_deleted_decision_vector_ids

    repo = await insert_repo(async_session)
    mined = [_decision("Mined from history", source="git_archaeology")]
    await bulk_upsert_decisions(async_session, repo.id, mined)

    await purge_proposed_decisions_by_source(async_session, repo.id, "git_archaeology")
    await bulk_upsert_decisions(async_session, repo.id, mined)

    assert await take_deleted_decision_vector_ids(async_session) == set()
