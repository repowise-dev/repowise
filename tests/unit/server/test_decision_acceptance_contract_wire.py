"""The acceptance contract's reads of a record, pinned at the server.

The reason falls back from ``rationale`` to ``context`` and never to
``decision``, and an agreement naming no file governs the repository.
"""

from __future__ import annotations

import json

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from repowise.core.analysis.decisions.lifecycle import NO_DECISION_BLOCKER, NO_SCOPE_BLOCKER
from repowise.core.persistence import crud
from repowise.core.persistence.crud.authority import candidate_review_signals
from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import DecisionAcceptance
from repowise.server import auth, deps
from tests.unit.server.conftest import create_test_repo


async def _create(client: AsyncClient, repo_id: str, **body) -> dict:
    res = await client.post(f"/api/repos/{repo_id}/decisions", json=body)
    assert res.status_code == 201, res.text
    return res.json()


@pytest.mark.asyncio
async def test_reason_falls_back_to_context_and_never_to_decision(
    client: AsyncClient,
) -> None:
    repo = await create_test_repo(client)
    from_context = await _create(
        client,
        repo["id"],
        title="Context gives the why",
        context="the cache thrashed",
        decision="use an LRU",
        rationale="",
        affected_files=["src/cache.py"],
    )
    from_decision = await _create(
        client,
        repo["id"],
        title="Only the what is stated",
        context="",
        # Not the first record's text: the same decision and files fold onto it.
        decision="use an LFU",
        rationale="",
        affected_files=["src/cache.py"],
    )
    assert from_context["status"] == "active"
    assert from_decision["status"] == "proposed"


@pytest.mark.asyncio
async def test_a_file_less_agreement_governs_the_repository(
    client: AsyncClient, app
) -> None:
    repo = await create_test_repo(client)
    agreement = await _create(
        client,
        repo["id"],
        title="Commit on feature branches",
        kind="agreement",
        decision="commit on feature branches",
        rationale="main is protected",
    )
    architectural = await _create(
        client,
        repo["id"],
        title="No scope named",
        decision="d",
        rationale="because",
    )
    assert agreement["status"] == "active"
    assert agreement["currency"] == "active"
    assert architectural["status"] == "proposed"
    assert architectural["blockers"] == [NO_SCOPE_BLOCKER]
    assert agreement["blockers"] is None

    async with get_session(app.state.session_factory) as session:
        row = (
            await session.execute(
                select(DecisionAcceptance).where(
                    DecisionAcceptance.decision_id == agreement["id"]
                )
            )
        ).scalar_one()
    assert json.loads(row.scope_json) == ["<repository>"]

    res = await client.get(f"/api/repos/{repo['id']}/decisions/lane-counts")
    assert res.status_code == 200, res.text
    counts = res.json()
    assert (counts["active"], counts["candidates"], counts["uncheckable"]) == (1, 1, 0)


@pytest.mark.asyncio
async def test_blank_files_fall_through_to_modules(client: AsyncClient) -> None:
    repo = await create_test_repo(client)
    rec = await _create(
        client,
        repo["id"],
        title="Blank file, real module",
        decision="d",
        rationale="why",
        affected_files=["   "],
        affected_modules=["pkg/core"],
    )
    assert rec["status"] == "active"
    assert rec["currency"] == "active"


@pytest.mark.asyncio
async def test_a_typed_record_with_no_decision_text_says_why_it_stayed_a_candidate(
    client: AsyncClient,
) -> None:
    repo = await create_test_repo(client)
    rec = await _create(
        client,
        repo["id"],
        title="Title only",
        rationale="why",
        affected_files=["src/a.py"],
    )
    assert rec["status"] == "proposed"
    assert rec["currency"] is None
    assert rec["blockers"] == [NO_DECISION_BLOCKER]


@pytest.mark.asyncio
async def test_blockers_and_review_signals_over_extracted_records(
    client: AsyncClient, app
) -> None:
    repo = await create_test_repo(client)
    async with get_session(app.state.session_factory) as session:
        mined = await crud.upsert_decision(
            session,
            repository_id=repo["id"],
            title="Mined with evidence",
            context="",
            decision="d",
            rationale="",
            source="inline_marker",
            affected_files=["src/a.py"],
            evidence_commits=["abc123"],
        )
        bare = await crud.upsert_decision(
            session,
            repository_id=repo["id"],
            title="Mined with nothing",
            decision="d2",
            source="inline_marker",
        )
        agreement = await crud.upsert_decision(
            session,
            repository_id=repo["id"],
            title="Mined agreement",
            decision="commit on feature branches",
            kind="agreement",
            rationale="r",
            source="inline_marker",
            evidence_file="AGENTS.md",
        )
        assert crud.record_blockers(mined) == [
            "no rationale or explicit constraint reason"
        ]
        assert candidate_review_signals(mined) == (0.0, False)
        assert crud.record_blockers(bare) == [
            "no rationale or explicit constraint reason",
            "no scope: name the files or modules it governs",
            "no evidence reference",
        ]
        assert candidate_review_signals(bare) == (0.0, True)
        assert crud.record_blockers(agreement) == []
        assert candidate_review_signals(agreement) == (1.0, False)
        assert crud.names_a_scope(agreement) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("credential,signer", [
    ("local", "web"),
    ("token", "token:reviewer"),
    ("shared", "shared-key"),
])
async def test_rest_acceptance_records_the_authenticated_signer(
    client: AsyncClient, app, tmp_path, monkeypatch, credential: str, signer: str
) -> None:
    monkeypatch.setattr(deps, "_API_KEY", None)
    tokens = tmp_path / "tokens.yaml"
    monkeypatch.setenv(auth.TOKENS_FILE_ENV, str(tokens))
    repo = await create_test_repo(client)
    async with get_session(app.state.session_factory) as session:
        candidate = await crud.upsert_decision(
            session, repository_id=repo["id"], title="Candidate",
            decision="use a queue", rationale="avoid blocking",
            affected_files=["src/queue.py"], source="cli",
        )
        candidate_id = candidate.id

    if credential == "token":
        tokens.write_text(json.dumps({"tokens": [{
            "id": "reviewer", "sha256": auth.hash_token("test-token"),
            "repos": [repo["id"]],
        }]}), encoding="utf-8")
        client.headers["Authorization"] = "Bearer test-token"
    elif credential == "shared":
        monkeypatch.setattr(deps, "_API_KEY", "test-shared-key")
        client.headers["Authorization"] = "Bearer test-shared-key"

    base = f"/api/repos/{repo['id']}/decisions"
    created = await client.post(base, json={
        "title": "Another decision", "decision": "use a cache",
        "rationale": "avoid repeated work", "affected_files": ["src/cache.py"],
    })
    assert created.status_code == 201, created.text
    assert created.json()["accepter"] == signer
    url = f"{base}/{candidate_id}"
    confirmed = await client.patch(url, json={"status": "active"})
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["accepter"] == signer
    for action in ("reaffirm", "pin", "unpin"):
        response = await client.post(f"{url}/{action}")
        assert response.status_code == 200, response.text

    async with get_session(app.state.session_factory) as session:
        rows = (await session.execute(
            select(DecisionAcceptance)
            .where(DecisionAcceptance.decision_id == candidate_id)
            .order_by(DecisionAcceptance.seq)
        )).scalars().all()
    assert [(row.action, row.accepter, row.accepter_kind) for row in rows] == [
        (action, signer, "person") for action in ("accepted", "reaffirmed", "pinned", "unpinned")
    ]
