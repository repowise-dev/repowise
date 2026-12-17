"""A running server serves cross-repo files rewritten on disk, as a worker in
another container does, only while the workspace lists the members it loaded."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from repowise.core.workspace.config import WORKSPACE_DATA_DIR, RepoEntry, WorkspaceConfig
from repowise.core.workspace.registry import RepoRegistry
from repowise.server.mcp_server import _enrichment
from repowise.server.mcp_server._enrichment import CrossRepoEnricher
from repowise.server.routers import workspace


def _write_edges(ws_root: Path, *pairs: tuple[str, str]) -> None:
    """Co-change pairs, with a summary for each repository they name, as a
    workspace update writes them."""
    path = ws_root / WORKSPACE_DATA_DIR / "cross_repo_edges.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    co_changes = [
        {
            "source_repo": source,
            "source_file": "a.py",
            "target_repo": target,
            "target_file": "b.py",
            "strength": 0.5,
            "frequency": 3,
        }
        for source, target in pairs
    ]
    summaries = {repo: {} for pair in pairs for repo in pair}
    payload = {"version": 2, "co_changes": co_changes, "repo_summaries": summaries}
    path.write_text(json.dumps(payload), encoding="utf-8")


def _serve(ws_root: Path) -> FastAPI:
    """A server started over *ws_root*, as ``attach_workspace`` wires one."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield

    app = FastAPI(lifespan=lifespan)
    ws_config = WorkspaceConfig.load(ws_root)
    app.state.workspace_config = ws_config
    app.state.workspace_root = str(ws_root)
    app.state.repo_registry = RepoRegistry(workspace_root=ws_root, ws_config=ws_config)
    app.state.cross_repo_enricher = CrossRepoEnricher.for_workspace(ws_root)
    app.include_router(workspace.router)
    return app


async def _co_change_repos(app: FastAPI) -> list[tuple[str, str]]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/workspace/co-changes")
    assert resp.status_code == 200
    return [(row["source_repo"], row["target_repo"]) for row in resp.json()["co_changes"]]


@pytest.fixture
def ws_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # Every request looks at the disk, rather than once per window.
    monkeypatch.setattr(_enrichment, "_DISK_CHECK_SECONDS", 0.0)
    WorkspaceConfig(
        repos=[RepoEntry(path="api", alias="api"), RepoEntry(path="web", alias="web")]
    ).save(tmp_path)
    _write_edges(tmp_path, ("api", "web"))
    return tmp_path


async def test_rewritten_files_are_served_without_a_restart(ws_root: Path) -> None:
    app = _serve(ws_root)
    assert await _co_change_repos(app) == [("api", "web")]

    _write_edges(ws_root, ("web", "api"), ("api", "web"))

    assert len(await _co_change_repos(app)) == 2


async def test_a_member_added_before_the_restart_keeps_the_old_map(ws_root: Path) -> None:
    app = _serve(ws_root)
    config = WorkspaceConfig.load(ws_root)
    config.repos.append(RepoEntry(path="billing", alias="billing"))
    config.save(ws_root)

    _write_edges(ws_root, ("api", "billing"))

    assert await _co_change_repos(app) == [("api", "web")]


async def test_files_naming_an_unloaded_member_keep_the_old_map(ws_root: Path) -> None:
    """The workspace file lists the loaded members again, but the files were
    rebuilt while it listed one more."""
    app = _serve(ws_root)

    _write_edges(ws_root, ("api", "billing"))

    assert await _co_change_repos(app) == [("api", "web")]


async def test_contracts_naming_an_unloaded_member_keep_the_old_map(ws_root: Path) -> None:
    app = _serve(ws_root)
    contracts = {"contracts": [{"repo": "billing", "contract_id": "http::GET::/pay"}]}
    (ws_root / WORKSPACE_DATA_DIR / "contracts.json").write_text(
        json.dumps(contracts), encoding="utf-8"
    )
    _write_edges(ws_root, ("web", "api"), ("api", "web"))

    assert await _co_change_repos(app) == [("api", "web")]
    assert app.state.cross_repo_enricher.contracts == []


async def test_an_artifact_of_the_wrong_shape_keeps_the_old_map(ws_root: Path) -> None:
    app = _serve(ws_root)
    (ws_root / WORKSPACE_DATA_DIR / "contracts.json").write_text("[]", encoding="utf-8")
    _write_edges(ws_root, ("web", "api"), ("api", "web"))

    assert await _co_change_repos(app) == [("api", "web")]
    assert await _co_change_repos(app) == [("api", "web")]


async def test_unchanged_files_are_not_reread(ws_root: Path, monkeypatch) -> None:
    enricher = CrossRepoEnricher.for_workspace(ws_root)
    registry = RepoRegistry(workspace_root=ws_root, ws_config=WorkspaceConfig.load(ws_root))
    monkeypatch.setattr(enricher, "read_again", lambda: pytest.fail("reread unchanged files"))

    await _enrichment.reload_if_changed(enricher, registry)


async def test_a_workspace_file_that_cannot_be_read_reloads_nothing(ws_root: Path) -> None:
    app = _serve(ws_root)
    (ws_root / ".repowise-workspace.yaml").write_text("repos: [", encoding="utf-8")

    _write_edges(ws_root, ("web", "api"))

    assert await _co_change_repos(app) == [("api", "web")]
