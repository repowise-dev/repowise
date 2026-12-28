"""With ``REPOWISE_OFFLINE=1`` repowise opens no outbound connection.

Runs ``init``, ``update``, a ``serve`` startup and an MCP tool call on the
sample repo under a socket guard. Any DNS lookup or connect to a host that is
not loopback is recorded and refused, and the test fails on the first one.
The repo gets a COBOL file so the runtime grammar path is exercised with an
empty grammar dir. The grammar pack downloads from native code the socket
guard cannot see, so the test asserts the offline refusal is what init
reports. serve is told a usable Node exists so the web UI download path runs.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import shutil
import socket
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

_INIT = (
    "--no-prose",
    "--embedder",
    "mock",
    "--no-editor-setup",
    "--no-hook",
    "--no-agents",
    "--no-codex",
    "--no-claude-md",
    "--no-workspace",
    "--no-distill-hook",
    "--no-cost-tracking",
    "-y",
)

_COBOL = """       IDENTIFICATION DIVISION.
       PROGRAM-ID. HELLO.
       PROCEDURE DIVISION.
           DISPLAY 'HELLO'.
           STOP RUN.
"""


def _is_local(host: object) -> bool:
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode()
    if not isinstance(host, str):
        return False
    host = host.split("%", 1)[0]
    if host in ("", "localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@pytest.fixture
def egress(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Refuse and record every lookup or connect that would leave the machine."""
    attempts: list[str] = []
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo

    def _check(sock: socket.socket, address: object) -> None:
        if sock.family == getattr(socket, "AF_UNIX", None):
            return
        host = address[0] if isinstance(address, tuple) else address
        if not _is_local(host):
            attempts.append(f"connect {address!r}")
            raise OSError(f"egress blocked by test: {address!r}")

    def connect(self, address):
        _check(self, address)
        return real_connect(self, address)

    def connect_ex(self, address):
        _check(self, address)
        return real_connect_ex(self, address)

    def getaddrinfo(host, *args, **kwargs):
        if not _is_local(host):
            attempts.append(f"getaddrinfo {host!r}")
            raise socket.gaierror(f"egress blocked by test: {host!r}")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    return attempts


def _git(repo: Path, *args: str) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@e.x",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@e.x",
    }
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, env=env)


