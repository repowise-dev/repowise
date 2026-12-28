"""`repowise serve --host` must reach the server's view of its own bind (#1391).

The auth layer reads ``REPOWISE_HOST`` to describe the bind. Nothing set it
from ``--host``, so ``serve --host 0.0.0.0`` exposed the API to the network
while the server still believed it was loopback-only.
"""

from __future__ import annotations

import os

import pytest
from click.testing import CliRunner

from repowise.cli.commands import serve_cmd
from repowise.cli.commands.serve_cmd import _embedder, _frontend, _lock, _ports, _web_assets


@pytest.fixture
def stub_serve(monkeypatch, tmp_path) -> dict:
    """Run `serve` up to the uvicorn call and capture what it would bind."""
    captured: dict = {}

    def fake_run(_app: str, **kwargs) -> None:
        captured["host"] = kwargs.get("host")
        captured["kwargs"] = kwargs
        captured["repowise_host_env"] = os.environ.get("REPOWISE_HOST")

    def fake_launch(host: str, _api_port: int, _ui_port: int, *, refresh_ui: bool) -> None:
        captured["ui_host"] = host

    monkeypatch.setattr("uvicorn.run", fake_run)
    monkeypatch.setattr(_embedder, "_load_local_provider_config", lambda: None)
    monkeypatch.setattr(_embedder, "_setup_embedder", lambda: None)
    monkeypatch.setattr(_lock, "_serve_lock_path", lambda: None)
    # No real sockets: the port probe is not what these tests are about.
    monkeypatch.setattr(_ports, "_find_free_port", lambda _host, port, _label, **_: port)
    monkeypatch.setattr(_frontend, "_launch_web_ui", fake_launch)
    monkeypatch.delenv("REPOWISE_API_KEY", raising=False)
    # No scoped-tokens file either, whatever the developer's home holds.
    monkeypatch.setenv("REPOWISE_TOKENS_FILE", str(tmp_path / "absent.yaml"))
    # The command auto-detects `./.repowise/wiki.db` and assigns
    # REPOWISE_DB_URL straight onto os.environ. Under CliRunner the cwd is the
    # developer's own checkout, and a raw assignment outlives the test, so
    # every later test that indexes a tmp_path repo wrote into it. Setting the
    # variable here skips that branch and hands the cleanup to monkeypatch,
    # exactly as REPOWISE_HOST is handled below.
    monkeypatch.setenv("REPOWISE_DB_URL", "sqlite+aiosqlite:///:memory:")
    # setenv, not delenv: the command assigns REPOWISE_HOST, and only a
    # monkeypatch that recorded the variable will unset it again afterwards.
    monkeypatch.setenv("REPOWISE_HOST", "127.0.0.1")
    return captured


def test_host_flag_propagates_to_repowise_host(stub_serve: dict) -> None:
    result = CliRunner().invoke(serve_cmd.serve_command, ["--no-ui", "--host", "0.0.0.0"])
    assert result.exit_code == 0, result.output
    assert stub_serve["host"] == "0.0.0.0"
    assert stub_serve["repowise_host_env"] == "0.0.0.0"


def test_exposed_bind_without_key_warns(stub_serve: dict) -> None:
    result = CliRunner().invoke(serve_cmd.serve_command, ["--no-ui", "--host", "0.0.0.0"])
    assert "REPOWISE_API_KEY" in result.output


def test_loopback_bind_is_quiet(stub_serve: dict) -> None:
    result = CliRunner().invoke(serve_cmd.serve_command, ["--no-ui", "--host", "127.0.0.1"])
    assert result.exit_code == 0, result.output
    assert stub_serve["repowise_host_env"] == "127.0.0.1"
    assert "REPOWISE_API_KEY" not in result.output


def test_web_ui_takes_the_api_bind(monkeypatch, tmp_path) -> None:
    """The UI proxies `/api/*` to the API, so a wider bind widens the API.

    With the UI on the wildcard and the API on loopback, every proxied request
    reached the API from 127.0.0.1 and passed the local-caller check, which
    handed the whole API to the network on the UI's port.
    """
    captured: dict = {}

    def fake_popen(_cmd, **kwargs):
        captured["hostname"] = kwargs["env"]["HOSTNAME"]
        return None

    (tmp_path / "server.js").write_text("")
    monkeypatch.setattr(_frontend.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(_web_assets, "_WEB_CACHE_DIR", tmp_path)
    serve_cmd._start_frontend("node", 7337, 3000, local_web=None, host="127.0.0.1")
    assert captured["hostname"] == "127.0.0.1"


def test_uvicorn_keeps_the_socket_peer(stub_serve: dict, monkeypatch) -> None:
    """Keyless access is decided from the peer, so no header may replace it.

    uvicorn's default rewrites the peer from X-Forwarded-For, and
    ``FORWARDED_ALLOW_IPS`` in the environment widens whom it believes.
    """
    import uvicorn
    from starlette.requests import HTTPConnection

    result = CliRunner().invoke(serve_cmd.serve_command, ["--no-ui", "--host", "0.0.0.0"])
    assert result.exit_code == 0, result.output
    kwargs = stub_serve["kwargs"]
    assert kwargs["proxy_headers"] is False

    seen: dict = {}

    async def app(scope, _receive, _send) -> None:
        seen["client"] = HTTPConnection(scope).client.host

    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "*")
    config = uvicorn.Config(app, proxy_headers=kwargs["proxy_headers"], log_level="error")
    config.load()
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/repos",
        "raw_path": b"/api/repos",
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"10.0.0.2:7337"), (b"x-forwarded-for", b"127.0.0.1")],
        "client": ("10.0.0.9", 50000),
        "server": ("10.0.0.2", 7337),
    }
    import asyncio

    asyncio.run(config.loaded_app(scope, None, None))
    assert seen["client"] == "10.0.0.9"


def test_keyless_wide_bind_keeps_the_web_ui_on_loopback(stub_serve: dict) -> None:
    """The UI relays every request from loopback, so a keyless UI on the
    network would make every caller local to the API."""
    result = CliRunner().invoke(serve_cmd.serve_command, ["--host", "0.0.0.0"])
    assert result.exit_code == 0, result.output
    assert stub_serve["host"] == "0.0.0.0"
    assert stub_serve["ui_host"] == "127.0.0.1"
    assert "127.0.0.1 only" in result.output


def test_keyed_wide_bind_shares_the_web_ui(stub_serve: dict, monkeypatch) -> None:
    monkeypatch.setenv("REPOWISE_API_KEY", "k")
    result = CliRunner().invoke(serve_cmd.serve_command, ["--host", "0.0.0.0"])
    assert result.exit_code == 0, result.output
    assert stub_serve["ui_host"] == "0.0.0.0"
    assert "REPOWISE_API_KEY" not in result.output


def test_a_tokens_file_counts_as_a_credential(stub_serve: dict, monkeypatch, tmp_path) -> None:
    tokens = tmp_path / "tokens.yaml"
    tokens.write_text("tokens: []\n", encoding="utf-8")
    monkeypatch.setenv("REPOWISE_TOKENS_FILE", str(tokens))
    result = CliRunner().invoke(serve_cmd.serve_command, ["--host", "0.0.0.0"])
    assert result.exit_code == 0, result.output
    assert stub_serve["ui_host"] == "0.0.0.0"


def test_loopback_bind_keeps_its_web_ui_host(stub_serve: dict) -> None:
    result = CliRunner().invoke(serve_cmd.serve_command, ["--host", "localhost"])
    assert result.exit_code == 0, result.output
    assert stub_serve["ui_host"] == "localhost"
