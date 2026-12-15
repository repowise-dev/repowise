"""``repowise doctor`` checks that each agent's repowise MCP entry can start.

A host starts the server by running the entry's ``command``. When that is a
bare ``repowise`` that is not on PATH, or a pinned path that is gone, the agent
starts without repowise, so the row must not say "wired up".

Home is redirected for every test: the agent configs read here live under it.
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest
from rich.console import Console

from repowise.cli import mcp_config, update_check
from repowise.cli.commands import doctor_cmd
from repowise.cli.commands.doctor_cmd.repo_checks import _agent_target_checks


@pytest.fixture
def repo(tmp_path_factory, monkeypatch) -> Path:
    home = tmp_path_factory.mktemp("doctor_home")
    repo_path = tmp_path_factory.mktemp("doctor_repo")
    for var in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(var, str(home))
    monkeypatch.setenv("HOMEDRIVE", home.drive or "")
    monkeypatch.setenv("HOMEPATH", str(home)[len(home.drive) :])
    monkeypatch.setattr(Path, "home", lambda: home)
    (repo_path / ".repowise").mkdir()
    return repo_path


def _off_path(monkeypatch) -> None:
    """Nothing resolves on PATH except a pinned path that exists."""
    monkeypatch.setattr(
        "shutil.which",
        lambda name: name if ("/" in name or "\\" in name) and Path(name).exists() else None,
    )


def _row(repo: Path, agent: str):
    checks, _ = _agent_target_checks(repo)
    return next(c for c in checks if c.name == f"Agent: {agent}")


def _write_vscode(repo: Path, command: str) -> None:
    path = repo / ".vscode" / "mcp.json"
    path.parent.mkdir()
    entry = {"type": "stdio", "command": command, "args": ["mcp", ".", "--transport", "stdio"]}
    path.write_text(json.dumps({"servers": {"repowise": entry}}), encoding="utf-8")


def test_a_bare_command_off_path_is_a_warning_with_the_fix(repo: Path, monkeypatch) -> None:
    _write_vscode(repo, "repowise")
    _off_path(monkeypatch)
    monkeypatch.setattr(
        update_check, "path_fix", lambda script="repowise": "run `uv tool update-shell`"
    )

    row = _row(repo, "vscode")

    assert row.level == "warn"
    assert row.ok is True  # a warning never fails the run
    assert "wired up" not in row.detail
    assert "launches `repowise`, which is not on PATH" in row.detail
    assert "To fix, run `uv tool update-shell`" in row.detail


def test_a_command_that_resolves_stays_wired_up(repo: Path, monkeypatch) -> None:
    _write_vscode(repo, "repowise")
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")

    row = _row(repo, "vscode")

    assert row.level == "ok"
    assert row.detail.startswith("wired up")


def test_opencode_reads_the_command_from_its_list(repo: Path, monkeypatch) -> None:
    path = repo / "opencode.json"
    entry = {"type": "local", "command": ["repowise", "mcp", ".", "--transport", "stdio"]}
    path.write_text(json.dumps({"mcp": {"repowise": entry}}), encoding="utf-8")
    _off_path(monkeypatch)

    row = _row(repo, "opencode")

    assert row.level == "warn"
    assert "launches `repowise`, which is not on PATH" in row.detail


def test_a_gone_pin_in_a_user_file_is_a_hand_edit(repo: Path, monkeypatch) -> None:
    gone = (repo.parent / "deleted-venv" / "bin" / "repowise").as_posix()
    path = Path.home() / ".cursor" / "mcp.json"
    path.parent.mkdir(parents=True)
    entry = {"command": gone, "args": ["mcp", "--transport", "stdio"]}
    path.write_text(json.dumps({"mcpServers": {"repowise": entry}}), encoding="utf-8")
    _off_path(monkeypatch)

    row = _row(repo, "cursor")

    assert row.level == "warn"
    assert f"launches `{gone}`, which is missing or cannot run" in row.detail
    assert "point it at an installed repowise" in row.detail
    assert row.fix is None  # repowise does not rewrite Cursor's user file


def test_a_gone_pin_in_a_repo_file_is_repointed_by_refresh(repo: Path, monkeypatch) -> None:
    _write_vscode(repo, (repo.parent / "deleted-venv" / "bin" / "repowise").as_posix())
    _off_path(monkeypatch)

    row = _row(repo, "vscode")

    assert row.level == "warn"
    assert row.fix == "repowise agents refresh"


def test_a_pin_from_the_other_os_is_judged_not_skipped(repo: Path, monkeypatch) -> None:
    other = "/old/venv/bin/repowise" if sys.platform == "win32" else "C:/old/repowise.exe"
    _write_vscode(repo, other)
    _off_path(monkeypatch)

    assert "which is missing or cannot run" in _row(repo, "vscode").detail


def test_a_missing_wrapper_is_not_given_repowise_path_advice(repo: Path, monkeypatch) -> None:
    path = repo / ".cursor" / "mcp.json"
    path.parent.mkdir()
    entry = {"command": "uvx", "args": ["repowise", "mcp", "."]}
    path.write_text(json.dumps({"mcpServers": {"repowise": entry}}), encoding="utf-8")
    _off_path(monkeypatch)

    detail = _row(repo, "cursor").detail

    assert "To fix, install `uvx` or put it on PATH." in detail


def test_a_file_the_target_already_reports_is_said_once(repo: Path, monkeypatch) -> None:
    """Codex reports its own required server that cannot start."""
    path = repo / ".codex" / "config.toml"
    path.parent.mkdir()
    path.write_text(
        '[mcp_servers.repowise]\ncommand = "repowise"\nargs = ["mcp", "."]\nrequired = true\n',
        encoding="utf-8",
    )
    _off_path(monkeypatch)

    row = _row(repo, "codex")

    assert row.detail.count(str(path)) == 1
    assert "Codex will not start" in row.detail


@pytest.mark.parametrize(
    "entry",
    [
        {"command": "repowise", "args": ["mcp", "."], "disabled": True},
        {"command": "${workspaceFolder}/.venv/bin/repowise", "args": ["mcp", "."]},
        {"command": "./bin/repowise", "args": ["mcp", "."]},
    ],
    ids=["disabled", "host-variable", "relative"],
)
def test_entries_only_the_host_can_resolve_are_not_judged(
    repo: Path, monkeypatch, entry: dict
) -> None:
    path = repo / ".cursor" / "mcp.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"mcpServers": {"repowise": entry}}), encoding="utf-8")
    _off_path(monkeypatch)

    assert "cannot start" not in _row(repo, "cursor").detail


# ---------------------------------------------------------------------------
# The PATH fix follows the install method
# ---------------------------------------------------------------------------


def _env(tmp_path: Path, monkeypatch, marker: str | None, *, venv: bool) -> Path:
    prefix = tmp_path / "env"
    prefix.mkdir()
    if marker:
        (prefix / marker).write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path / "base") if venv else str(prefix))
    # tmp_path sits under the temp dir, which reads as a throwaway uvx run.
    monkeypatch.setattr(mcp_config, "_looks_transient", lambda _p: False)
    return prefix


def test_a_uv_tool_install_is_fixed_by_update_shell(tmp_path, monkeypatch) -> None:
    _env(tmp_path, monkeypatch, "uv-receipt.toml", venv=True)
    fix = update_check.path_fix()
    assert fix.startswith("run `uv tool update-shell`")
    assert "env" not in fix  # never the tool's private environment


def test_a_pipx_install_is_fixed_by_ensurepath(tmp_path, monkeypatch) -> None:
    _env(tmp_path, monkeypatch, "pipx_metadata.json", venv=True)
    assert update_check.path_fix().startswith("run `pipx ensurepath`")


def test_a_uvx_run_is_told_to_install(tmp_path, monkeypatch) -> None:
    _env(tmp_path, monkeypatch, None, venv=True)
    monkeypatch.setattr(mcp_config, "_looks_transient", lambda _p: True)
    assert update_check.path_fix().startswith("install it with `uv tool install repowise`")


def test_a_venv_install_is_activated_or_added(tmp_path, monkeypatch) -> None:
    prefix = _env(tmp_path, monkeypatch, None, venv=True)
    fix = update_check.path_fix()
    assert fix.startswith(f"activate the virtual environment at {prefix.as_posix()}")
    assert "to PATH" in fix


# ---------------------------------------------------------------------------
# The CLI version row
# ---------------------------------------------------------------------------


def _version_row(monkeypatch, resolved: str | None) -> str:
    check = update_check.UpdateCheck(
        current_version="0.63.0",
        latest_version=None,
        resolved_executable=resolved,
        running_executable="/opt/tools/repowise",
        python="/usr/bin/python",
        update_available=None,
        suggested_command="uv tool upgrade repowise",
        install_hint="uv tool",
    )
    buf = io.StringIO()
    monkeypatch.setattr(doctor_cmd.advisories, "console", Console(file=buf, width=300))
    monkeypatch.setattr(update_check, "get_cli_update_check", lambda *a, **k: check)
    monkeypatch.setattr(update_check, "path_fix", lambda script="repowise": "run `pipx ensurepath`")
    doctor_cmd._print_cli_version_status()
    return buf.getvalue()


def test_off_path_cli_is_a_warning_with_the_fix(monkeypatch) -> None:
    out = _version_row(monkeypatch, None)
    assert "WARN" in out and "OK" not in out
    assert "not on PATH" in out and "path not on PATH" not in out
    assert "To fix, run `pipx ensurepath`" in out


def test_on_path_cli_stays_ok(monkeypatch) -> None:
    out = _version_row(monkeypatch, "/usr/local/bin/repowise")
    assert "OK" in out and "WARN" not in out
    assert "path /usr/local/bin/repowise" in out
    assert "To fix" not in out
