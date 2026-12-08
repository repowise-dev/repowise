"""A host's decision log, read in place of the store's own.

``serving(ctx, decision_authority=...)`` hands the tools a log the host keeps
itself. The tools must then report a decision exactly as they would had the
same rows been written to the store, and a call with nothing injected must not
change at all.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from sqlalchemy import delete, select, update

from repowise.core.persistence.crud import accepted_predicate
from repowise.core.persistence.crud.authority import (
    accept_decision,
    dismiss_candidate,
    set_pinned,
)
from repowise.core.persistence.crud.host_authority import (
    DecisionAuthority,
    acceptances,
    using_authority,
)
from repowise.core.persistence.models import (
    DecisionAcceptance,
    DecisionCandidateMeta,
    DecisionRecord,
)
from repowise.server.mcp_server import embed

_FILE = "src/auth/service.py"


async def _replies() -> str:
    """What get_why, get_overview, get_context and get_risk say about the decisions."""
    from repowise.server.mcp_server import get_context, get_overview, get_risk, get_why

    replies = {
        "why_path": await get_why(_FILE),
        "why_dashboard": await get_why(),
        "overview": await get_overview(include=["decisions"]),
        "context": await get_context([_FILE], include=["decisions"]),
        "risk": await get_risk(targets=[_FILE]),
        "risk_pr": await get_risk(changed_files=[_FILE]),
    }
    return json.dumps(replies, sort_keys=True, default=str)


async def _record(session, did: str) -> DecisionRecord:
    return (
        await session.execute(select(DecisionRecord).where(DecisionRecord.id == did))
    ).scalar_one()


async def _review_in_store(session) -> None:
    """Accept and pin dec1, dismiss the candidate dec2, as a person would in the store."""
    dec1 = await _record(session, "dec1")
    await accept_decision(session, dec1, accepter="tester", scope=[_FILE], evidence=["abc1234"])
    await set_pinned(session, dec1, True, accepter="tester", kind="person", reason="law")
    await dismiss_candidate(session, await _record(session, "dec2"), reason="not a decision")
    await session.flush()


async def _move_review_to_host(session, repo_id: str) -> DecisionAuthority:
    """The store's review, taken out of the store and handed back as a host log."""
    rows = [
        {c.name: getattr(row, c.name) for c in DecisionAcceptance.__table__.columns}
        for row in (await session.execute(select(DecisionAcceptance))).scalars()
    ]
    await session.execute(delete(DecisionAcceptance))
    await session.execute(delete(DecisionCandidateMeta))
    await session.execute(update(DecisionRecord).values(status="proposed"))
    await session.flush()
    session.expunge_all()
    return DecisionAuthority(repository_id=repo_id, acceptances=rows, dismissed=frozenset({"dec2"}))


def test_nothing_injected_reads_the_stored_table_and_column():
    assert acceptances() is DecisionAcceptance
    from repowise.core.persistence.finding_status import current_overlay

    assert current_overlay() is None
    stored = (
        select(DecisionAcceptance.id)
        .where(DecisionAcceptance.decision_id == DecisionRecord.id)
        .exists()
    )
    assert str(accepted_predicate()) == str(stored)


@pytest.mark.asyncio
async def test_a_host_log_reads_exactly_as_the_same_rows_in_the_store(session, setup_mcp):
    await _review_in_store(session)
    stored = await _replies()
    # The review reaches every surface: authority, pin, status and the dismissal.
    for reported in ('"authority": "accepted"', '"pinned": true', '"dismissed": 1', '"top_active"'):
        assert reported in stored

    authority = await _move_review_to_host(session, setup_mcp)
    before = await _replies()
    with embed.serving(None, decision_authority=authority):
        hosted = await _replies()
    after = await _replies()

    assert before != stored  # the store alone no longer knows the review
    assert hosted == stored
    # The block leaves nothing behind, a stored read view included.
    assert after == before


