"""Tests for the MCP tool-surface REST endpoints."""

from __future__ import annotations

import pytest
from starlette.requests import Request

from repowise.core.paste import paste_word
from repowise.server.mcp_server._tool_selection import (
    describe_tool_surface,
    set_tool_override,
)


def test_describe_tool_surface_single_repo(tmp_path, monkeypatch):
    from repowise.server.mcp_server import _tool_selection

    monkeypatch.setattr(_tool_selection, "_is_workspace", lambda _path: False)
    (tmp_path / ".repowise").mkdir()
    surface = describe_tool_surface(str(tmp_path))

    assert surface["is_workspace"] is False
    assert surface["override"] is None
    names = {t["name"] for t in surface["tools"]}
    # Core tools present and enabled; workspace-only present but disabled.
    assert {"get_answer", "get_context", "get_blast_radius"} <= names
    by_name = {t["name"]: t for t in surface["tools"]}
    assert by_name["get_answer"]["enabled"] is True
    assert by_name["get_answer"]["tier"] == "canonical"
    assert by_name["get_answer"]["artifact_type"] == "answer"
    assert by_name["get_answer"]["presentation"] == "answer"
    assert by_name["get_answer"]["safety"] == "read_only"
    assert by_name["get_risk"]["evidence_basis"] == "measured"
    assert by_name["list_repos"]["tier"] == "utility"
    assert by_name["list_repos"]["eligible"] is False
    assert by_name["list_repos"]["enabled"] is False
    assert by_name["get_blast_radius"]["requires_workspace"] is True
    assert by_name["get_blast_radius"]["enabled"] is False
    # Opt-in tools registered but off by default.
    assert by_name["get_execution_flows"]["default"] is False
    assert by_name["get_execution_flows"]["enabled"] is False
    # Every tool carries a one-line description.
    assert all(t["description"] for t in surface["tools"])


def test_set_tool_override_opt_in_and_clear(tmp_path):
    (tmp_path / ".repowise").mkdir()

    set_tool_override(str(tmp_path), ["+get_execution_flows"])
    surface = describe_tool_surface(str(tmp_path))
    by_name = {t["name"]: t for t in surface["tools"]}
    assert by_name["get_execution_flows"]["enabled"] is True
    assert surface["override"] == ["+get_execution_flows"]

    # Clearing removes the override and the mcp block entirely.
    set_tool_override(str(tmp_path), None)
    from repowise.core.repo_config import load_repo_config

    assert "mcp" not in load_repo_config(str(tmp_path))
    assert describe_tool_surface(str(tmp_path))["override"] is None


def test_set_tool_override_preserves_other_config(tmp_path):
    rw = tmp_path / ".repowise"
    rw.mkdir()
    (rw / "config.yaml").write_text("provider: openai\nmodel: gpt-5\n", encoding="utf-8")

    set_tool_override(str(tmp_path), ["+get_dependency_path"])

    from repowise.core.repo_config import load_repo_config

    cfg = load_repo_config(str(tmp_path))
    assert cfg["provider"] == "openai"
    assert cfg["model"] == "gpt-5"
    assert cfg["mcp"]["tools"] == ["+get_dependency_path"]


@pytest.mark.asyncio
async def test_router_get_and_patch(tmp_path, monkeypatch):
    """The REST endpoints resolve a repo path, read, and persist the surface."""
    from repowise.server.routers import mcp as mcp_router

    (tmp_path / ".repowise").mkdir()

    async def fake_repo_path(_request, repo_id):
        return str(tmp_path) if repo_id == "r1" else None

    monkeypatch.setattr(mcp_router, "_repo_path_for", fake_repo_path)

    got = await mcp_router.get_tool_surface(request=None, repo_id="r1")
    assert got.repo_id == "r1"
    assert any(t.name == "get_answer" and t.enabled for t in got.tools)
    answer = next(t for t in got.tools if t.name == "get_answer")
    assert answer.artifact_type == "answer"
    assert answer.presentation == "answer"
    assert answer.safety == "read_only"

    from repowise.server.schemas import UpdateMcpToolsRequest

    updated = await mcp_router.update_tool_surface(
        body=UpdateMcpToolsRequest(repo_id="r1", tools=["+get_dependency_path"]),
        request=Request({"type": "http"}),
    )
    assert any(t.name == "get_dependency_path" and t.enabled for t in updated.tools)


