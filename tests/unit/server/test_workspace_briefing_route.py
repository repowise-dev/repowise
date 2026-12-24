"""GET /api/workspace/briefing: the core briefing, typed, and its refusals."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from repowise.core.workspace.config import RepoEntry, WorkspaceConfig
from repowise.server.routers import workspace


def _client(root: Path | None) -> AsyncClient:
    app = FastAPI()
    app.state.workspace_config = (
        WorkspaceConfig(repos=[RepoEntry(path="web", alias="web")]) if root else None
    )
    app.state.cross_repo_enricher = None
    app.state.workspace_root = str(root) if root else None
    app.include_router(workspace.router)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_it_serves_the_facts_of_a_workspace_never_indexed(tmp_path):
    async with _client(tmp_path) as client:
        got = await client.get("/api/workspace/briefing", params={"window": "30d"})
    assert got.status_code == 200
    body = got.json()
    assert body["window"] == {
        "kind": "30d",
        "since": None,
        "until": None,
        "cursor": None,
        "history_reset": False,
    }
    assert body["unread"] == ["web"] and body["repos"] == [] and body["links"] == []
    assert body["prose_status"] == "none" and body["overview"] is None and body["changed"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "params",
    [
        {"window": "1y"},
        {"window": "since"},
        {"window": "since", "since": "x"},
        {"since": "2026-01-02T12:00:00Z"},
        {"window": "since", "since": "2026-01-02T12:00:00Z", "after": "x"},
    ],
)
async def test_it_refuses_a_window_it_cannot_read(tmp_path, params):
    async with _client(tmp_path) as client:
        assert (await client.get("/api/workspace/briefing", params=params)).status_code == 422


@pytest.mark.asyncio
async def test_it_is_not_found_outside_a_workspace():
    async with _client(None) as client:
        assert (await client.get("/api/workspace/briefing")).status_code == 404
