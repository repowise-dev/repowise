"""Background retention: which mined records it retires, and which it never touches."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from repowise.core.persistence.crud import bulk_upsert_decisions
from repowise.core.persistence.crud.authority import resolve_decision_id
from repowise.core.persistence.decision_retention import (
    RETENTION_KIND,
    RETENTION_SIGNER,
    apply_retention,
    retirement_reason,
)
from repowise.core.persistence.models import DecisionCandidateMeta, DecisionRecord
from tests.unit.persistence.helpers import accept, insert_repo

_COMMIT = "abc1234def5678"


def _rec(**fields) -> SimpleNamespace:
    base = {
        "title": "Cap code search results at fifteen lines",
        "decision": "",
        "rationale": "",
        "context": "",
        "consequences_json": "[]",
        "alternatives_json": "[]",
    }
    return SimpleNamespace(**{**base, **fields})


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({}, "empty"),
        ({"decision": "cap the code search results at fifteen lines"}, "title_echo"),
        # A number the title lacks is information.
        ({"decision": "cap the code search results at 15 lines"}, None),
        # Anything that says why keeps it, whatever the decision field says.
        ({"rationale": "Larger payloads crowd the agent's context."}, None),
        ({"context": "Results ran to 400 lines on monorepos."}, None),
        ({"alternatives_json": json.dumps(["No cap"])}, None),
        ({"consequences_json": json.dumps(["Long files are cut"])}, None),
        # A decision that adds to its title is a claim of its own.
        ({"decision": "Search stops at 15 lines per file and says how many it left out."}, None),
        ({"decision": "node: modules stay outside the checkout"}, None),
        ({"title": "Use 2 workers", "decision": "use 3 workers"}, None),
        ({"title": "Do not use Redis", "decision": "use Redis"}, None),
        ({"decision": "perf(search): cap code search results at fifteen lines"}, "commit_subject"),
        ({"decision": "perf(search): cap results so replies stay small"}, None),
        ({"decision": "perf(search): cap results\n\nThe cap is 15 lines per file."}, None),
    ],
)
def test_retirement_reason(fields, expected):
    assert retirement_reason(_rec(**fields)) == expected


async def _seed(session, repo_id: str, spec: dict) -> DecisionRecord:
    rec = DecisionRecord(
        id=spec["id"].ljust(32, "0"),
        repository_id=repo_id,
        title=spec["title"],
        status=spec.get("status", "proposed"),
        decision=spec.get("decision", ""),
        rationale=spec.get("rationale", ""),
        context=spec.get("context", ""),
        source=spec.get("source", "pr"),
        kind="architectural",
        confidence=0.5,
        affected_files_json=json.dumps(spec.get("files", ["src/search.py"])),
        evidence_commits_json=json.dumps(spec.get("commits", [_COMMIT])),
    )
    session.add(rec)
    await session.flush()
    if "meta" in spec:
        session.add(
            DecisionCandidateMeta(decision_id=rec.id, repository_id=repo_id, **spec["meta"])
        )
    await session.flush()
    return rec


_ECHO = {"title": "Split guard helpers", "decision": "split the guard helpers"}


async def test_retires_a_mined_echo_and_signs_it(async_session):
    repo = await insert_repo(async_session)
    rec = await _seed(async_session, repo.id, {"id": "echo", **_ECHO})

    counts = await apply_retention(async_session, repo.id)

    assert counts == {"title_echo": 1}
    assert rec.status == "dismissed"
    meta = await async_session.get(DecisionCandidateMeta, rec.id)
    assert meta.review_state == "dismissed"
    assert (meta.dismissed_by, meta.dismissed_by_kind) == (RETENTION_SIGNER, RETENTION_KIND)
    assert "repeats the title" in meta.dismissed_reason
    # Idempotent.
    assert await apply_retention(async_session, repo.id) == {}


@pytest.mark.parametrize(
    "spec",
    [
        {"source": "cli"},
        {"source": "agent"},
        {"source": "adr"},
        {"source": "inline_marker"},
        {"source": "pr_review"},
        {"source": "conventions"},
        {"meta": {"review_state": "open", "needs_split": True}},
        {"meta": {"review_state": "merged"}},
        {"meta": {"review_state": "open", "grounding_json": json.dumps({"agent": "claude"})}},
        {"status": "superseded"},
    ],
)
async def test_leaves_records_it_may_not_judge(async_session, spec):
    repo = await insert_repo(async_session)
    rec = await _seed(async_session, repo.id, {"id": "kept", **_ECHO, **spec})
    status = rec.status

    assert await apply_retention(async_session, repo.id) == {}
    assert rec.status == status


_RULE = (
    "Search stops at 15 lines per file and says how many lines it left out, so a "
    "monorepo query cannot crowd the agent's context"
)
_RESTATED = (
    "Search stops at 15 lines per file and says how many lines it left out, so a "
    "monorepo query cannot crowd the agent's context window"
)
#: Says nothing past its title, which names the same choice as the rule's.
_THIN = {"title": "Cap the search lines per file", "decision": "cap the search lines per file"}


async def test_a_restatement_of_a_rule_is_dismissed_and_the_rule_is_untouched(async_session):
    repo = await insert_repo(async_session)
    rule = await _seed(
        async_session,
        repo.id,
        {
            "id": "rule",
            "title": "Cap search lines per file",
            "decision": _RULE,
            "rationale": "Keeps replies small.",
        },
    )
    await accept(async_session, rule.id)
    copy = await _seed(
        async_session,
        repo.id,
        {
            "id": "copy",
            **_THIN,
            "files": ["src/search.py", "tests/test_search.py"],
        },
    )
    files_before = rule.affected_files_json

    counts = await apply_retention(async_session, repo.id)

    assert counts == {"restates": 1}
    assert copy.status == "dismissed"
    meta = await async_session.get(DecisionCandidateMeta, copy.id)
    assert rule.id[:8] in meta.dismissed_reason
    assert (rule.status, rule.affected_files_json) == ("active", files_before)


async def test_two_mined_restatements_fold_into_the_fuller_one(async_session):
    repo = await insert_repo(async_session)
    full = await _seed(
        async_session,
        repo.id,
        {
            "id": "full",
            "title": "Cap search lines per file",
            "decision": _RULE,
            "rationale": "Keeps replies small.",
        },
    )
    thin = await _seed(
        async_session,
        repo.id,
        {
            "id": "thin",
            **_THIN,
            "files": ["src/render.py"],
            "commits": [_COMMIT, "fedcba9876543"],
        },
    )
    thin_id = thin.id

    counts = await apply_retention(async_session, repo.id)

    assert counts == {"folded": 1}
    assert await async_session.get(DecisionRecord, thin_id) is None
    assert await resolve_decision_id(async_session, thin_id) == full.id
    assert set(json.loads(full.affected_files_json)) == {"src/search.py", "src/render.py"}
    assert "fedcba9876543" in json.loads(full.evidence_commits_json)


async def test_a_restatement_that_says_why_is_kept(async_session):
    repo = await insert_repo(async_session)
    await _seed(
        async_session,
        repo.id,
        {"id": "full", "title": "Cap search lines per file", "decision": _RULE, "rationale": "r"},
    )
    await _seed(
        async_session,
        repo.id,
        {
            "id": "own",
            "title": "Bound search output per file",
            "decision": _RESTATED,
            "rationale": "Monorepo queries ran past 400 lines.",
        },
    )

    assert await apply_retention(async_session, repo.id) == {}


async def test_a_chain_of_restatements_settles_in_one_run(async_session):
    repo = await insert_repo(async_session)
    keep = await _seed(
        async_session,
        repo.id,
        {"id": "a", "title": "Cap search lines per file", "decision": _RULE, "rationale": "r"},
    )
    await _seed(
        async_session,
        repo.id,
        {
            "id": "b",
            **_THIN,
            "commits": [_COMMIT, "fedcba9876543"],
        },
    )
    await _seed(
        async_session,
        repo.id,
        {
            "id": "c",
            **_THIN,
            "commits": ["fedcba9876543"],
        },
    )

    assert await apply_retention(async_session, repo.id) == {"folded": 1, "title_echo": 1}
    assert await apply_retention(async_session, repo.id) == {}
    assert "fedcba9876543" in json.loads(keep.evidence_commits_json)


async def test_a_record_with_adr_evidence_is_left(async_session):
    from repowise.core.persistence.models import DecisionEvidence

    repo = await insert_repo(async_session)
    rec = await _seed(async_session, repo.id, {"id": "adr", **_ECHO})
    async_session.add(
        DecisionEvidence(decision_id=rec.id, source="adr", source_rank=7, evidence_file="adr/1.md")
    )
    await async_session.flush()

    assert await apply_retention(async_session, repo.id) == {}
    assert rec.status == "proposed"


async def test_a_record_something_points_at_is_left(async_session):
    repo = await insert_repo(async_session)
    rec = await _seed(async_session, repo.id, {"id": "succ", **_ECHO})
    await _seed(
        async_session,
        repo.id,
        {"id": "old", "title": "Old rule", "status": "superseded", "rationale": "r"},
    )
    old = await async_session.get(DecisionRecord, "old".ljust(32, "0"))
    old.superseded_by = rec.id
    await async_session.flush()

    assert await apply_retention(async_session, repo.id) == {}
    assert rec.status == "proposed"


async def test_same_commit_alone_is_not_a_restatement(async_session):
    """One PR body states several decisions; both keep their own record."""
    repo = await insert_repo(async_session)
    await _seed(
        async_session,
        repo.id,
        {"id": "one", "title": "Default the feed to recency", "decision": _RULE, "rationale": "r"},
    )
    await _seed(
        async_session,
        repo.id,
        {
            "id": "two",
            "title": "Filter by kind on the server",
            "decision": "kind joins sort as a server-side filter, so band filters narrow "
            "the whole repository.",
            "rationale": "r",
        },
    )

    assert await apply_retention(async_session, repo.id) == {}


async def test_a_retired_record_is_not_proposed_again_by_a_re_mine(async_session):
    repo = await insert_repo(async_session)
    mined = {
        "title": "Split guard helpers",
        "decision": "split the guard helpers",
        "source": "pr",
        "status": "proposed",
        "evidence_commits": [_COMMIT],
        "affected_files": ["src/guard.py"],
        "confidence": 0.5,
    }
    (rec_id,) = await bulk_upsert_decisions(async_session, repo.id, [mined])
    assert (await apply_retention(async_session, repo.id)) == {"title_echo": 1}

    await bulk_upsert_decisions(async_session, repo.id, [mined])

    rec = await async_session.get(DecisionRecord, rec_id)
    assert rec.status == "dismissed"
    assert await apply_retention(async_session, repo.id) == {}


async def test_a_failure_rolls_back_the_folds_and_their_vector_notes(async_session, monkeypatch):
    import repowise.core.persistence.decision_retention as retention
    from repowise.core.persistence.crud.decision_repairs import _DELETED_DECISIONS_KEY

    repo = await insert_repo(async_session)
    await _seed(
        async_session,
        repo.id,
        {"id": "full", "title": "Cap search lines per file", "decision": _RULE, "rationale": "r"},
    )
    thin = await _seed(
        async_session,
        repo.id,
        {"id": "thin", **_THIN},
    )
    await _seed(async_session, repo.id, {"id": "echo", **_ECHO})
    thin_id = thin.id

    async def boom(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(retention, "_retire", boom)
    with pytest.raises(RuntimeError, match="boom"):
        await apply_retention(async_session, repo.id)

    assert await async_session.get(DecisionRecord, thin_id) is not None
    assert thin_id not in async_session.info.get(_DELETED_DECISIONS_KEY, set())


async def test_twin_echoes_are_both_retired_not_folded(async_session):
    """A record about to be retired keeps nothing, so nothing folds into it."""
    repo = await insert_repo(async_session)
    one = await _seed(async_session, repo.id, {"id": "one", **_THIN})
    two = await _seed(
        async_session, repo.id, {"id": "two", **_THIN, "title": "Cap search lines per file"}
    )

    assert await apply_retention(async_session, repo.id) == {"title_echo": 2}
    assert (one.status, two.status) == ("dismissed", "dismissed")