@pytest.mark.asyncio
@pytest.mark.parametrize("tools", ["get_anwser", ["core", "+no_such_tool"], ["get_answer", "x" * 500]])
async def test_router_patch_saves_known_tool_names_only(tmp_path, monkeypatch, tools):
    from fastapi import HTTPException

    from repowise.server.routers import mcp as mcp_router
    from repowise.server.schemas import UpdateMcpToolsRequest

    (tmp_path / ".repowise").mkdir()
    set_tool_override(str(tmp_path), ["core"])

    async def fake_repo_path(_request, _repo_id):
        return str(tmp_path)

    monkeypatch.setattr(mcp_router, "_repo_path_for", fake_repo_path)

    with pytest.raises(HTTPException) as exc:
        await mcp_router.update_tool_surface(
            body=UpdateMcpToolsRequest(repo_id="r1", tools=tools),
            request=Request({"type": "http"}),
        )
    assert exc.value.status_code == 400
    assert "unknown tool" in exc.value.detail
    assert describe_tool_surface(str(tmp_path))["override"] == ["core"]


@pytest.mark.asyncio
async def test_router_patch_routes_body_repo_id_to_workspace_database(tmp_path, session_factory):
    """A body-only repo ID must select that repo's workspace database."""
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.pool import StaticPool

    from repowise.core.persistence import crud
    from repowise.core.persistence.database import get_session, init_db
    from repowise.server.deps import verify_api_key
    from repowise.server.routers import mcp as mcp_router

    repo_id = "workspace-repo"
    repo_path = tmp_path / repo_id
    (repo_path / ".repowise").mkdir(parents=True)

    workspace_engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    await init_db(workspace_engine)
    workspace_factory = async_sessionmaker(
        workspace_engine, expire_on_commit=False, class_=AsyncSession
    )
    async with get_session(workspace_factory) as workspace_session:
        await crud.upsert_repository(
            workspace_session,
            repo_id=repo_id,
            name="workspace-repo",
            local_path=str(repo_path),
        )

    app = FastAPI()
    app.state.session_factory = session_factory
    app.state.workspace_sessions = {repo_id: workspace_factory}
    app.dependency_overrides[verify_api_key] = lambda: None
    app.include_router(mcp_router.router)

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.patch(
                "/api/mcp/tools",
                json={"repo_id": repo_id, "tools": ["+get_dependency_path"]},
            )

        assert response.status_code == 200
        assert response.json()["repo_id"] == repo_id
        assert response.json()["override"] == ["+get_dependency_path"]
    finally:
        await workspace_engine.dispose()


@pytest.mark.asyncio
async def test_router_patch_unknown_repo_404(monkeypatch):
    from fastapi import HTTPException

    from repowise.server.routers import mcp as mcp_router
    from repowise.server.schemas import UpdateMcpToolsRequest

    async def fake_repo_path(_request, repo_id):
        return None

    monkeypatch.setattr(mcp_router, "_repo_path_for", fake_repo_path)

    with pytest.raises(HTTPException) as exc:
        await mcp_router.update_tool_surface(
            body=UpdateMcpToolsRequest(repo_id="missing", tools=None),
            request=Request({"type": "http"}),
        )
    assert exc.value.status_code == 404


def test_surface_command_reproduces_the_override(tmp_path):
    (tmp_path / ".repowise").mkdir()
    assert describe_tool_surface(str(tmp_path))["command"] == "repowise config reset mcp.tools"

    set_tool_override(str(tmp_path), ["core", "+get_health"])
    assert describe_tool_surface(str(tmp_path))["command"] == (
        f"repowise config set mcp.tools {paste_word('core,+get_health')}"
    )

    # A value starting with "-" would read as an option without the separator.
    set_tool_override(str(tmp_path), ["-get_why"])
    assert describe_tool_surface(str(tmp_path))["command"] == (
        "repowise config set mcp.tools -- -get_why"
    )


