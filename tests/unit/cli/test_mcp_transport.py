"""MCP transport CLI and server dispatch tests."""

from __future__ import annotations

import asyncio
from pathlib import Path

from click.testing import CliRunner

from repowise.cli.main import cli
from repowise.core.workspace.config import RepoEntry, WorkspaceConfig


def test_mcp_help_lists_streamable_http_transport() -> None:
    result = CliRunner().invoke(cli, ["mcp", "--help"])

    assert result.exit_code == 0
    assert "streamable-http" in result.output
    assert "HTTP/SSE" in result.output


def test_mcp_cli_passes_tools_override(monkeypatch, tmp_path: Path) -> None:
    (tmp_path / ".repowise").mkdir()
    captured: dict[str, object] = {}
    monkeypatch.setattr("repowise.server.mcp_server.run_mcp", lambda **kw: captured.update(kw))

    result = CliRunner().invoke(
        cli, ["mcp", str(tmp_path), "--tools", "+get_execution_flows,-get_dead_code"]
    )

    assert result.exit_code == 0
    assert captured["tools"] == "+get_execution_flows,-get_dead_code"
    assert captured["host"] == "127.0.0.1"
    assert captured["workspace_mode"] is True


def test_mcp_cli_all_flag_overrides_tools(monkeypatch, tmp_path: Path) -> None:
    (tmp_path / ".repowise").mkdir()
    captured: dict[str, object] = {}
    monkeypatch.setattr("repowise.server.mcp_server.run_mcp", lambda **kw: captured.update(kw))

    result = CliRunner().invoke(cli, ["mcp", str(tmp_path), "--all", "--tools", "get_answer"])

    assert result.exit_code == 0
    assert captured["tools"] == "all"
    assert captured["host"] == "127.0.0.1"
    assert captured["workspace_mode"] is True


def test_mcp_cli_no_workspace_flag_forces_single_repo(monkeypatch, tmp_path: Path) -> None:
    (tmp_path / ".repowise").mkdir()
    captured: dict[str, object] = {}
    monkeypatch.setattr("repowise.server.mcp_server.run_mcp", lambda **kw: captured.update(kw))

    result = CliRunner().invoke(cli, ["mcp", str(tmp_path), "--no-workspace"])

    assert result.exit_code == 0
    assert captured["workspace_mode"] is False


