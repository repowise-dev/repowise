"""The default tools are listed from ``_declared``; the code behind them loads later."""

from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

import pytest

from repowise.core.registry import mcp_tool_registry
from repowise.core.registry.tool_selection import DEFAULT_TOOLS
from repowise.server import mcp_server
from repowise.server.mcp_server import _TOOL_MODULES, _tool_loading, ensure_full_surface

_PKG = "repowise.server.mcp_server"


@pytest.fixture
def loading(monkeypatch):
    """``_tool_loading`` with nothing deferred, failed or running."""
    monkeypatch.setattr(_tool_loading, "_deferred", [])
    monkeypatch.setattr(_tool_loading, "_failed", {})
    monkeypatch.setattr(_tool_loading, "_loading", None)
    monkeypatch.setattr(_tool_loading, "_stopping", threading.Event())
    return _tool_loading


@pytest.mark.parametrize("name", sorted(DEFAULT_TOOLS))
def test_declared_signature_is_the_answering_one(name):
    """Same names, order, kinds, defaults and annotations, so a call means the same."""
    declared = importlib.import_module(f"{_PKG}._declared.{_TOOL_MODULES[name]}")
    listed, answering = getattr(declared, name), getattr(mcp_server, name)
    assert listed is not answering
    assert inspect.signature(listed) == inspect.signature(answering)


@pytest.mark.parametrize("name", sorted(DEFAULT_TOOLS))
def test_declared_tool_passes_every_argument_on(name, monkeypatch):
    declared = importlib.import_module(f"{_PKG}._declared.{_TOOL_MODULES[name]}")
    listed = getattr(declared, name)
    seen = {}

    async def answer(**kwargs):
        seen.update(kwargs)

    monkeypatch.setattr(declared, "answering", lambda tool: answer if tool == name else None)
    given = {p: object() for p in inspect.signature(listed).parameters}
    asyncio.run(listed(**given))
    assert seen == given


def test_default_tools_are_the_ones_flagged_default_and_declared():
    ensure_full_surface()
    flagged = {
        e.name
        for e in mcp_tool_registry.entries()
        if e.name in _TOOL_MODULES and e.default and not e.requires_workspace
    }
    assert flagged == DEFAULT_TOOLS
    folder = Path(mcp_server.__file__).parent / "_declared"
    assert {p.stem for p in folder.glob("tool_*.py")} == {_TOOL_MODULES[n] for n in DEFAULT_TOOLS}


def _surface(tools: str | None, repo: str | None, *, defer: bool) -> dict:
    code = f"""
        import asyncio, json, sys
        from {_PKG} import _server, _tool_loading
        _server._select_surface({repo!r}, {tools!r}, defer={defer})
        listed = asyncio.run(_server.mcp.list_tools())
        print(json.dumps({{
            "tools": [t.model_dump(mode="json") for t in listed],
            "text": {{c: _server._client_instructions(c) for c in ("claude_code", "codex")}},
            "boot_text": _server.mcp._mcp_server.instructions,
            "loaded": [m for m in sys.modules if m == "{_PKG}.tool_answer.answer"],
        }}))
    """
    proc = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)], capture_output=True, text=True, timeout=180
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize(
    ("tools", "workspace"),
    [
        (None, False),
        (None, True),
        ("core +get_execution_flows", False),
        ("lean -get_why", True),
        ("standard", False),
        ("all", False),
        ("all", True),
    ],
)
def test_a_deferred_boot_lists_what_an_eager_one_lists(tools, workspace, tmp_path):
    repo = None
    if workspace:
        repo = str(tmp_path)
        (tmp_path / "a").mkdir()
        (tmp_path / ".repowise-workspace.yaml").write_text(
            "version: 1\ndefault_repo: a\nrepos:\n- path: a\n  alias: a\n", encoding="utf-8"
        )
    eager, deferred = _surface(tools, repo, defer=False), _surface(tools, repo, defer=True)
    assert ("list_repos" in [t["name"] for t in eager["tools"]]) is workspace
    assert eager.pop("loaded")
    assert deferred.pop("loaded") == []
    assert deferred == eager


def test_finding_the_workspace_files_does_not_import_the_code_that_writes_them(tmp_path):
    code = f"""
        import sys
        from pathlib import Path
        from {_PKG}._enrichment import CrossRepoEnricher
        CrossRepoEnricher.for_workspace(Path({str(tmp_path)!r}))
        writers = ("breaking_change", "conformance", "contracts", "system_graph")
        print([w for w in writers if f"repowise.core.workspace.{{w}}" in sys.modules])
    """
    proc = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)], capture_output=True, text=True, timeout=180
    )
    assert proc.stdout.strip() == "[]", proc.stderr


@pytest.mark.parametrize(
    ("transport", "deferred"), [("stdio", True), ("streamable-http", False), ("sse", False)]
)
def test_only_stdio_serves_before_the_tools_are_loaded(transport, deferred, monkeypatch):
    from repowise.server.mcp_server import _server

    seen = []

    def select(repo_path, tools, *, defer):
        seen.append(defer)
        raise RuntimeError("far enough")

    monkeypatch.setattr(_server, "_select_surface", select)
    with pytest.raises(RuntimeError, match="far enough"):
        _server.run_mcp(transport=transport)
    assert seen == [deferred]


