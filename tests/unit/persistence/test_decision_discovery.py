"""The records an agent's discovery pass checks, and the agreements it can move.

The pass is about background on the busiest production code: what an agent
editing that code would most often miss. Each fixture below puts the wanted
order against insertion and id order, so an unranked read cannot pass.
"""

from __future__ import annotations

import json

from repowise.core.persistence.crud.authority import (
    accept_decision,
    dismiss_candidate,
    hold_decision,
)
from repowise.core.persistence.crud.decision_discovery import (
    agreement_records,
    background_records,
    decision_prompt_for,
    discovery_records,
)
from repowise.core.persistence.models import (
    DecisionEvidence,
    DecisionRecord,
    GitMetadata,
    HealthFileMetric,
)
from tests.unit.persistence.helpers import insert_repo


async def _record(session, repo_id, rec_id, files, **overrides) -> DecisionRecord:
    fields = {
        "title": f"title {rec_id}",
        "decision": f"decision {rec_id}",
        "rationale": "why",
        "status": "proposed",
        "source": "pr",
        **overrides,
    }
    rec = DecisionRecord(
        id=rec_id, repository_id=repo_id, affected_files_json=json.dumps(files), **fields
    )
    session.add(rec)
    await session.flush()
    return rec


async def _accept(session, rec: DecisionRecord) -> None:
    await accept_decision(
        session, rec, accepter="t", evidence=[f"seed:{rec.id}"], scope=["src/app.py"]
    )
    await session.commit()


def _git(repo_id, path, *, hot=False, score=None, churn=0.0) -> GitMetadata:
    return GitMetadata(
        repository_id=repo_id,
        file_path=path,
        is_hotspot=hot,
        temporal_hotspot_score=score,
        churn_percentile=churn,
    )


async def test_busiest_production_file_first(async_session):
    repo = await insert_repo(async_session)
    async_session.add_all(
        [
            _git(repo.id, "src/cold.py", churn=0.1),
            _git(repo.id, "src/warm.py", hot=True, score=0.4, churn=0.9),
            _git(repo.id, "src/hot.py", hot=True, score=0.9, churn=0.5),
        ]
    )
    await _record(async_session, repo.id, "a1", ["src/cold.py"])
    await _record(async_session, repo.id, "b2", ["src/warm.py"])
    await _record(async_session, repo.id, "c3", ["src/cold.py", "src/hot.py"])
    await async_session.commit()

    found = await discovery_records(async_session, repo.id)

    assert [r["id"] for r in found] == ["c3", "b2", "a1"]
    # The busiest file leads the record's own list.
    assert found[0]["files"] == ["src/hot.py", "src/cold.py"]


def _evidence(rec_id, source, commit, rank=7) -> DecisionEvidence:
    return DecisionEvidence(
        decision_id=rec_id, source=source, source_rank=rank, evidence_commit=commit
    )


async def test_evidence_before_heat(async_session):
    """A record that says why beats one that does not; then a rule stated in more than one
    commit beats a one-off on a hotter file; more sources, then a better source, break the
    rest."""
    repo = await insert_repo(async_session)
    async_session.add_all(
        [_git(repo.id, "src/hot.py", hot=True, score=0.9), _git(repo.id, "lib/cold.py", churn=0.1)]
    )
    await _record(async_session, repo.id, "a_once", ["src/hot.py"])
    await _record(async_session, repo.id, "b_twice", ["lib/cold.py"])
    await _record(async_session, repo.id, "c_twice_unsaid", ["src/hot.py"], rationale="")
    await _record(async_session, repo.id, "d_two_sources", ["lib/cold.py"])
    await _record(async_session, repo.id, "e_comment", ["lib/cold.py"], source="comment")
    async_session.add_all(
        [
            _evidence("a_once", "pr", "c1"),
            _evidence("b_twice", "pr", "c2"),
            _evidence("b_twice", "pr", "c3"),
            _evidence("c_twice_unsaid", "pr", "c4"),
            _evidence("c_twice_unsaid", "pr", "c5"),
            # The same commit twice is one piece of evidence, from two sources.
            _evidence("d_two_sources", "pr", "c6"),
            _evidence("d_two_sources", "git_archaeology", "c6", rank=6),
            _evidence("e_comment", "comment", "c7", rank=3),
        ]
    )
    await async_session.commit()

    found = [rec.id for rec, _meta, _files in await background_records(async_session, repo.id)]

    assert found == ["b_twice", "d_two_sources", "a_once", "e_comment", "c_twice_unsaid"]


