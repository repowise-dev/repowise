"""REPOWISE_EXTERNAL_INDEXER: another process indexes, so the server starts no job.

Reads and triage writes keep working.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from repowise.core.persistence.models import GenerationJob, Repository, WebhookEvent
from repowise.server.scheduler import setup_scheduler
from tests.unit.server.conftest import create_test_repo
from tests.unit.server.test_dead_code import _insert_dead_code


@pytest.fixture
def external(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REPOWISE_EXTERNAL_INDEXER", "1")


async def _job_count(session_factory) -> int:
    async with session_factory() as session:
        return (await session.execute(select(func.count(GenerationJob.id)))).scalar_one()


def test_scheduler_polls_only_without_the_setting(
    session_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert setup_scheduler(session_factory).get_job("polling_fallback") is not None

    monkeypatch.setenv("REPOWISE_EXTERNAL_INDEXER", "true")
    scheduler = setup_scheduler(session_factory)
    assert scheduler.get_job("polling_fallback") is None
    assert scheduler.get_job("staleness_check") is not None  # reports only, starts nothing


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("sync", None),
        ("full-resync", None),
        ("index", None),
        ("dead-code/analyze", None),
        ("generate", {"selection": {"kind": "all"}}),
    ],
)
async def test_job_routes_answer_409(
    client: AsyncClient, session_factory, external: None, path: str, body: dict | None
) -> None:
    repo = await create_test_repo(client)
    with patch("repowise.server.routers.repos.execute_job", new_callable=AsyncMock) as run:
        resp = await client.post(f"/api/repos/{repo['id']}/{path}", json=body)

    assert resp.status_code == 409
    assert "REPOWISE_EXTERNAL_INDEXER" in resp.json()["detail"]
    run.assert_not_called()
    assert await _job_count(session_factory) == 0


@pytest.mark.asyncio
async def test_registering_a_repository_starts_no_index(client: AsyncClient, external: None) -> None:
    repo_dir = Path(tempfile.mkdtemp()) / "repo"
    (repo_dir / ".git").mkdir(parents=True)
    with patch("repowise.server.routers.repos.execute_job", new_callable=AsyncMock) as run:
        resp = await client.post(
            "/api/repos", json={"index": True, "name": "repo", "local_path": str(repo_dir)}
        )

    assert resp.status_code == 201
    assert resp.json()["initial_job_id"] is None
    run.assert_not_called()


@pytest.mark.asyncio
async def test_push_webhook_is_stored_and_starts_no_job(
    client: AsyncClient, session_factory, external: None
) -> None:
    async with session_factory() as session:
        session.add(
            Repository(
                name="r",
                url="https://example.com/r",
                local_path="/tmp/r",
                default_branch="main",
            )
        )
        await session.commit()
    payload = {
        "ref": "refs/heads/main",
        "before": "a",
        "after": "b",
        "project": {"web_url": "https://example.com/r"},
    }
    with patch("repowise.server.routers.webhooks._launch_webhook_job") as launch:
        resp = await client.post(
            "/api/webhooks/gitlab",
            content=json.dumps(payload),
            headers={"X-Gitlab-Event": "Push Hook", "Content-Type": "application/json"},
        )

    assert resp.status_code == 200
    launch.assert_not_called()
    assert await _job_count(session_factory) == 0
    async with session_factory() as session:
        assert (await session.execute(select(func.count(WebhookEvent.id)))).scalar_one() == 1


@pytest.mark.asyncio
async def test_reads_and_triage_writes_still_work(client: AsyncClient, app, external: None) -> None:
    repo = await create_test_repo(client)
    finding_id = await _insert_dead_code(app.state.session_factory, repo["id"])

    assert (await client.get(f"/api/repos/{repo['id']}")).status_code == 200
    resp = await client.patch(f"/api/dead-code/{finding_id}", json={"status": "acknowledged"})
    assert resp.status_code == 200
    assert resp.json()["status"] == "acknowledged"


@pytest.mark.parametrize(
    ("value", "expected"), [("", False), ("0", False), ("yes", True), ("ture", True)]
)
def test_an_unreadable_value_fails_closed(monkeypatch, value: str, expected: bool) -> None:
    """A mistyped switch starts no index jobs rather than a second writer."""
    from repowise.server.scheduler import external_indexer

    monkeypatch.setenv("REPOWISE_EXTERNAL_INDEXER", value)
    assert external_indexer() is expected
