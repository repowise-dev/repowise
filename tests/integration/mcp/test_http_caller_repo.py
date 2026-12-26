"""Over real streamable HTTP: one shared daemon, a repo per client.

A client names its repo with the server URL's ``?repo=`` or its MCP roots
(answered on the tool call's POST stream); one with neither is told, in
``_meta.default_repo_note``, which repo answered.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from contextlib import asynccontextmanager

import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import ListRootsResult, Root

from repowise.core.workspace.registry import RepoRegistry
from repowise.server.mcp_server import _state
from tests.unit.workspace.test_registry import _make_workspace


@pytest.fixture
def daemon(tmp_path, monkeypatch):
    """One server for every client: FastMCP builds its session manager once."""
    from repowise.server.mcp_server import _tool_selection, ensure_full_surface, mcp

    @asynccontextmanager
    async def no_lifespan(_server):
        yield {}

    ensure_full_surface()
    # A server booted earlier in this process may have trimmed the shared tool list.
    monkeypatch.setattr(mcp._tool_manager, "_tools", dict(_tool_selection._full_surface))
    monkeypatch.setattr(mcp._mcp_server, "lifespan", no_lifespan)
    workspace = _make_workspace(tmp_path, ["backend", "frontend"], "backend")
    monkeypatch.setattr(_state, "_registry", RepoRegistry(tmp_path, workspace))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            mcp.streamable_http_app(), host="127.0.0.1", port=port, log_level="error", ws="none"
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "the daemon did not start"
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}{mcp.settings.streamable_http_path}"
    server.should_exit = True
    thread.join(10)


async def _call(url, tool, roots=()):
    async def list_roots(_ctx):
        return ListRootsResult(roots=[Root(uri=r.as_uri()) for r in roots])

    async with (
        streamable_http_client(url) as (read, write, _),
        ClientSession(read, write, list_roots_callback=list_roots if roots else None) as client,
    ):
        await client.initialize()
        reply = await client.call_tool(tool, {})
    assert not reply.isError, reply.content
    return json.loads(reply.content[0].text)


def test_one_daemon_answers_each_client_about_its_own_repo(daemon, tmp_path):
    async def run():
        by_url = await _call(f"{daemon}?repo=frontend", "list_repos", [tmp_path / "backend"])
        by_roots = await _call(daemon, "list_repos", [tmp_path / "frontend" / "src"])
        neither = await _call(daemon, "get_overview")
        return by_url, by_roots, neither

    (tmp_path / "frontend" / "src").mkdir()
    by_url, by_roots, neither = asyncio.run(run())
    assert by_url["default_repo"] == "frontend"  # the URL beats the roots
    assert by_roots["default_repo"] == "frontend"
    note = neither["_meta"]["default_repo_note"]
    assert note.startswith("Answered about 'backend' because the client declares no MCP roots.")
    assert "?repo=<alias>" in note