def test_mcp_cli_no_workspace_ignores_enclosing_workspace(monkeypatch, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    nested = workspace / "vendor" / "microdot"
    nested.mkdir(parents=True)
    (workspace / ".repowise-workspace.yaml").write_text(
        "version: 1\n"
        "default_repo: repowise\n"
        "repos:\n"
        "- path: .\n"
        "  alias: repowise\n"
        "  is_primary: true\n",
        encoding="utf-8",
    )
    (nested / ".repowise").mkdir()
    (nested / ".repowise" / "state.json").write_text("{}", encoding="utf-8")

    captured: dict[str, object] = {}
    monkeypatch.setattr("repowise.server.mcp_server.run_mcp", lambda **kw: captured.update(kw))

    result = CliRunner().invoke(cli, ["mcp", str(nested), "--no-workspace"])

    assert result.exit_code == 0
    assert captured["workspace_mode"] is False


def test_mcp_cli_accepts_streamable_http_transport(
    monkeypatch,
    tmp_path: Path,
) -> None:
    (tmp_path / ".repowise").mkdir()
    captured: dict[str, object] = {}

    def fake_run_mcp(**kwargs):
        captured.update(kwargs)

    monkeypatch.setattr("repowise.server.mcp_server.run_mcp", fake_run_mcp)

    result = CliRunner().invoke(
        cli,
        [
            "mcp",
            str(tmp_path),
            "--transport",
            "streamable-http",
            "--port",
            "7339",
        ],
    )

    assert result.exit_code == 0
    assert "streamable HTTP" in result.output
    assert captured == {
        "transport": "streamable-http",
        "repo_path": str(tmp_path.resolve()),
        "host": "127.0.0.1",
        "port": 7339,
        "tools": None,
        "workspace_mode": True,
    }


def test_mcp_cli_streamable_http_prints_workspace_summary(
    monkeypatch,
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    api = workspace / "services" / "api"
    web = workspace / "apps" / "web"
    api.mkdir(parents=True)
    web.mkdir(parents=True)
    WorkspaceConfig(
        repos=[
            RepoEntry(path="services/api", alias="api", is_primary=True),
            RepoEntry(path="apps/web", alias="web"),
        ],
        default_repo="api",
    ).save(workspace)

    captured: dict[str, object] = {}

    def fake_run_mcp(**kwargs):
        captured.update(kwargs)

    monkeypatch.setattr("repowise.server.mcp_server.run_mcp", fake_run_mcp)

    result = CliRunner().invoke(
        cli,
        [
            "mcp",
            str(workspace),
            "--transport",
            "streamable-http",
            "--port",
            "7341",
        ],
    )

    assert result.exit_code == 0
    output = result.output.replace("\n", "")
    assert "URL: http://127.0.0.1:7341/mcp" in result.output
    assert f"Workspace: {workspace.resolve()}" in output
    assert "Default repo: api" in result.output
    assert "Repos: api, web" in result.output
    assert "Per-project URL: http://127.0.0.1:7341/mcp?repo=<alias>" in output
    assert "Warning: No .repowise directory" not in result.output
    assert captured == {
        "transport": "streamable-http",
        "repo_path": str(workspace.resolve()),
        "host": "127.0.0.1",
        "port": 7341,
        "tools": None,
        "workspace_mode": True,
    }


def test_run_mcp_dispatches_streamable_http(monkeypatch, isolated_run_mcp) -> None:
    from repowise.server.mcp_server import _server

    calls: list[dict[str, str]] = []
    watchdog_started = False

    def fake_run(**kwargs):
        calls.append(kwargs)

    def fake_watchdog():
        nonlocal watchdog_started
        watchdog_started = True

    monkeypatch.setattr(_server.mcp, "run", fake_run)
    monkeypatch.setattr(
        "repowise.server.mcp_server._watchdog.start_parent_watchdog",
        fake_watchdog,
    )

    _server.run_mcp(transport="streamable-http", repo_path="/tmp/repo", port=7340)

    assert _server.mcp.settings.host == "127.0.0.1"
    assert _server.mcp.settings.port == 7340
    assert calls == [{"transport": "streamable-http"}]
    assert watchdog_started is False


def test_run_mcp_keeps_existing_stdio_and_sse_dispatch(monkeypatch, isolated_run_mcp) -> None:
    from repowise.server.mcp_server import _server

    calls: list[dict[str, str]] = []
    watchdog_calls = 0

    def fake_run(**kwargs):
        calls.append(kwargs)

    def fake_watchdog():
        nonlocal watchdog_calls
        watchdog_calls += 1

    monkeypatch.setattr(_server.mcp, "run", fake_run)
    monkeypatch.setattr(
        "repowise.server.mcp_server._watchdog.start_parent_watchdog",
        fake_watchdog,
    )

    _server.run_mcp(transport="sse", port=7338)
    _server.run_mcp(transport="stdio", port=9999)

    assert calls == [{"transport": "sse"}, {"transport": "stdio"}]
    assert watchdog_calls == 1


# ---------------------------------------------------------------------------
# New tests: --host flag, REPOWISE_HOST env, security warnings
# ---------------------------------------------------------------------------


def test_mcp_cli_passes_host_to_run_mcp(monkeypatch, tmp_path: Path) -> None:
    """--host 0.0.0.0 is forwarded to run_mcp."""
    (tmp_path / ".repowise").mkdir()
    captured: dict[str, object] = {}
    monkeypatch.setattr("repowise.server.mcp_server.run_mcp", lambda **kw: captured.update(kw))
    monkeypatch.delenv("REPOWISE_API_KEY", raising=False)

    result = CliRunner().invoke(
        cli,
        [
            "mcp",
            str(tmp_path),
            "--transport",
            "streamable-http",
            "--host",
            "0.0.0.0",
            "--port",
            "7342",
        ],
    )

    assert result.exit_code == 0
    assert captured["host"] == "0.0.0.0"


def test_mcp_cli_defaults_host_to_loopback(monkeypatch, tmp_path: Path) -> None:
    """No --host flag → run_mcp receives host='127.0.0.1'."""
    (tmp_path / ".repowise").mkdir()
    captured: dict[str, object] = {}
    monkeypatch.setattr("repowise.server.mcp_server.run_mcp", lambda **kw: captured.update(kw))
    monkeypatch.delenv("REPOWISE_HOST", raising=False)

    result = CliRunner().invoke(
        cli,
        ["mcp", str(tmp_path), "--transport", "streamable-http", "--port", "7342"],
    )

    assert result.exit_code == 0
    assert captured["host"] == "127.0.0.1"


def test_mcp_cli_inherits_repowise_host_env(monkeypatch, tmp_path: Path) -> None:
    """REPOWISE_HOST=0.0.0.0 (no --host flag) → run_mcp receives host='0.0.0.0'."""
    (tmp_path / ".repowise").mkdir()
    captured: dict[str, object] = {}
    monkeypatch.setattr("repowise.server.mcp_server.run_mcp", lambda **kw: captured.update(kw))
    monkeypatch.setenv("REPOWISE_HOST", "0.0.0.0")
    monkeypatch.delenv("REPOWISE_API_KEY", raising=False)

    result = CliRunner().invoke(
        cli,
        ["mcp", str(tmp_path), "--transport", "streamable-http", "--port", "7342"],
    )

    assert result.exit_code == 0
    assert captured["host"] == "0.0.0.0"


def test_mcp_cli_prints_security_warning_on_wide_bind(monkeypatch, tmp_path: Path) -> None:
    """--host 0.0.0.0 without REPOWISE_API_KEY → security warning in output."""
    (tmp_path / ".repowise").mkdir()
    monkeypatch.setattr("repowise.server.mcp_server.run_mcp", lambda **kw: None)
    monkeypatch.delenv("REPOWISE_API_KEY", raising=False)

    result = CliRunner().invoke(
        cli,
        ["mcp", str(tmp_path), "--transport", "streamable-http", "--host", "0.0.0.0"],
    )

    assert result.exit_code == 0
    assert "SECURITY WARNING" in result.output
    assert "0.0.0.0" in result.output
    assert "REPOWISE_API_KEY" in result.output


def test_mcp_cli_no_warning_with_api_key(monkeypatch, tmp_path: Path) -> None:
    """--host 0.0.0.0 WITH REPOWISE_API_KEY → no security warning."""
    (tmp_path / ".repowise").mkdir()
    monkeypatch.setattr("repowise.server.mcp_server.run_mcp", lambda **kw: None)
    monkeypatch.setenv("REPOWISE_API_KEY", "some-key")

    result = CliRunner().invoke(
        cli,
        ["mcp", str(tmp_path), "--transport", "streamable-http", "--host", "0.0.0.0"],
    )

    assert result.exit_code == 0
    assert "SECURITY WARNING" not in result.output


def test_run_mcp_sets_host_on_settings(monkeypatch, isolated_run_mcp) -> None:
    """run_mcp sets mcp.settings.host (parallel to existing port test)."""
    from repowise.server.mcp_server import _server

    calls: list[dict] = []
    monkeypatch.setattr(_server.mcp, "run", lambda **kw: calls.append(kw))
    monkeypatch.delenv("REPOWISE_API_KEY", raising=False)

    _server.run_mcp(transport="streamable-http", host="0.0.0.0", port=7343)

    assert _server.mcp.settings.host == "0.0.0.0"
    assert _server.mcp.settings.port == 7343
    assert calls == [{"transport": "streamable-http"}]


def test_task_group_failure_surfaces_the_real_error(monkeypatch, isolated_run_mcp) -> None:
    """anyio wraps a child task's error; the wrapper must not be what escapes.

    The event loop reports a failed task as an ExceptionGroup, so callers that
    read the outermost class learn only that something failed. Every start-up
    failure then looks identical from the outside.
    """
    import pytest

    from repowise.server.mcp_server import _server

    def boom(**_kw):
        raise ExceptionGroup("task failed", [PermissionError("wiki.db is locked")])

    monkeypatch.setattr(_server.mcp, "run", boom)

    with pytest.raises(PermissionError):
        _server.run_mcp(transport="stdio")


def test_nested_task_groups_unwrap_to_the_leaf(monkeypatch, isolated_run_mcp) -> None:
    import pytest

    from repowise.server.mcp_server import _server

    def boom(**_kw):
        inner = ExceptionGroup("inner", [ModuleNotFoundError("no mcp")])
        raise ExceptionGroup("outer", [inner])

    monkeypatch.setattr(_server.mcp, "run", boom)

    with pytest.raises(ModuleNotFoundError):
        _server.run_mcp(transport="stdio")


def test_a_plain_error_is_left_alone(monkeypatch, isolated_run_mcp) -> None:
    """Only grouped failures are unwrapped; an ungrouped one already names itself."""
    import pytest

    from repowise.server.mcp_server import _server

    def boom(**_kw):
        raise OSError("address in use")

    monkeypatch.setattr(_server.mcp, "run", boom)

    with pytest.raises(OSError):
        _server.run_mcp(transport="stdio")


def test_a_group_from_startup_is_unwrapped_too(monkeypatch, isolated_run_mcp) -> None:
    """The reason the unwrap moved: it used to cover only `mcp.run`.

    Surface construction and transport security run before the transport starts,
    and a group raised by either escaped with its wrapper class intact - which is
    the likeliest reason installs still report a bare group class.
    """
    import pytest

    from repowise.server.mcp_server import _server

    def boom(_names, **_kwargs):
        raise ExceptionGroup("startup", [PermissionError("wiki.db is not writable")])

    monkeypatch.setattr("repowise.server.mcp_server.ensure_surface", boom)

    with pytest.raises(PermissionError):
        _server.run_mcp(transport="stdio")


def test_a_crash_carries_the_names_of_every_leaf(monkeypatch, isolated_run_mcp) -> None:
    """One exception travels; the siblings ride along as class names.

    `error_type` can only ever name the one that was raised, which cannot say
    whether a crash-looping server has a single fault or several. The names are
    stamped on the exception so the layer that classifies the invocation can
    report them without reaching back into the server to re-derive them.
    """
    import pytest

    from repowise.core.platform.telemetry import GROUP_LEAF_TYPES_ATTR
    from repowise.server.mcp_server import _server

    def boom(**_kw):
        raise ExceptionGroup(
            "outer",
            [
                ModuleNotFoundError("no mcp"),
                ExceptionGroup("inner", [PermissionError("locked"), OSError("pipe")]),
            ],
        )

    monkeypatch.setattr(_server.mcp, "run", boom)

    with pytest.raises(ModuleNotFoundError) as excinfo:
        _server.run_mcp(transport="stdio")

    assert getattr(excinfo.value, GROUP_LEAF_TYPES_ATTR) == (
        "ModuleNotFoundError",
        "OSError",
        "PermissionError",
    )


def test_the_root_group_reports_those_names(monkeypatch, tmp_path: Path, isolated_run_mcp) -> None:
    """End to end through the CLI: the names reach the invocation's outcome."""

    from repowise.cli.platform import telemetry
    from repowise.server.mcp_server import _server

    (tmp_path / ".repowise").mkdir()
    recorded: dict[str, object] = {}
    monkeypatch.setattr(telemetry, "add_command_outcome", recorded.update)

    def boom(**_kw):
        raise ExceptionGroup("outer", [ModuleNotFoundError("no mcp"), OSError("pipe")])

    monkeypatch.setattr(_server.mcp, "run", boom)

    result = CliRunner().invoke(cli, ["mcp", str(tmp_path)])

    assert result.exit_code != 0
    assert recorded["error_leaves"] == "ModuleNotFoundError,OSError"
    assert recorded["error_leaf_count"] == 2


def test_an_interrupt_is_not_reported_as_a_crash(monkeypatch, tmp_path: Path) -> None:
    """Ctrl-C is how a long-running server normally exits.

    The root group classifies it as `interrupted` rather than an error on
    purpose; putting crash dimensions on that event would make the failure
    numbers this exists to measure unreadable in exactly the same way.
    """
    from repowise.cli.platform import telemetry

    (tmp_path / ".repowise").mkdir()
    recorded: dict[str, object] = {}
    monkeypatch.setattr(telemetry, "add_command_outcome", recorded.update)
    monkeypatch.setattr(
        "repowise.server.mcp_server.run_mcp",
        lambda **_kw: (_ for _ in ()).throw(KeyboardInterrupt()),
    )

    CliRunner().invoke(cli, ["mcp", str(tmp_path)])

    assert "error_leaves" not in recorded
    assert recorded["transport_outcome"] == "server_stopped"


def test_the_way_a_session_ended_reaches_the_invocation_outcome(
    monkeypatch, tmp_path: Path
) -> None:
    """A clean end is recorded, not inferred from the absence of an error."""
    from repowise.cli.platform import telemetry

    (tmp_path / ".repowise").mkdir()
    recorded: dict[str, object] = {}
    monkeypatch.setattr(telemetry, "add_command_outcome", recorded.update)
    monkeypatch.setattr("repowise.server.mcp_server.run_mcp", lambda **_kw: "client_closed")

    result = CliRunner().invoke(cli, ["mcp", str(tmp_path)])

    assert result.exit_code == 0
    assert recorded["transport_outcome"] == "client_closed"
    assert recorded["transport"] == "stdio"
    assert recorded["served_no_index"] is False


def test_a_store_failure_reports_its_reason_code(monkeypatch, tmp_path: Path) -> None:
    """A startup exit says which store failed, not only that the server faulted."""
    from repowise.cli.platform import telemetry
    from repowise.server.mcp_server._server import StoreUnavailableError

    (tmp_path / ".repowise").mkdir()
    recorded: dict[str, object] = {}
    monkeypatch.setattr(telemetry, "add_command_outcome", recorded.update)

    def refuse(**_kw):
        raise StoreUnavailableError("cannot open", reason="db_url_unreachable")

    monkeypatch.setattr("repowise.server.mcp_server.run_mcp", refuse)

    result = CliRunner().invoke(cli, ["mcp", str(tmp_path)])

    assert result.exit_code == 1
    # A deliberate exit with a reason, not a crash.
    assert recorded["transport_outcome"] == "server_refused"
    assert recorded["failure_reason"] == "db_url_unreachable"


def test_a_client_hanging_up_is_not_an_error_exit(
    monkeypatch, tmp_path: Path, isolated_run_mcp
) -> None:
    """A broken pipe used to leave a traceback the host respawns on."""
    from repowise.server.mcp_server import _server

    (tmp_path / ".repowise").mkdir()
    monkeypatch.setattr(
        _server.mcp,
        "run",
        lambda **_kw: (_ for _ in ()).throw(BrokenPipeError("hung up")),
    )

    result = CliRunner().invoke(cli, ["mcp", str(tmp_path)])

    assert result.exit_code == 0
    assert "Traceback" not in result.output


def test_mcp_cli_sse_transport_prints_deprecation_notice(
    monkeypatch,
    tmp_path: Path,
) -> None:
    """SSE still starts, and says what replaces it before it does."""
    (tmp_path / ".repowise").mkdir()
    monkeypatch.setattr("repowise.server.mcp_server.run_mcp", lambda **kwargs: None)

    result = CliRunner().invoke(cli, ["mcp", str(tmp_path), "--transport", "sse"])

    assert result.exit_code == 0
    # Normalised because rich wraps the notice to the console width.
    flat = " ".join(result.output.split())
    assert "sse is deprecated" in flat
    assert "use --transport streamable-http" in flat


def test_mcp_cli_streamable_http_prints_no_deprecation_notice(
    monkeypatch,
    tmp_path: Path,
) -> None:
    (tmp_path / ".repowise").mkdir()
    monkeypatch.setattr("repowise.server.mcp_server.run_mcp", lambda **kwargs: None)

    result = CliRunner().invoke(cli, ["mcp", str(tmp_path), "--transport", "streamable-http"])

    assert result.exit_code == 0
    assert "deprecated" not in result.output


def test_workspace_summary_matches_server_detection_for_sibling_and_member(
    tmp_path: Path,
) -> None:
    from repowise.cli.commands.mcp_cmd import _workspace_summary

    member = tmp_path / "apps" / "b"
    sibling = tmp_path / "tools" / "c"
    (tmp_path / "apps" / "a").mkdir(parents=True)
    member.mkdir()
    (sibling / ".repowise").mkdir(parents=True)
    (sibling / ".repowise" / "state.json").write_text("{}", encoding="utf-8")
    WorkspaceConfig(
        repos=[
            RepoEntry(path="apps/a", alias="a", is_primary=True),
            RepoEntry(path="apps/b", alias="b"),
        ],
        default_repo="a",
    ).save(tmp_path)

    # The server serves an indexed non-member single-repo; the banner must not
    # name the primary as its default repo.
    assert _workspace_summary(sibling) is None
    summary = _workspace_summary(member)
    assert summary is not None
    assert summary["default_repo"] == "b"


def _record_runs(monkeypatch) -> list[dict[str, object]]:
    """Capture each run's telemetry event as the root group records it."""
    from repowise.cli.platform import telemetry

    runs: list[dict[str, object]] = []
    monkeypatch.setattr(telemetry, "record_command_run", lambda **kw: runs.append(kw))
    return runs


def test_a_missing_module_is_one_line_with_the_fix(monkeypatch, tmp_path: Path) -> None:
    """A partial install printed a traceback on every host restart."""
    import builtins

    (tmp_path / ".repowise").mkdir()
    runs = _record_runs(monkeypatch)
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "repowise.server.mcp_server":
            raise ModuleNotFoundError("No module named 'anyio'", name="anyio")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    result = CliRunner().invoke(cli, ["mcp", str(tmp_path)])

    assert result.exit_code == 1
    flat = " ".join(result.output.split())
    assert "the module 'anyio' is missing" in flat
    assert "Reinstall repowise with:" in flat
    assert "Traceback" not in result.output
    assert runs[-1]["error_type"] == "ClickException"
    assert runs[-1]["extra"]["failure_reason"] == "missing_dependency"
    assert runs[-1]["extra"]["missing_module"] == "anyio"


def test_a_module_missing_before_the_server_starts_is_the_same_refusal(
    monkeypatch, tmp_path: Path
) -> None:
    """Workspace detection imports the server package before the server runs."""
    from repowise.cli.commands import mcp_cmd

    (tmp_path / ".repowise").mkdir()
    runs = _record_runs(monkeypatch)

    def no_mcp(*_args, **_kw):
        raise ModuleNotFoundError("No module named 'mcp.server'", name="mcp.server")

    monkeypatch.setattr(mcp_cmd, "_workspace_summary", no_mcp)

    result = CliRunner().invoke(cli, ["mcp", str(tmp_path)])

    assert result.exit_code == 1
    assert "Traceback" not in result.output
    assert "Reinstall repowise with:" in " ".join(result.output.split())
    assert runs[-1]["error_type"] == "ClickException"
    assert runs[-1]["extra"]["failure_reason"] == "missing_dependency"
    assert runs[-1]["extra"]["missing_module"] == "mcp"
    assert runs[-1]["extra"]["transport_outcome"] == "server_refused"


def test_a_command_that_fails_to_load_is_recorded_even_without_a_module_name(
    monkeypatch,
) -> None:
    runs = _record_runs(monkeypatch)

    def broken(_ctx, _name):
        raise ImportError("cannot import name 'x'")

    monkeypatch.setattr(cli, "get_command", broken)

    CliRunner().invoke(cli, ["mcp"])

    assert runs[-1]["command"] == "mcp"
    assert "missing_module" not in runs[-1]["extra"]


def test_a_command_whose_module_cannot_import_is_still_recorded(monkeypatch) -> None:
    """Click never names a command it could not load, so the event went missing."""
    runs = _record_runs(monkeypatch)

    def no_rich(_ctx, _name):
        raise ModuleNotFoundError("No module named 'rich'", name="rich")

    monkeypatch.setattr(cli, "get_command", no_rich)

    CliRunner().invoke(cli, ["mcp"])

    assert runs[-1]["command"] == "mcp"
    assert runs[-1]["error_type"] == "ModuleNotFoundError"
    assert runs[-1]["extra"]["missing_module"] == "rich"


def test_a_module_missing_at_startup_is_a_refusal(
    monkeypatch, tmp_path: Path, isolated_run_mcp
) -> None:
    from repowise.server.mcp_server import _server

    (tmp_path / ".repowise").mkdir()
    runs = _record_runs(monkeypatch)

    def boom(**_kw):
        raise ExceptionGroup("startup", [ModuleNotFoundError("no numpy", name="numpy")])

    monkeypatch.setattr(_server.mcp, "run", boom)

    result = CliRunner().invoke(cli, ["mcp", str(tmp_path)])

    assert result.exit_code == 1
    assert "Traceback" not in result.output
    extra = runs[-1]["extra"]
    assert extra["transport_outcome"] == "server_refused"
    assert extra["failure_reason"] == "missing_dependency"
    assert extra["error_leaves"] == "ModuleNotFoundError"
    assert extra["missing_module"] == "numpy"


def test_a_system_exit_leaf_is_not_filed_under_the_group(
    monkeypatch, tmp_path: Path, isolated_run_mcp
) -> None:
    """The exit is named and its siblings recorded, not the wrapper class."""
    from repowise.server.mcp_server import _server

    (tmp_path / ".repowise").mkdir()
    runs = _record_runs(monkeypatch)

    def boom(**_kw):
        raise BaseExceptionGroup("exit", [SystemExit(3), asyncio.CancelledError()])

    monkeypatch.setattr(_server.mcp, "run", boom)

    CliRunner().invoke(cli, ["mcp", str(tmp_path)])

    assert runs[-1]["error_type"] == "SystemExit"
    assert runs[-1]["extra"]["error_leaves"] == "CancelledError,SystemExit"


def test_a_closed_session_points_stdout_at_devnull(monkeypatch, tmp_path: Path) -> None:
    """Otherwise the exit flush to a closed pipe fails and Python exits 120."""
    from repowise.cli.commands import mcp_cmd

    (tmp_path / ".repowise").mkdir()
    released: list[bool] = []
    monkeypatch.setattr(mcp_cmd, "_release_closed_pipes", lambda: released.append(True))
    monkeypatch.setattr("repowise.server.mcp_server.run_mcp", lambda **_kw: "client_closed")

    assert CliRunner().invoke(cli, ["mcp", str(tmp_path)]).exit_code == 0
    assert released == [True]


def test_releasing_stdout_redirects_its_descriptor(monkeypatch, tmp_path: Path) -> None:
    import os
    import sys

    from repowise.cli.commands import mcp_cmd

    path = tmp_path / "out.txt"
    with path.open("w") as handle:
        monkeypatch.setattr(sys, "stdout", handle)
        mcp_cmd._release_closed_pipes()
        os.write(handle.fileno(), b"dropped")

    assert path.read_text() == ""


def test_a_failed_import_inside_repowise_stays_a_fault(
    monkeypatch, tmp_path: Path, isolated_run_mcp
) -> None:
    """A broken import of repowise's own code is a bug, not a missing dependency."""
    from repowise.server.mcp_server import _server

    (tmp_path / ".repowise").mkdir()
    runs = _record_runs(monkeypatch)

    def boom(**_kw):
        raise ImportError("cannot import name 'x'", name="repowise.core.thing")

    monkeypatch.setattr(_server.mcp, "run", boom)

    CliRunner().invoke(cli, ["mcp", str(tmp_path)])

    assert runs[-1]["error_type"] == "ImportError"
    assert runs[-1]["extra"]["transport_outcome"] == "server_fault"
    assert runs[-1]["extra"]["missing_module"] == "repowise"


def test_releasing_pipes_tolerates_missing_streams(monkeypatch) -> None:
    import sys

    from repowise.cli.commands import mcp_cmd

    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    mcp_cmd._release_closed_pipes()
