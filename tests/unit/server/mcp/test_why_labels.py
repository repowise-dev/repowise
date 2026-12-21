"""get_why labels a record by what review did to it, in every mode.

A dismissed or merged candidate is not an open one, a withdrawn ruling is not
a candidate, a replaced record names its successor, and a record that only
mentions a question's words in passing is not the answer to it.
"""

from __future__ import annotations

import json

import pytest

from repowise.core.persistence.crud.authority import (
    accept_decision,
    dismiss_candidate,
    merge_candidate,
    request_split,
    supersede_decision,
)
from repowise.core.persistence.models import DecisionRecord

_PATH = "src/cache/store.py"


def _record(rec_id: str, title: str, decision: str, **kw) -> DecisionRecord:
    return DecisionRecord(
        id=rec_id,
        repository_id="repo1",
        title=title,
        decision=decision,
        rationale=kw.pop("rationale", "Measured on the fixture"),
        status=kw.pop("status", "proposed"),
        source=kw.pop("source", "cli"),
        affected_files_json=json.dumps(kw.pop("files", [_PATH])),
        affected_modules_json="[]",
        tags_json=json.dumps(kw.pop("tags", [])),
        confidence=0.8,
        **kw,
    )


async def _seed(session, *records: DecisionRecord) -> None:
    session.add_all(records)
    await session.flush()


async def _accept(session, rec_id: str) -> DecisionRecord:
    rec = await session.get(DecisionRecord, rec_id)
    await accept_decision(session, rec, accepter="test", evidence=["pr#1"])
    await session.flush()
    return rec


def _ids(rows) -> list[str]:
    return [r["id"] for r in rows or []]


@pytest.mark.asyncio
async def test_a_path_serves_only_open_candidates(session, setup_mcp):
    from repowise.server.mcp_server import get_why

    await _seed(
        session,
        _record("rule", "Cache entries expire after ten minutes", "Expire cache entries at 600s"),
        _record("open", "Cache keys carry the tenant", "Prefix cache keys with the tenant id"),
        _record("gone", "Cache keys carry the user", "Prefix cache keys with the user id"),
        _record("folded", "Cache entries expire quickly", "Expire entries fast"),
        _record("replaced", "Cache in process", "Keep the cache in process", status="superseded"),
        _record("bundled", "Cache size and TTL", "Cap the cache at 1k; expire at 600s"),
    )
    await _accept(session, "rule")
    await dismiss_candidate(session, await session.get(DecisionRecord, "gone"), reason="wrong")
    await merge_candidate(session, await session.get(DecisionRecord, "folded"), into_id="rule", accepter="test")
    await request_split(session, await session.get(DecisionRecord, "bundled"), reason="two")
    await session.flush()

    single = await get_why(_PATH)
    cards = await get_why(targets=[_PATH, "src/other.py"])

    assert _ids(single["decisions"]) == ["rule"]
    assert _ids(single.get("candidates")) == ["open"]
    assert single["candidates"][0]["authority"] == "candidate"
    card = cards["target_context"][_PATH]
    assert _ids(card["governing_decisions"]) == ["rule"]
    assert _ids(card.get("candidate_decisions")) == ["open"]


@pytest.mark.asyncio
async def test_a_withdrawn_ruling_reads_withdrawn_in_search_and_by_id(session, setup_mcp):
    from repowise.server.mcp_server import get_why

    await _seed(
        session,
        _record("old", "Cache eviction uses LRU order", "Evict cache entries in LRU order"),
        _record("new", "Cache eviction uses LFU order", "Evict cache entries in LFU order"),
    )
    old = await _accept(session, "old")
    await _accept(session, "new")
    await supersede_decision(session, old, successor_id="new", accepter="test")
    await session.flush()

    search = await get_why("why does cache eviction use LRU order")
    by_id = await get_why(id="old")

    rows = {r["id"]: r for r in search["decisions"]}
    assert rows["old"]["authority"] == "withdrawn"
    assert rows["old"]["superseded_by"] == "new"
    assert by_id["decisions"][0]["authority"] == "withdrawn"
    assert "superseded_by" not in rows["new"]


@pytest.mark.asyncio
async def test_search_serves_the_successor_before_the_record_it_replaced(session, setup_mcp):
    """The successor joins even when the question's words are only in the old record."""
    from repowise.server.mcp_server import get_why

    await _seed(
        session,
        _record("old", "Retry webhooks three times", "Retry a failed webhook three times"),
        _record("new", "Hand failed deliveries to the dead-letter queue", "Queue them once"),
    )
    old = await _accept(session, "old")
    await _accept(session, "new")
    await supersede_decision(session, old, successor_id="new", accepter="test")
    await session.flush()

    result = await get_why("why retry webhooks three times")

    assert _ids(result["decisions"])[:2] == ["new", "old"]
    assert result["decisions"][1]["superseded_by"] == "new"
    # Served in full though its title shares no word with the question.
    assert result["decisions"][0]["decision"]
    assert result["answer_basis"] == "decision"


@pytest.mark.asyncio
async def test_a_record_naming_the_words_in_passing_is_not_the_answer(session, setup_mcp):
    from repowise.server.mcp_server import get_why

    await _seed(
        session,
        _record(
            "passing",
            "Count real dead-code lines",
            "Store unknown counts as NULL on PostgreSQL and 0 on old SQLite stores",
            tags=["dead-code"],
        ),
    )
    await _accept(session, "passing")

    result = await get_why("why did we choose SQLite over PostgreSQL")

    row = result["decisions"][0]
    assert row["id"] == "passing"
    assert "decision" not in row and row["authority"] == "accepted"
    assert result.get("answer_basis") != "decision"
    # Anchored on the file it governs, its card lists it by title too.
    anchored = await get_why("why did we choose SQLite over PostgreSQL", targets=[_PATH])
    card = anchored["target_context"][_PATH]["governing_decisions"]
    assert [r["id"] for r in card] == ["passing"] and "decision" not in card[0]
    assert anchored.get("answer_basis") != "decision"


@pytest.mark.asyncio
async def test_a_record_whose_title_names_the_subject_still_answers(session, setup_mcp):
    """The guard above, not a gate on every passing mention."""
    from repowise.server.mcp_server import get_why

    await _seed(
        session,
        _record(
            "onpoint",
            "Keep the index in SQLite",
            "Store the index in one SQLite file, not PostgreSQL",
        ),
    )
    await _accept(session, "onpoint")

    result = await get_why("why did we choose SQLite over PostgreSQL")

    assert result["decisions"][0]["decision"]
    assert result["answer_basis"] == "decision"



def test_a_successor_no_one_scored_survives_a_leading_rule():
    """A rule leads, so weaker background is shed; the pulled-in successor is not."""
    from repowise.server.mcp_server._budget import OmissionCollector
    from repowise.server.mcp_server.tool_why.search import _behind_an_answer

    rows = [
        {"id": "lead", "authority": "accepted"},
        {"id": "next", "authority": "candidate"},
        {"id": "old", "authority": "candidate", "superseded_by": "next"},
        {"id": "weaker", "authority": "candidate"},
    ]
    scores = {"lead": 1.0, "old": 1.0, "weaker": 0.7}

    kept = _behind_an_answer(rows, scores, OmissionCollector("get_why"))

    assert [r["id"] for r in kept] == ["lead", "next", "old"]