def test_client_tool_surface_per_client(tmp_path, monkeypatch):
    from repowise.server.mcp_server import _tool_selection
    from repowise.server.mcp_server._tool_selection import client_tool_surface

    monkeypatch.setattr(_tool_selection, "_is_workspace", lambda _path: False)
    rw = tmp_path / ".repowise"
    rw.mkdir()

    claude = client_tool_surface(str(tmp_path), "claude_code")
    cursor = client_tool_surface(str(tmp_path), "cursor")
    assert (claude["profile"], cursor["profile"]) == ("standard", "core")
    assert len(cursor["tools"]) < len(claude["tools"])
    assert claude["always_load"] is False
    assert cursor["always_load"] is None

    (rw / "config.yaml").write_text(
        "mcp:\n  tools: [+get_health]\n  always_load: true\n", encoding="utf-8"
    )
    cursor = client_tool_surface(str(tmp_path), "cursor")
    assert cursor["profile"] == "core"
    assert "get_health" in cursor["tools"]
    assert client_tool_surface(str(tmp_path), "claude_code")["always_load"] is True

    # An exact list is the same tools for every client, under no profile.
    (rw / "config.yaml").write_text("mcp:\n  tools: [get_answer]\n", encoding="utf-8")
    assert client_tool_surface(str(tmp_path), "cursor") == {
        "profile": None,
        "tools": ["get_answer"],
        "always_load": None,
    }


@pytest.mark.asyncio
async def test_client_config_runs_print_config(tmp_path, monkeypatch):
    from fastapi import HTTPException

    from repowise.server.routers import mcp as mcp_router
    from repowise.server.services.setup_cli import CliRun

    (tmp_path / ".repowise").mkdir()
    calls: list[list[str]] = []

    async def fake_repo_path(_request, repo_id):
        return str(tmp_path) if repo_id == "r1" else None

    def fake_run(args, *, cwd, timeout):
        calls.append(args)
        if args[:2] == ["agents", "print-config"]:
            return CliRun(0, f'{{"config": "snippet for {args[2]}", "docs_url": "u"}}', "")
        return CliRun(1, "", "boom")

    monkeypatch.setattr(mcp_router, "_repo_path_for", fake_repo_path)
    monkeypatch.setattr(mcp_router.setup_cli, "run_cli", fake_run)
    monkeypatch.setattr(
        mcp_router.setup_cli,
        "agents_json",
        lambda _p: {
            "agents": [
                {"id": "claude-code", "display_name": "Claude Code"},
                {"id": "cursor", "display_name": "Cursor"},
            ]
        },
    )
    monkeypatch.setattr(mcp_router, "_clients", None)

    first = await mcp_router.get_client_config(request=None, repo_id="r1")
    assert first.target == "claude-code"
    assert first.config == "snippet for claude-code"
    assert first.profile == "standard"
    assert first.always_load is False
    assert [c.id for c in first.clients] == ["claude-code", "cursor"]

    cursor = await mcp_router.get_client_config(request=None, repo_id="r1", target="cursor")
    assert (cursor.display_name, cursor.profile, cursor.always_load) == ("Cursor", "core", None)
    assert calls[-1] == ["agents", "print-config", "cursor", str(tmp_path), "--format", "json"]

    with pytest.raises(HTTPException) as unknown:
        await mcp_router.get_client_config(request=None, repo_id="r1", target="nope")
    assert unknown.value.status_code == 404
    with pytest.raises(HTTPException) as missing:
        await mcp_router.get_client_config(request=None, repo_id="gone")
    assert missing.value.status_code == 404

    malformed = CliRun(0, '{"config": 3}', "")
    monkeypatch.setattr(mcp_router.setup_cli, "run_cli", lambda *a, **k: malformed)
    with pytest.raises(HTTPException) as bad:
        await mcp_router.get_client_config(request=None, repo_id="r1", target="cursor")
    assert bad.value.status_code == 502

    monkeypatch.setattr(mcp_router.setup_cli, "run_cli", lambda *a, **k: CliRun(None, "", "x"))
    with pytest.raises(HTTPException) as failed:
        await mcp_router.get_client_config(request=None, repo_id="r1", target="cursor")
    assert failed.value.status_code == 502
