"""Acceptance is the only thing that makes a record govern.

The contract under test is the entity split itself: a ``DecisionRecord`` with no
row in ``decision_acceptances`` is a candidate, no matter what its status column
says, and nothing but an explicit action or a tracked artifact writes one.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.decisions.lifecycle import NO_DECISION_BLOCKER
from repowise.core.persistence.crud import bulk_upsert_decisions, update_decision_status
from repowise.core.persistence.crud.authority import (
    AcceptanceRefusedError,
    AmbiguousDecisionIdError,
    accept_decision,
    accepted_decision_ids,
    accepted_scope,
    accepted_predicate,
    current_currency,
    deprecate_decision,
    dismiss_candidate,
    is_accepted,
    latest_acceptance,
    list_candidates,
    merge_candidate,
    reaffirm_decision,
    record_acceptance,
    record_blockers,
    request_split,
    resolve_decision_id,
    resolve_decision_id_prefix,
    return_to_review,
    supersede_decision,
)
from repowise.core.persistence.decision_graph import get_decision_edges, set_record_scope
from repowise.core.persistence.models import DecisionAcceptance, DecisionRecord
from tests.unit.persistence.helpers import insert_repo


def _dict(title: str, **overrides) -> dict:
    base = {
        "title": title,
        "decision": f"{title}: do the thing",
        "rationale": "because the alternative was measured slower",
        "source": "session",
        "status": "proposed",
        "affected_files": ["src/app.py"],
        "evidence_file": "src/app.py",
        "confidence": 0.7,
        "verification": "exact",
        "source_quote": f"{title}: do the thing",
    }
    base.update(overrides)
    return base


async def _seed(session, repo_id: str, *titles: str) -> list[DecisionRecord]:
    await bulk_upsert_decisions(session, repo_id, [_dict(t) for t in titles])
    rows = (
        (
            await session.execute(
                select(DecisionRecord).where(DecisionRecord.repository_id == repo_id)
            )
        )
        .scalars()
        .all()
    )
    by_title = {r.title: r for r in rows}
    return [by_title[t] for t in titles]


# ---------------------------------------------------------------------------
# The separation itself
# ---------------------------------------------------------------------------


async def test_extraction_produces_candidates_not_decisions(async_session):
    repo = await insert_repo(async_session)
    (rec,) = await _seed(async_session, repo.id, "Use Redis")

    assert not await is_accepted(async_session, rec.id)
    assert await accepted_decision_ids(async_session, repo.id) == set()
    assert await current_currency(async_session, rec) is None


async def test_a_governance_read_cannot_reach_a_candidate(async_session):
    """The predicate every governing surface adds is a join, not a status test."""
    repo = await insert_repo(async_session)
    candidate, decision = await _seed(async_session, repo.id, "Candidate", "Decision")
    await accept_decision(async_session, decision, accepter="tester")

    # A candidate forced to look accepted by the legacy column is still a
    # candidate, because the column is a projection and not the authority.
    candidate.status = "active"
    await async_session.flush()

    governing = (
        (
            await async_session.execute(
                select(DecisionRecord).where(
                    DecisionRecord.repository_id == repo.id, accepted_predicate()
                )
            )
        )
        .scalars()
        .all()
    )
    assert [r.id for r in governing] == [decision.id]


async def test_acceptance_requires_reason_scope_evidence_and_identity(async_session):
    repo = await insert_repo(async_session)
    (rec,) = await _seed(
        async_session,
        repo.id,
        "Bare",
    )
    rec.rationale = ""
    rec.decision = ""
    rec.affected_files_json = "[]"
    rec.affected_modules_json = "[]"
    rec.evidence_commits_json = "[]"
    rec.evidence_file = None
    await async_session.flush()

    with pytest.raises(AcceptanceRefusedError) as refusal:
        await accept_decision(async_session, rec, accepter="tester")
    assert len(refusal.value.blockers) == 4

    with pytest.raises(AcceptanceRefusedError):
        await accept_decision(
            async_session, rec, reason="r", scope=["src/a.py"], evidence=["c"]
        )  # no accepter and no artifact

    acceptance = await accept_decision(
        async_session,
        rec,
        accepter="tester",
        reason="a reason",
        scope=["src/a.py"],
        evidence=["deadbeef"],
        decision="do the thing",
    )
    assert acceptance.currency == "active"
    assert rec.status == "active"


async def test_a_mined_candidate_with_no_decision_text_is_refused(async_session):
    repo = await insert_repo(async_session)
    (rec,) = await _seed(async_session, repo.id, "Says nothing")
    rec.decision = "   "
    await async_session.flush()

    assert record_blockers(rec) == [NO_DECISION_BLOCKER]
    with pytest.raises(AcceptanceRefusedError) as refusal:
        await accept_decision(async_session, rec, accepter="tester")
    assert refusal.value.blockers == [NO_DECISION_BLOCKER]

    await accept_decision(async_session, rec, accepter="tester", decision="Use Redis")
    assert rec.decision == "Use Redis"
    assert await is_accepted(async_session, rec.id)


async def test_a_typed_record_needs_decision_text_but_no_evidence(async_session):
    """A title names the choice without stating it; the entry is still its own evidence."""
    repo = await insert_repo(async_session)
    (rec,) = await _seed(async_session, repo.id, "Typed")
    rec.source = "cli"
    rec.decision = ""
    rec.evidence_commits_json = "[]"
    rec.evidence_file = None
    await async_session.flush()

    with pytest.raises(AcceptanceRefusedError) as refusal:
        await accept_decision(async_session, rec, accepter="tester")
    assert refusal.value.blockers == [NO_DECISION_BLOCKER]

    await accept_decision(async_session, rec, accepter="tester", decision="Use Redis")
    assert await is_accepted(async_session, rec.id)


async def test_a_decision_with_no_text_can_still_be_withdrawn_or_imported(async_session):
    """Only a new grant asks for the text; an accepted record is never stranded."""
    repo = await insert_repo(async_session)
    kept, withdrawn = await _seed(async_session, repo.id, "Imported", "Withdrawn")
    await accept_decision(async_session, withdrawn, accepter="tester")
    for rec in (kept, withdrawn):
        rec.decision = ""
    await async_session.flush()

    await record_acceptance(
        async_session,
        kept,
        action="accepted",
        currency="active",
        artifact="decisions.yaml",
        kind="import",
    )
    await dismiss_candidate(async_session, withdrawn, reason="gone", accepter="tester")

    assert await is_accepted(async_session, kept.id)
    assert (await latest_acceptance(async_session, withdrawn.id)).currency == "dismissed"


async def test_the_database_refuses_an_acceptance_with_no_scope(async_session):
    """The contract is a constraint, not only a Python check.

    A caller reaching past the domain function still cannot store an acceptance
    that says nothing about what it governs.
    """
    repo = await insert_repo(async_session)
    (rec,) = await _seed(async_session, repo.id, "Constrained")

    async_session.add(
        DecisionAcceptance(
            repository_id=repo.id,
            decision_id=rec.id,
            seq=1,
            action="accepted",
            currency="active",
            reason="a reason",
            scope_json="[]",
            evidence_json='["c"]',
            accepter="tester",
        )
    )
    with pytest.raises(IntegrityError):
        await async_session.flush()
    await async_session.rollback()


async def test_the_database_refuses_an_anonymous_acceptance(async_session):
    repo = await insert_repo(async_session)
    (rec,) = await _seed(async_session, repo.id, "Anonymous")

    async_session.add(
        DecisionAcceptance(
            repository_id=repo.id,
            decision_id=rec.id,
            seq=1,
            action="accepted",
            currency="active",
            reason="a reason",
            scope_json='["src/a.py"]',
            evidence_json='["c"]',
            accepter="",
            artifact="",
        )
    )
    with pytest.raises(IntegrityError):
        await async_session.flush()
    await async_session.rollback()


# ---------------------------------------------------------------------------
# The review actions
# ---------------------------------------------------------------------------


async def test_the_acceptance_log_appends_rather_than_overwrites(async_session):
    repo = await insert_repo(async_session)
    (rec,) = await _seed(async_session, repo.id, "Reviewed twice")

    await accept_decision(async_session, rec, accepter="tester")
    await return_to_review(async_session, rec, accepter="tester")
    await reaffirm_decision(async_session, rec, accepter="tester")

    rows = (
        (
            await async_session.execute(
                select(DecisionAcceptance)
                .where(DecisionAcceptance.decision_id == rec.id)
                .order_by(DecisionAcceptance.seq)
            )
        )
        .scalars()
        .all()
    )
    assert [(r.seq, r.action) for r in rows] == [
        (1, "accepted"),
        (2, "returned_to_review"),
        (3, "reaffirmed"),
    ]
    assert (await latest_acceptance(async_session, rec.id)).currency == "active"


async def test_returning_to_review_keeps_the_record_a_decision(async_session):
    repo = await insert_repo(async_session)
    (rec,) = await _seed(async_session, repo.id, "Sent back")
    await accept_decision(async_session, rec, accepter="tester")

    await return_to_review(async_session, rec, accepter="tester")

    assert await is_accepted(async_session, rec.id)
    assert await current_currency(async_session, rec) == "needs_review"


async def test_dismissing_an_accepted_decision_withdraws_its_authority(async_session):
    """Otherwise the manifest keeps exporting it as governing."""
    repo = await insert_repo(async_session)
    (rec,) = await _seed(async_session, repo.id, "Withdrawn")
    await accept_decision(async_session, rec, accepter="tester")

    await dismiss_candidate(async_session, rec, reason="no longer true", accepter="tester")

    assert (await latest_acceptance(async_session, rec.id)).currency == "dismissed"
    assert await accepted_decision_ids(
        async_session, repo.id, governing_only=True
    ) == set()


async def test_superseding_writes_an_explicit_edge_and_keeps_the_id_resolving(
    async_session,
):
    repo = await insert_repo(async_session)
    old, new = await _seed(async_session, repo.id, "Old way", "New way")
    await accept_decision(async_session, old, accepter="tester")
    await accept_decision(async_session, new, accepter="tester")

    await supersede_decision(async_session, old, successor_id=new.id, accepter="tester")

    edges = await get_decision_edges(async_session, new.id)
    assert [(e.kind, e.dst_decision_id) for e in edges] == [("supersedes", old.id)]
    assert old.superseded_by == new.id
    assert (await latest_acceptance(async_session, old.id)).currency == "superseded"
    # A superseded decision still resolves to itself: its history is what you
    # asked for when you named it.
    assert await resolve_decision_id(async_session, old.id) == old.id


async def test_merging_folds_a_candidate_and_redirects_its_id(async_session):
    repo = await insert_repo(async_session)
    candidate, target = await _seed(async_session, repo.id, "Duplicate", "Canonical")
    await accept_decision(async_session, target, accepter="tester")

    await merge_candidate(async_session, candidate, into_id=target.id, accepter="tester")

    assert await resolve_decision_id(async_session, candidate.id) == target.id
    # And the folded id cannot be accepted a second time under its own name.
    with pytest.raises(AcceptanceRefusedError):
        await accept_decision(async_session, candidate, accepter="tester")


async def test_merging_rests_on_the_evidence_the_target_was_confirmed_with(async_session):
    repo = await insert_repo(async_session)
    candidate, target = await _seed(async_session, repo.id, "Duplicate", "Canonical")
    for record in (candidate, target):
        record.evidence_commits_json = "[]"
        record.evidence_file = None
    await async_session.flush()
    # Evidence given at confirm is stored on the acceptance row, not on the record.
    await accept_decision(async_session, target, accepter="tester", evidence=["deadbeef"])

    acceptance = await merge_candidate(
        async_session, candidate, into_id=target.id, accepter="tester"
    )

    assert json.loads(acceptance.evidence_json) == ["deadbeef"]
    assert await resolve_decision_id(async_session, candidate.id) == target.id


async def test_merging_refuses_a_candidate_target_and_an_accepted_source(async_session):
    repo = await insert_repo(async_session)
    a, b = await _seed(async_session, repo.id, "A", "B")

    with pytest.raises(ValueError, match="candidate"):
        await merge_candidate(async_session, a, into_id=b.id, accepter="tester")

    await accept_decision(async_session, a, accepter="tester")
    await accept_decision(async_session, b, accepter="tester")
    with pytest.raises(ValueError, match="Supersede"):
        await merge_candidate(async_session, a, into_id=b.id, accepter="tester")


@pytest.mark.parametrize("retire", ["dismiss", "supersede"])
async def test_merging_into_a_retired_decision_does_not_restore_it(async_session, retire):
    repo = await insert_repo(async_session)
    candidate, target, successor = await _seed(
        async_session, repo.id, "Duplicate", "Retired", "Successor"
    )
    await accept_decision(async_session, target, accepter="tester")
    await accept_decision(async_session, successor, accepter="tester")
    if retire == "dismiss":
        await dismiss_candidate(async_session, target, accepter="tester")
    else:
        await supersede_decision(
            async_session, target, successor_id=successor.id, accepter="tester"
        )
    retired = (await latest_acceptance(async_session, target.id)).currency

    with pytest.raises(ValueError, match="not in force"):
        await merge_candidate(async_session, candidate, into_id=target.id, accepter="tester")

    assert (await latest_acceptance(async_session, target.id)).currency == retired
    assert await resolve_decision_id(async_session, candidate.id) == candidate.id


async def test_a_dismissed_candidate_survives_re_extraction(async_session):
    repo = await insert_repo(async_session)
    (rec,) = await _seed(async_session, repo.id, "Rejected idea")
    await dismiss_candidate(async_session, rec, reason="not a real decision")

    await bulk_upsert_decisions(async_session, repo.id, [_dict("Rejected idea")])

    refreshed = await async_session.get(DecisionRecord, rec.id)
    assert refreshed.status == "dismissed"
    assert not await is_accepted(async_session, rec.id)
    open_candidates = await list_candidates(async_session, repo.id, review_state="open")
    assert rec.id not in {r.id for r, _ in open_candidates}


async def test_a_split_request_never_splits_anything(async_session):
    repo = await insert_repo(async_session)
    (rec,) = await _seed(async_session, repo.id, "Two choices in one")

    await request_split(async_session, rec, reason="bundles caching and auth")

    rows = await list_candidates(async_session, repo.id, review_state="needs_split")
    assert [r.id for r, _ in rows] == [rec.id]
    assert rows[0][1].needs_split is True
    # Still exactly one record: machines flag, people split.
    all_rows = (
        (
            await async_session.execute(
                select(DecisionRecord).where(DecisionRecord.repository_id == repo.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(all_rows) == 1


# ---------------------------------------------------------------------------
# The status column stays a projection
# ---------------------------------------------------------------------------


async def test_update_decision_status_to_active_records_an_acceptance(async_session):
    """The web surface and the CLI must agree about what made a record govern."""
    repo = await insert_repo(async_session)
    (rec,) = await _seed(async_session, repo.id, "Via the API")

    await update_decision_status(async_session, rec.id, "active", accepter="web")

    acceptance = await latest_acceptance(async_session, rec.id)
    assert acceptance is not None and acceptance.accepter == "web"


async def test_update_decision_status_refuses_what_acceptance_refuses(async_session):
    repo = await insert_repo(async_session)
    (rec,) = await _seed(async_session, repo.id, "Unscoped")
    rec.affected_files_json = "[]"
    rec.affected_modules_json = "[]"
    await async_session.flush()

    with pytest.raises(ValueError, match="scope"):
        await update_decision_status(async_session, rec.id, "active", accepter="web")


async def test_effective_currency_reads_the_code_not_only_the_log(async_session):
    repo = await insert_repo(async_session)
    (rec,) = await _seed(async_session, repo.id, "Moved on")
    await accept_decision(async_session, rec, accepter="tester")

    assert await current_currency(async_session, rec) == "active"

    rec.staleness_score = 0.9
    await async_session.flush()
    assert await current_currency(async_session, rec) == "needs_review"

    rec.affected_files_json = json.dumps([])
    rec.affected_modules_json = json.dumps([])
    await async_session.flush()
    assert await current_currency(async_session, rec) == "uncheckable"


async def test_seq_retry_keeps_earlier_acceptances(async_session, monkeypatch):
    """The retry rolls back its own attempt, not the whole session.

    ``decision confirm`` writes many acceptances per session, so a root-scoped
    rollback here would discard every id reviewed before the collision.
    """
    repo = await insert_repo(async_session)
    first, second = await _seed(async_session, repo.id, "First", "Second")
    await accept_decision(async_session, first, accepter="tester")

    real_flush = AsyncSession.flush
    tripped: list[bool] = []

    async def flaky(self, *args, **kwargs):
        pending = [
            obj
            for obj in self.new
            if isinstance(obj, DecisionAcceptance) and obj.decision_id == second.id
        ]
        if pending and not tripped:
            tripped.append(True)
            raise IntegrityError("seq collision", None, Exception("unique"))
        return await real_flush(self, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "flush", flaky)
    await accept_decision(async_session, second, accepter="tester")
    monkeypatch.undo()

    assert tripped, "the collision never fired, so the retry was not exercised"
    assert await latest_acceptance(async_session, first.id) is not None
    assert await latest_acceptance(async_session, second.id) is not None


# ---------------------------------------------------------------------------
# Review verbs an agent drives
# ---------------------------------------------------------------------------


async def test_a_candidate_cannot_be_reaffirmed(async_session):
    repo = await insert_repo(async_session)
    (rec,) = await _seed(async_session, repo.id, "Never accepted")

    with pytest.raises(AcceptanceRefusedError, match="confirm"):
        await reaffirm_decision(async_session, rec, accepter="tester")
    assert not await is_accepted(async_session, rec.id)


async def test_a_withdrawn_decision_is_not_reaffirmed_back(async_session):
    repo = await insert_repo(async_session)
    (rec,) = await _seed(async_session, repo.id, "Withdrawn")
    await accept_decision(async_session, rec, accepter="tester")
    await dismiss_candidate(async_session, rec, reason="gone", accepter="tester")

    with pytest.raises(AcceptanceRefusedError, match="confirm"):
        await reaffirm_decision(async_session, rec, accepter="tester")


async def test_reaffirm_records_the_reason_and_evidence_given(async_session):
    repo = await insert_repo(async_session)
    (rec,) = await _seed(async_session, repo.id, "Re-read")
    await accept_decision(async_session, rec, accepter="tester")

    row = await reaffirm_decision(
        async_session, rec, accepter="tester", reason="still holds", evidence=["abc1234"]
    )

    assert (row.action, row.reason, json.loads(row.evidence_json)) == (
        "reaffirmed",
        "still holds",
        ["abc1234"],
    )


async def test_dismissing_a_candidate_signs_its_review_row_not_the_log(async_session):
    repo = await insert_repo(async_session)
    (rec,) = await _seed(async_session, repo.id, "Wrong idea")

    meta = await dismiss_candidate(
        async_session, rec, reason="not ours", accepter="claude_code", kind="agent",
        accepter_session="s-1",
    )

    assert (meta.dismissed_by, meta.dismissed_by_kind, meta.dismissed_session) == (
        "claude_code",
        "agent",
        "s-1",
    )
    # An acceptance row would make it a decision.
    assert not await is_accepted(async_session, rec.id)


async def test_a_deprecation_is_logged_as_one(async_session):
    repo = await insert_repo(async_session)
    (rec,) = await _seed(async_session, repo.id, "Retired")
    await accept_decision(async_session, rec, accepter="tester")

    await update_decision_status(async_session, rec.id, "deprecated", accepter="tester")

    latest = await latest_acceptance(async_session, rec.id)
    assert (latest.action, latest.currency) == ("deprecated", "dismissed")
    assert rec.status == "deprecated"


async def test_a_superseded_candidate_is_not_open_for_review(async_session):
    """A later commit can retire a candidate nobody reviewed; the queue and
    the lane counts must both drop it."""
    from repowise.core.persistence.crud.authority import count_decisions_by_lane

    repo = await insert_repo(async_session)
    live, retired = await _seed(async_session, repo.id, "Still open", "Reverted")
    retired.status = "superseded"
    await async_session.flush()

    open_ids = {r.id for r, _ in await list_candidates(async_session, repo.id)}
    lanes = await count_decisions_by_lane(async_session, repo.id)

    from repowise.core.persistence.crud import list_decisions

    page = await list_decisions(async_session, repo.id, accepted=False)

    assert open_ids == {live.id}
    assert (lanes["candidates"], lanes["total"]) == (1, 1)
    assert [r.id for r in page] == [live.id]


async def test_resolve_decision_id_prefix_resolution_and_disambiguation(async_session):
    from repowise.core.persistence.models import DecisionAlias

    repo = await insert_repo(async_session)
    dec1, dec2 = await _seed(async_session, repo.id, "First decision", "Second decision")
    # dec1.id and dec2.id share prefix if forged, so let's set known deterministic IDs
    dec1.id = "aaaaaaaa111111111111111111111111"
    dec2.id = "aaaaaaaa222222222222222222222222"
    dec3 = DecisionRecord(
        id="bbbbbbbb333333333333333333333333",
        repository_id=repo.id,
        title="Third decision",
        status="proposed",
        context="ctx",
        decision="dec",
        rationale="why",
        affected_files_json="[]",
    )
    async_session.add(dec3)

    # Alias rows: one merged, one superseded
    async_session.add(
        DecisionAlias(
            alias_id="cccccccc444444444444444444444444",
            repository_id=repo.id,
            decision_id=dec3.id,
            reason="merged",
        )
    )
    async_session.add(
        DecisionAlias(
            alias_id="dddddddd555555555555555555555555",
            repository_id=repo.id,
            decision_id=dec3.id,
            reason="superseded",
        )
    )
    await async_session.commit()

    # 1. Unambiguous record prefix
    assert await resolve_decision_id_prefix(async_session, "bbbbbbbb") == dec3.id

    # 2. Ambiguous record prefix raises AmbiguousDecisionIdError with candidates
    with pytest.raises(AmbiguousDecisionIdError) as exc_info:
        await resolve_decision_id_prefix(async_session, "aaaaaaaa")
    assert exc_info.value.candidates == [dec1.id, dec2.id]
    assert "ambiguous; use more characters" in str(exc_info.value)

    # 3. Merged alias prefix resolves to target decision
    assert await resolve_decision_id_prefix(async_session, "cccccccc") == dec3.id

    # 4. Superseded alias prefix is excluded and returns None
    assert await resolve_decision_id_prefix(async_session, "dddddddd") is None

    # 5. Non-matching prefix returns None
    assert await resolve_decision_id_prefix(async_session, "ffffffff") is None

    # 6. Empty prefix returns None
    assert await resolve_decision_id_prefix(async_session, "") is None

    # 7. Prefix shorter than min_length returns None
    assert await resolve_decision_id_prefix(async_session, "bbbb", min_length=8) is None


async def test_two_aliases_of_one_decision_sharing_a_prefix_are_not_ambiguous(async_session):
    from repowise.core.persistence.models import DecisionAlias

    repo = await insert_repo(async_session)
    (rec,) = await _seed(async_session, repo.id, "Merged twice")
    for alias_id in ("eeeeeeee111111111111111111111111", "eeeeeeee222222222222222222222222"):
        async_session.add(
            DecisionAlias(
                alias_id=alias_id, repository_id=repo.id, decision_id=rec.id, reason="merged"
            )
        )
    await async_session.commit()

    assert await resolve_decision_id_prefix(async_session, "eeeeeeee") == rec.id


async def test_a_pruned_scope_still_lets_the_decision_be_retired(async_session):
    """A scope whose files are gone is pruned to [], not a reason to strand a decision."""
    repo = await insert_repo(async_session)
    (rec,) = await _seed(async_session, repo.id, "Use Redis")
    await accept_decision(async_session, rec, accepter="tester")
    await set_record_scope(async_session, rec, [])  # what a prune leaves behind
    await async_session.flush()

    await deprecate_decision(async_session, rec, reason="the cache is gone", accepter="tester")

    assert (await latest_acceptance(async_session, rec.id)).currency == "dismissed"


async def test_a_pruned_scope_still_lets_the_decision_be_reaffirmed(async_session):
    repo = await insert_repo(async_session)
    (rec,) = await _seed(async_session, repo.id, "Use Redis")
    await accept_decision(async_session, rec, accepter="tester")
    await set_record_scope(async_session, rec, [])
    await async_session.flush()

    acceptance = await reaffirm_decision(async_session, rec, accepter="tester")

    assert acceptance.currency == "active"
    assert json.loads(acceptance.scope_json) == ["src/app.py"]


async def test_the_accepted_scope_is_what_the_last_acceptance_named(async_session):
    repo = await insert_repo(async_session)
    (rec,) = await _seed(async_session, repo.id, "Use Redis")
    await accept_decision(async_session, rec, accepter="tester", scope=["src/cache.py"])

    assert await accepted_scope(async_session, rec.id) == ["src/cache.py"]