@pytest.mark.asyncio
async def test_nothing_injected_is_byte_identical(session, setup_mcp):
    await _review_in_store(session)
    plain = await _replies()
    with embed.serving(None), using_authority(None):
        served = await _replies()
    assert served == plain


@pytest.mark.asyncio
async def test_the_host_log_replaces_the_stored_one(session, setup_mcp):
    await _review_in_store(session)
    with using_authority(DecisionAuthority(repository_id=setup_mcp)):
        from repowise.server.mcp_server import get_why

        reply = await get_why(_FILE)
    rows = [*reply.get("decisions", []), *reply.get("candidates", [])]
    assert rows
    assert all(row.get("authority") != "accepted" for row in rows)


@pytest.mark.asyncio
async def test_concurrent_calls_each_read_their_own_log(session, setup_mcp):
    await _review_in_store(session)
    authority = await _move_review_to_host(session, setup_mcp)
    alone = await _replies()
    with using_authority(authority):
        reviewed = await _replies()
    assert alone != reviewed

    async def call(log: DecisionAuthority | None) -> list[str]:
        out = []
        with embed.serving(None, decision_authority=log):
            for _ in range(3):
                out.append(await _replies())
                await asyncio.sleep(0)
        return out

    with_log, without, again = await asyncio.gather(call(authority), call(None), call(authority))
    assert set(with_log) == {reviewed}
    assert set(without) == {alone}
    assert set(again) == {reviewed}


@pytest.mark.asyncio
async def test_a_host_row_never_resolves_to_a_stored_instance(session, setup_mcp):
    """The session already holds the stored row; the host's row with its id still wins."""
    from repowise.core.persistence.crud.authority import latest_acceptance

    await _review_in_store(session)
    stored = await latest_acceptance(session, "dec1")
    assert stored is not None and stored.currency == "active"
    row = {c.name: getattr(stored, c.name) for c in DecisionAcceptance.__table__.columns}
    log = DecisionAuthority(
        repository_id=setup_mcp, acceptances=[{**row, "currency": "needs_review"}]
    )
    with using_authority(log):
        hosted = await latest_acceptance(session, "dec1")
    assert hosted is not stored
    assert hosted.currency == "needs_review"
    assert stored.currency == "active"


def test_status_follows_what_the_engine_writers_leave():
    def log(*actions: tuple[str, str]) -> dict[str, str]:
        rows = [
            {"decision_id": "d", "seq": seq, "action": action, "currency": currency}
            for seq, (action, currency) in enumerate(actions, 1)
        ]
        return DecisionAuthority(repository_id="r", acceptances=rows).statuses

    assert log(("accepted", "active")) == {"d": "active"}
    assert log(("accepted", "active"), ("pinned", "active")) == {"d": "active"}
    # dismiss_candidate on a decision writes ``dismissed``; deprecate_decision ``deprecated``.
    assert log(("accepted", "active"), ("dismissed", "dismissed")) == {"d": "dismissed"}
    assert log(("accepted", "active"), ("deprecated", "dismissed")) == {"d": "deprecated"}
    assert log(("accepted", "active"), ("superseded", "superseded")) == {"d": "superseded"}
    dismissed = DecisionAuthority(repository_id="r", dismissed=frozenset({"c"}))
    assert dismissed.statuses == {"c": "dismissed"}


@pytest.mark.asyncio
async def test_change_review_reads_status_from_the_host_log(session, factory, setup_mcp):
    """get_change_risk's decision rows; a session opened inside the block, as a tool opens one."""
    from repowise.core.changes.collect import _decisions

    await _review_in_store(session)
    authority = await _move_review_to_host(session, setup_mcp)

    async def rows() -> dict:
        async with factory() as fresh:
            return {d["id"]: d for d in await _decisions(fresh, setup_mcp, [_FILE])}

    before = await rows()
    with using_authority(authority):
        hosted = await rows()
    assert before["dec1"]["status"] == "proposed"
    assert before["dec1"]["authority"] == "candidate"
    assert hosted["dec1"]["status"] == "active"
    assert hosted["dec1"]["authority"] == "accepted"