@pytest.fixture
def offline_repo(tmp_path: Path, sample_repo_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from repowise.core.workspace.config import WORKSPACE_CEILING_ENV_VAR

    repo = tmp_path / "repo"
    shutil.copytree(sample_repo_path, repo)
    (repo / "hello.cbl").write_text(_COBOL, encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    for name in (
        "REPOWISE_DB_URL",
        "REPOWISE_DATABASE_URL",
        "REPOWISE_WEB_BUNDLE",
        "DO_NOT_TRACK",
        "REPOWISE_TELEMETRY_DISABLED",
        "HF_HUB_OFFLINE",
        "TRANSFORMERS_OFFLINE",
        "NEXT_TELEMETRY_DISABLED",
        "LITELLM_LOCAL_MODEL_COST_MAP",
    ):
        # setenv first so teardown removes what apply_offline_env writes later.
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.setenv("REPOWISE_OFFLINE", "1")
    # An empty grammar dir: the COBOL grammar is not on disk, so loading it
    # would download it unless the offline guard stops it first.
    grammar_dir = tmp_path / "grammars"
    grammar_dir.mkdir()
    monkeypatch.setenv("REPOWISE_GRAMMAR_DIR", str(grammar_dir))
    monkeypatch.setenv(WORKSPACE_CEILING_ENV_VAR, str(tmp_path))
    # Update checks are cached on disk; a fresh process must ask, and be refused.
    from repowise.core.upgrade import release

    monkeypatch.setattr(release, "_CACHE_PATH", tmp_path / "update-check.json")
    return repo


def _invoke(*args: str) -> str:
    """Run a command; exit 2 is "finished with gaps", the COBOL file left unparsed."""
    from repowise.cli.helpers import release_update_lock
    from repowise.cli.main import cli

    try:
        result = CliRunner().invoke(cli, list(args), catch_exceptions=False)
    finally:
        release_update_lock(Path(args[1]))
    assert result.exit_code in (0, 2), result.output
    return result.output


async def _call_tool(repo: Path) -> None:
    from mcp.shared.memory import create_connected_server_and_client_session

    from repowise.server.mcp_server import create_mcp_server

    server = create_mcp_server(str(repo), workspace_mode=False)
    async with create_connected_server_and_client_session(server._mcp_server) as client:
        result = await client.call_tool("get_overview", {})
        assert not result.isError, result.content


def _serve(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``repowise serve`` up to a started app, with uvicorn swapped for a lifespan run."""
    from fastapi.testclient import TestClient

    from repowise.cli.commands.serve_cmd import _web_assets, command

    monkeypatch.chdir(repo)
    monkeypatch.setenv("REPOWISE_EMBEDDER", "mock")
    # A usable Node, so the web UI download is reached whatever the runner has.
    monkeypatch.setattr(_web_assets, "_node_available", lambda: "node")
    monkeypatch.setattr(_web_assets, "_node_major_version", lambda node: 99)

    def run(app: str, **_: object) -> None:
        from repowise.server.app import create_app

        # A local tool names loopback: a keyless server refuses other names.
        with TestClient(
            create_app(), base_url="http://127.0.0.1:7337", client=("127.0.0.1", 50000)
        ) as client:
            assert client.get("/health").status_code == 200
            assert client.get("/api/meta/version").status_code == 200
            feedback = client.post("/api/feedback", json={"category": "bug", "message": "hi"})
            assert feedback.status_code == 503

    monkeypatch.setattr(command, "_import_uvicorn", lambda: SimpleNamespace(run=run))
    from repowise.cli.main import cli

    result = CliRunner().invoke(
        cli, ["serve", "--refresh-ui", "--no-open", "--port", "0"], catch_exceptions=False
    )
    assert result.exit_code == 0, result.output
    output = " ".join(result.output.split())
    assert "web UI download needs the network, and REPOWISE_OFFLINE is set" in output


def test_offline_opens_no_outbound_connection(
    offline_repo: Path, egress: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    output = _invoke("init", str(offline_repo), *_INIT)
    assert not egress, egress
    assert "COBOL grammar needs the network, and REPOWISE_OFFLINE is set" in " ".join(
        output.split()
    )
    assert os.environ.get("HF_HUB_OFFLINE") == "1"
    assert os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True"

    (offline_repo / "extra.py").write_text("def extra():\n    return 1\n", encoding="utf-8")
    _git(offline_repo, "add", "-A")
    _git(offline_repo, "commit", "-q", "-m", "extra")
    _invoke("update", str(offline_repo), "--index-only")
    assert not egress, egress

    asyncio.run(_call_tool(offline_repo))
    assert not egress, egress

    _serve(offline_repo, monkeypatch)
    assert not egress, egress


def test_platform_client_refuses_offline(egress: list[str], monkeypatch) -> None:
    from repowise.cli.platform.client import PlatformClient

    monkeypatch.setenv("REPOWISE_OFFLINE", "1")
    client = PlatformClient()
    assert client.get("auth/me") is None
    assert client.post_json("repos/index", {}) == (0, {})
    assert not client.delete("x")
    assert not egress, egress


def test_local_web_build_skipped_offline(tmp_path: Path, monkeypatch) -> None:
    """npm install and next build reach the network, so neither runs offline."""
    from repowise.cli.commands.serve_cmd import _web_assets

    monkeypatch.setenv("REPOWISE_OFFLINE", "1")

    def no_subprocess(*args, **kwargs):
        raise AssertionError(f"ran {args!r} offline")

    monkeypatch.setattr(_web_assets.subprocess, "run", no_subprocess)
    assert _web_assets._build_local_web(tmp_path, "npm") is False