async def test_first_pass_spreads_across_directories(async_session):
    repo = await insert_repo(async_session)
    async_session.add_all(
        [_git(repo.id, "src/hot.py", hot=True, score=0.9), _git(repo.id, "lib/cold.py", churn=0.1)]
    )
    for i in range(4):
        await _record(async_session, repo.id, f"hot{i}", ["src/hot.py"])
    await _record(async_session, repo.id, "cold", ["lib/cold.py"])
    await async_session.commit()

    assert [r["id"] for r in await discovery_records(async_session, repo.id, limit=3)] == [
        "hot0", "hot1", "cold",
    ]
    # With room left, the rest of the busy directory fills it, each in its ranked place.
    assert [r["id"] for r in await discovery_records(async_session, repo.id)] == [
        "hot0", "hot1", "hot2", "hot3", "cold",
    ]
    # Each line carries the decision sentence, so a non-decision shows without opening it.
    assert (await discovery_records(async_session, repo.id))[0]["decision"] == "decision hot0"


async def test_only_production_code_with_history_counts(async_session):
    repo = await insert_repo(async_session)
    async_session.add_all(
        [
            _git(repo.id, "src/gen_pb2.py", hot=True, score=0.99),
            _git(repo.id, "tests/test_app.py", hot=True, score=0.98),
            _git(repo.id, "src/app.py", score=0.1),
            HealthFileMetric(repository_id=repo.id, file_path="src/gen_pb2.py", code_origin="generated"),
        ]
    )
    await _record(async_session, repo.id, "gen", ["src/gen_pb2.py"])
    await _record(async_session, repo.id, "tst", ["tests/test_app.py"])
    await _record(async_session, repo.id, "none", ["src/never_in_git.py"])
    await _record(async_session, repo.id, "app", ["src/app.py"])
    await async_session.commit()

    assert [r["id"] for r in await discovery_records(async_session, repo.id)] == ["app"]


async def test_leaves_out_what_is_not_background(async_session):
    repo = await insert_repo(async_session)
    async_session.add(_git(repo.id, "src/app.py", hot=True, score=0.5))
    await _record(async_session, repo.id, "bg", ["src/app.py"])
    await _record(async_session, repo.id, "agent", ["src/app.py"], source="agent")
    await _record(async_session, repo.id, "agree", ["src/app.py"], kind="agreement")
    await _record(async_session, repo.id, "footprint", ["src/app.py"], scope_basis="commit_footprint")
    gone = await _record(async_session, repo.id, "gone", ["src/app.py"])
    inforce = await _record(async_session, repo.id, "inforce", ["src/app.py"])
    await async_session.commit()
    await _accept(async_session, inforce)
    await dismiss_candidate(async_session, gone, reason="a bug fix", accepter="t", kind="agent")
    await async_session.commit()

    assert [r["id"] for r in await discovery_records(async_session, repo.id)] == ["bg"]


async def test_capped(async_session):
    repo = await insert_repo(async_session)
    async_session.add(_git(repo.id, "src/app.py", hot=True, score=0.5))
    for i in range(25):
        await _record(async_session, repo.id, f"r{i:02d}", ["src/app.py"])
    await async_session.commit()

    prompt = await decision_prompt_for(async_session, repo.id, "discover")

    assert prompt.kind == "discover"
    assert len(prompt.ids) == 10


async def test_no_background_falls_back_to_recording(async_session):
    repo = await insert_repo(async_session)
    await async_session.commit()

    prompt = await decision_prompt_for(async_session, repo.id, "discover")

    assert prompt.kind == "add" and prompt.ids == ()
    assert "repowise decision add" in prompt.text