async def test_a_failed_import_gives_every_call_the_same_error(loading, monkeypatch):
    attempts = []

    def broken(name, *args):
        attempts.append(name)
        raise ModuleNotFoundError(f"No module named 'gone{len(attempts)}'", name="networkx")

    monkeypatch.setattr(loading, "importlib", type("I", (), {"import_module": broken}))
    declared = importlib.import_module(f"{_PKG}._declared.tool_dead_code")
    tool = mcp_server.tool_middleware(declared.get_dead_code)
    loading.defer("get_dead_code")
    await loading.ready()
    first, second = await tool(), await tool()
    assert "networkx" in first["error"] and "No module named 'gone1'" in first["error"]
    assert "Reinstall repowise" in first["remedy"]
    assert first["error"] == second["error"]
    assert len(attempts) == 1


async def test_waiting_for_the_load_leaves_the_loop_free_and_survives_a_cancel(
    loading, monkeypatch
):
    release, loaded = threading.Event(), []

    def slow(tool):
        release.wait(30)
        loaded.append(tool)

    monkeypatch.setattr(loading, "answering", slow)
    loading.defer("get_answer")
    loading.defer("get_symbol")
    cancelled, waiting = asyncio.create_task(loading.ready()), asyncio.create_task(loading.ready())
    await asyncio.sleep(0.05)  # returns only because the loop is not held
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    assert not waiting.done()
    release.set()
    await asyncio.wait_for(waiting, 30)
    assert loaded == ["get_answer", "get_symbol"]


async def test_stop_ends_the_load_after_the_import_in_flight(loading, monkeypatch):
    started, release, loaded = threading.Event(), threading.Event(), []

    def slow(tool):
        started.set()
        release.wait(30)
        loaded.append(tool)

    monkeypatch.setattr(loading, "answering", slow)
    loading.defer("get_answer")
    loading.defer("get_symbol")
    loading.start()
    load = loading._loading
    await asyncio.to_thread(started.wait, 30)
    loading.stop()
    release.set()
    await asyncio.wait_for(load, 30)
    assert loaded == ["get_answer"]


async def test_a_session_opened_during_a_stopped_load_waits_for_it(loading, monkeypatch):
    started, release, loaded = threading.Event(), threading.Event(), []

    def slow(tool):
        started.set()
        release.wait(30)
        loaded.append(tool)

    monkeypatch.setattr(loading, "answering", slow)
    loading.defer("get_answer")
    loading.defer("get_symbol")
    loading.start()
    await asyncio.to_thread(started.wait, 30)
    loading.stop()
    second = asyncio.create_task(loading.ready())
    await asyncio.sleep(0.2)
    assert not second.done() and loaded == []
    release.set()
    await asyncio.wait_for(second, 30)
    assert loaded == ["get_answer", "get_symbol"]


async def test_a_session_that_ends_in_an_error_stops_the_load(monkeypatch):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from repowise.server.mcp_server import _server

    stopped = []
    monkeypatch.setattr(_tool_loading, "stop", lambda: stopped.append(True))

    @asynccontextmanager
    async def lifespan(app):
        yield {}

    server = SimpleNamespace(lifespan=lifespan)
    _server._share_lifespan(server)
    with pytest.raises(BrokenPipeError):
        async with server.lifespan(server):
            raise BrokenPipeError
    assert stopped == [True]


_SLOW_SERVER = f"""
import sys, time
from {_PKG} import _tool_loading
from repowise.cli.main import cli
real = _tool_loading._load
def slow():
    time.sleep(2)
    real()
    with open("not_loaded", "w") as left:
        left.write(" ".join(_tool_loading._deferred))
_tool_loading._load = slow
sys.argv = ["repowise", "mcp", sys.argv[1], "--no-workspace"]
cli()
"""


def _frames(*messages: dict) -> str:
    return "".join(json.dumps({"jsonrpc": "2.0", **m}) + "\n" for m in messages)


_HANDSHAKE = (
    {
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"},
        },
    },
    {"method": "notifications/initialized"},
)


def _slow_server(tmp_path) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-c", _SLOW_SERVER, str(tmp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        cwd=tmp_path,
    )


def test_a_server_still_loading_answers_a_ping_before_an_earlier_call(tmp_path):
    server = _slow_server(tmp_path)
    call = {"name": "get_symbol", "arguments": {"symbol_id": "a.py::b"}}
    server.stdin.write(
        _frames(
            *_HANDSHAKE,
            {"id": 2, "method": "tools/call", "params": call},
            {"id": 3, "method": "ping"},
        )
    )
    server.stdin.flush()
    replies = [json.loads(server.stdout.readline()) for _ in range(3)]
    server.stdin.close()
    assert server.wait(60) == 0
    assert [r["id"] for r in replies] == [1, 3, 2]
    assert "no repowise index" in json.dumps(replies[2])


def test_a_client_that_leaves_during_the_load_leaves_no_process(tmp_path):
    server = _slow_server(tmp_path)
    server.stdin.write(_frames(*_HANDSHAKE, {"id": 2, "method": "ping"}))
    server.stdin.flush()
    assert [json.loads(server.stdout.readline())["id"] for _ in range(2)] == [1, 2]
    server.stdin.close()
    assert server.wait(60) == 0
    assert "get_answer" in (tmp_path / "not_loaded").read_text()


def test_every_built_in_tool_is_named_where_no_tool_module_is_imported():
    import repowise.server.mcp_server as server
    from repowise.core.registry import mcp_tool_registry
    from repowise.core.registry.tool_selection import (
        BUILTIN_TOOLS,
        LEAN_WORKSPACE_EXTRAS,
        OPT_IN_WORKSPACE_TOOLS,
    )

    assert set(server._TOOL_MODULES) == BUILTIN_TOOLS
    server.ensure_full_surface()
    workspace_only = {
        e.name
        for e in mcp_tool_registry.entries()
        if e.requires_workspace and e.name in BUILTIN_TOOLS
    }
    assert workspace_only == LEAN_WORKSPACE_EXTRAS | OPT_IN_WORKSPACE_TOOLS
