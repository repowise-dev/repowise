"""``GET /api/workspace/run-view`` and ``GET /api/repos/{repo_id}/run-view``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from repowise.core.persistence import crud
from repowise.core.workspace.contracts import ContractStore, save_contract_store
from repowise.core.workspace.run_view import RUN_VIEW_VERSION, member, save_run_view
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

    # The marks that ``visible_run_view`` reads are in the file only.
    evidence = [{**e, "says_own": "db runs"} for e in EVIDENCE]
    node = {**VIEW["nodes"][0], "named_by": [], "provides_own": {}, "evidence": evidence}
    save_run_view({**VIEW, "nodes": [node]}, tmp_path / ".repowise-workspace")
    assert (await _get(app, "/api/workspace/run-view")).json() == stored.json()


@pytest.mark.asyncio
async def test_repo_view(app: FastAPI, session_factory: Any, tmp_path: Path) -> None:
    app.include_router(run_view.router)
    async with session_factory() as session:
        repo = await crud.upsert_repository(session, name="shop", local_path=str(tmp_path))
        await session.commit()
        path = f"/api/repos/{repo.id}/run-view"
    config = tmp_path / ".repowise" / "config.yaml"
    config.parent.mkdir(exist_ok=True)
    off = ("contracts: {in_repo: false}", "`contracts.in_repo` is off")
    for written, said in (
        off,
        ("contracts: {in_repo: true}", "no run view yet. Run `repowise update`"),
        ("contracts: {in_repo: perhaps}", "must be true or false"),
        ("contracts: [", "config.yaml"),
    ):
        config.write_text(written, encoding="utf-8")
        assert said in (await _get(app, path)).json()["reason"]
    # A config that does not parse says nothing about the setting, so the view stays.
    save_run_view(VIEW, tmp_path / ".repowise")
    assert (await _get(app, path)).json() == {"available": True, **VIEW}
    config.unlink()
    config.mkdir()
    assert (await _get(app, path)).json() == {"available": True, **VIEW}
    config.rmdir()
    # No update refreshes the stored view once the setting is off.
    config.write_text(off[0], encoding="utf-8")
    assert off[1] in (await _get(app, path)).json()["reason"]
    assert (await _get(app, "/api/repos/none/run-view")).status_code == 404


@pytest.mark.asyncio
async def test_a_member_gets_its_part_of_the_workspace(
    app: FastAPI, session_factory: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app.include_router(run_view.router)
    mono = tmp_path / "mono"
    config = mono / ".repowise" / "config.yaml"
    config.parent.mkdir(parents=True)
    async with session_factory() as session:
        repo = await crud.upsert_repository(session, name="mono", local_path=str(mono))
        await session.commit()
        path = f"/api/repos/{repo.id}/run-view"
    (tmp_path / ".repowise-workspace.yaml").write_text(
        "version: 1\nrepos:\n  - {path: mono, alias: mono}\n  - {path: zz, alias: zz-hidden}\n"
    )
    # Left from before it was a member: no update refreshes it.
    save_run_view(VIEW, mono / ".repowise")
    assert "repowise update --workspace" in (await _get(app, path)).json()["reason"]

    def workload(repo: str, name: str) -> dict[str, Any]:
        at = {"file": "compose.yml", "repo": repo, "code_repo": "mono", "folder": "api"}
        return {"name": name, "source": "compose", **at}

    names = {
        "repos": ["mono", "zz-hidden"],
        "workloads": [workload("mono", "api"), workload("zz-hidden", "zz-api")],
    }
    save_contract_store(ContractStore(service_names=names), tmp_path)
    got = await _get(app, path)
    assert [n["name"] for n in got.json()["nodes"]] == ["api"]
    assert got.json()["repos"] == ["mono"]
    assert "zz" not in got.text

    # An older version stored less, and a build that fails is no missing view.
    save_contract_store(ContractStore(service_names=names, version=20), tmp_path)
    assert "repowise update --workspace" in (await _get(app, path)).json()["reason"]
    save_contract_store(ContractStore(service_names=names), tmp_path)
    with monkeypatch.context() as broken:
        broken.setattr(member, "build_run_view", lambda *_: 1 / 0)
        assert "could not be built" in (await _get(app, path)).json()["reason"]
    assert (await _get(app, path)).json()["available"] is True

    # Read at every request, also when the view is kept in memory.
    config.write_text("contracts: {in_repo: false}", encoding="utf-8")
    assert "`contracts.in_repo` is off" in (await _get(app, path)).json()["reason"]
    config.write_text("contracts: {in_repo: true}", encoding="utf-8")
    assert (await _get(app, path)).json() == {"available": True, **VIEW}

    # A workspace file that cannot be read turns nothing on.
    (tmp_path / ".repowise-workspace.yaml").write_text("repos: [{path: mono}]")
    assert (await _get(app, path)).json() == {"available": True, **VIEW}
    for written in ("contracts: {in_repo: false}", ""):
        config.write_text(written, encoding="utf-8")
        assert (await _get(app, path)).json()["available"] is False