@pytest.mark.asyncio
async def test_a_grant_the_store_has_not_seen_rereads_the_record(session, setup_mcp):
    """A grant re-anchors staleness and clears the rule verdict, from the host log too."""
    await session.execute(
        update(DecisionRecord)
        .where(DecisionRecord.id == "dec1")
        .values(staleness_score=0.9, rule_check="drifted", rule_check_basis="moved")
    )
    await session.flush()
    await _review_in_store(session)
    stored = await _replies()

    log = await _move_review_to_host(session, setup_mcp)
    await session.execute(
        update(DecisionRecord)
        .where(DecisionRecord.id == "dec1")
        .values(staleness_score=0.9, rule_check="drifted", rule_check_basis="moved")
    )
    await session.flush()
    session.expunge_all()
    built = await DecisionAuthority.build(
        session, setup_mcp, log.acceptances, log.dismissed, granted_after=None
    )
    session.expunge_all()
    with using_authority(log):
        unanchored = await _replies()
    with using_authority(built):
        hosted = await _replies()

    assert built.regranted["dec1"]["rule_check"] is None
    assert unanchored != stored
    assert hosted == stored


@pytest.mark.asyncio
async def test_a_grant_before_the_store_was_built_is_left_to_the_store(session, setup_mcp):
    from datetime import UTC, datetime

    await _review_in_store(session)
    log = await _move_review_to_host(session, setup_mcp)
    built = await DecisionAuthority.build(
        session, setup_mcp, log.acceptances, granted_after=datetime(2999, 1, 1, tzinfo=UTC)
    )
    assert built.regranted == {}


@pytest.mark.asyncio
async def test_a_large_log_stays_clear_of_the_parameter_limit(session, setup_mcp):
    from repowise.core.persistence.crud.authority import (
        count_decisions_by_lane,
        decision_currencies,
    )

    rows = [
        {"decision_id": f"d{i}", "seq": 1, "reason": 'it\'s "quoted"', "accepter": "x"}
        for i in range(20_000)
    ]
    rows.append({"decision_id": "dec1", "seq": 1, "accepter": "x"})
    log = DecisionAuthority(repository_id=setup_mcp, acceptances=rows)
    with using_authority(log):
        records = list((await session.execute(select(DecisionRecord))).scalars())
        currencies = await decision_currencies(session, setup_mcp, records)
        lanes = await count_decisions_by_lane(session, setup_mcp)
        listed = await session.execute(
            select(DecisionRecord.id).where(DecisionRecord.status == "active")
        )
    assert currencies == {"dec1": "active"}
    assert lanes["candidates"] == 1
    assert [r for (r,) in listed] == ["dec1"]


def test_decision_statuses_sit_beside_a_finding_overlay_in_either_order():
    from repowise.core.persistence.finding_status import overlaid_tables, status_overlay

    log = DecisionAuthority(
        repository_id="r", acceptances=[{"decision_id": "d", "seq": 1, "accepter": "x"}]
    )
    findings = {"health_findings": {"1": "dismissed"}}
    for outer, inner in (
        (using_authority(log), status_overlay(findings)),
        (status_overlay(findings), using_authority(log)),
    ):
        with outer, inner:
            assert overlaid_tables() == {"decision_records", "health_findings"}
    assert overlaid_tables() == frozenset()


@pytest.mark.asyncio
async def test_a_change_review_under_a_host_log_is_not_cached():
    from types import SimpleNamespace

    from repowise.server.mcp_server.tool_change_risk.cache import cache_key

    with using_authority(DecisionAuthority(repository_id="r")):
        key = await cache_key(SimpleNamespace(path="."), "HEAD~1..HEAD", None, None, (), 200)
    assert key is None