async def test_agreements_in_force_first_and_retired_left_out(async_session):
    repo = await insert_repo(async_session)
    await _record(async_session, repo.id, "bg", [], kind="agreement")
    law = await _record(async_session, repo.id, "law", [], kind="agreement")
    await _record(async_session, repo.id, "old", [], kind="agreement", status="dismissed")
    await _record(async_session, repo.id, "code", ["src/app.py"])
    await async_session.commit()
    await _accept(async_session, law)

    found = await agreement_records(async_session, repo.id)

    assert [r["id"] for r in found] == ["law", "bg"]
    prompt = await decision_prompt_for(async_session, repo.id, "agreements")
    assert prompt.ids == ("law", "bg")
    assert "CLAUDE.md" in prompt.text


async def test_review_all_queue_is_the_discovery_set(async_session):
    """The whole-queue pass skips what discovery skips: agreements, agents' pending records,
    records an agent confirmed that wait for their commit, and records naming no production
    file."""
    repo = await insert_repo(async_session)
    async_session.add_all(
        [_git(repo.id, "src/app.py", hot=True, score=0.5), _git(repo.id, "tests/test_app.py")]
    )
    await _record(async_session, repo.id, "agree", ["src/app.py"], kind="agreement")
    await _record(async_session, repo.id, "agent", ["src/app.py"], source="agent")
    await _record(async_session, repo.id, "tst", ["tests/test_app.py"])
    await _record(async_session, repo.id, "nofile", [])
    # A mined record an agent confirmed keeps its source while its commit waits to land.
    held = await _record(async_session, repo.id, "held", ["src/app.py"])
    await hold_decision(
        async_session, held, agent="claude_code", reason="agents would miss it",
        scope=["src/app.py"], commits=["abc1234"],
    )
    await async_session.commit()

    assert await background_records(async_session, repo.id) == []
    assert (await decision_prompt_for(async_session, repo.id, "review_all")).text == ""

    for i in range(25):
        await _record(async_session, repo.id, f"r{i:02d}", ["src/app.py"])
    await async_session.commit()

    found = [rec.id for rec, _meta, _files in await background_records(async_session, repo.id)]
    # Uncapped, unlike the discovery pass, and ending on id so an offset pages it.
    assert found == [f"r{i:02d}" for i in range(25)]
    assert (await decision_prompt_for(async_session, repo.id, "review_all")).text


# -- the pure ranking a caller without a session reuses ----------------------


def test_evidence_strength_counts_anchors_sources_and_best_rank():
    from repowise.core.persistence.crud.decision_discovery import evidence_strength

    rows = [("pr", 5, "c1"), ("pr", 7, "c2"), ("adr", None, "c3")]
    assert evidence_strength(rows, ["c1"], "pr") == (2, 2, 7)
    # No evidence row: the record's own commits anchor it, its source ranks it.
    anchors, sources, authority = evidence_strength([], ["c9", ""], "adr")
    assert (anchors, sources) == (1, 0) and authority > 0


def test_discovery_order_key_puts_stated_rationale_then_evidence_then_heat_first():
    from repowise.core.persistence.crud.decision_discovery import discovery_order_key

    heat = {"a/hot.py": (True, 0.9, 50.0), "b/cold.py": (False, 0.1, 1.0)}

    def key(rid, rationale, strength, busiest):
        return discovery_order_key(
            record_id=rid,
            rationale=rationale,
            confidence=0.5,
            strength=strength,
            busiest=busiest,
            heat=heat,
        )

    keys = {
        "unstated": key("r1", " ", (2, 2, 9), "a/hot.py"),
        "weak": key("r2", "why", (1, 1, 1), "a/hot.py"),
        "strong_cold": key("r3", "why", (2, 1, 1), "b/cold.py"),
        "strong_hot": key("r4", "why", (2, 1, 1), "a/hot.py"),
    }
    order = sorted(keys, key=keys.get)
    assert order == ["strong_hot", "strong_cold", "weak", "unstated"]


def test_spread_by_directory_caps_each_directory_then_fills_in_rank_order():
    from repowise.core.persistence.crud.decision_discovery import spread_by_directory

    ranked = ["a/1.py", "a/2.py", "a/3.py", "b/1.py", "a/4.py"]
    assert spread_by_directory(ranked, lambda p: p, 3) == ["a/1.py", "a/2.py", "b/1.py"]
    assert spread_by_directory(ranked, lambda p: p, 4) == ["a/1.py", "a/2.py", "a/3.py", "b/1.py"]
    assert spread_by_directory(ranked, lambda p: p, 0) == []
