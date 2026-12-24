"""``GET /api/workspace/run-view`` and ``GET /api/repos/{repo_id}/run-view``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from repowise.core.persistence import crud
from repowise.core.workspace.run_view import RUN_VIEW_VERSION, save_run_view
from repowise.server.routers import run_view

EVIDENCE = [{"repo": None, "file": "compose.yml", "line": None, "says": "db runs postgres"}]
VIEW: dict[str, Any] = {
    "version": RUN_VIEW_VERSION,
    "generated_at": "2026-01-01T00:00:00+00:00",
    "repos": ["shop"],
    "services_first": {"show": False, "why": "", "running": 0, "connections": 0},
    "nodes": [
        {
            "id": "store:1",
            "kind": "store",
            "name": "db",
            "repo": None,
            "repos": ["shop"],
            "service_id": None,
            "path": None,
            "basis": "deploy_file",
            "detail": {"product": "postgres"},
            "libraries": [],
            "evidence": EVIDENCE,
            "evidence_total": 1,
            "root_file": True,
        }
    ],
    "edges": [],
    "notes": [],
}


async def _get(app: FastAPI, path: str) -> Any:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        return await c.get(path)


@pytest.mark.asyncio
async def test_workspace_view(tmp_path: Path) -> None:
    app = FastAPI()
    app.include_router(run_view.router)
    assert (await _get(app, "/api/workspace/run-view")).status_code == 404

    app.state.workspace_root = str(tmp_path)
    missing = await _get(app, "/api/workspace/run-view")
    assert missing.status_code == 200
    assert missing.json()["available"] is False
    assert "repowise update --workspace" in missing.json()["reason"]

    # An update that another process ran shows without a restart.
    (tmp_path / ".repowise-workspace").mkdir()
    save_run_view(VIEW, tmp_path / ".repowise-workspace")
    stored = await _get(app, "/api/workspace/run-view")
    # As stored: a key that was left out, like ``unread``, is not sent as null.
    assert stored.json() == {"available": True, **VIEW}


@pytest.mark.asyncio
async def test_repo_view(app: FastAPI, session_factory: Any, tmp_path: Path) -> None:
    app.include_router(run_view.router)
    async with session_factory() as session:
        repo = await crud.upsert_repository(session, name="shop", local_path=str(tmp_path))
        await session.commit()
        path = f"/api/repos/{repo.id}/run-view"
    assert "Run `repowise update`" in (await _get(app, path)).json()["reason"]
    (tmp_path / ".repowise").mkdir(exist_ok=True)
    save_run_view(VIEW, tmp_path / ".repowise")
    assert (await _get(app, path)).json() == {"available": True, **VIEW}
    assert (await _get(app, "/api/repos/none/run-view")).status_code == 404

    # A stored view stays hidden while the setting is off, and in a workspace that covers it.
    config = tmp_path / ".repowise" / "config.yaml"
    config.write_text("contracts:\n  in_repo: false\n")
    off = (await _get(app, path)).json()
    assert off["available"] is False
    assert "`contracts.in_repo` is off" in off["reason"]
    config.write_text("")
    members = tmp_path / ".repowise-workspace.yaml"
    members.write_text("version: 1\nrepos:\n  - {path: ., alias: shop}\n")
    assert (await _get(app, path)).json()["available"] is False
    config.write_text("contracts:\n  in_repo: true\n")
    assert (await _get(app, path)).json()["available"] is True
