"""PATH-hijack fix: per-user MCP registrations pin the running install.

Bare ``"command": "repowise"`` entries are resolved via PATH at session
start, so a shadow install (conda, old pip, pipx, uv tool) silently
hijacks the MCP server. Per-user config files now store the absolute path
of the install that ran ``init``. Repo-shared files (``.mcp.json``,
``.codex/config.toml``) intentionally keep the bare name — they may be
committed, and one contributor's absolute path would break every other
checkout.
"""

from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path

import pytest

from repowise.cli import mcp_config
from repowise.cli.editor_integrations import claude_config

_SUFFIX = ".exe" if sys.platform == "win32" else ""


def _fake_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point sys.executable at a fake venv with a repowise script beside it.

    pytest's tmp_path usually lives under the OS temp dir, which the
    transient-location check rejects — so the fake temp dir is moved away
    to keep the fake install eligible.
    """
    monkeypatch.setattr(
        "tempfile.gettempdir", lambda: str(tmp_path / "elsewhere-tmp")
    )
    bin_dir = tmp_path / "venv" / ("Scripts" if sys.platform == "win32" else "bin")
    bin_dir.mkdir(parents=True)
    fake_python = bin_dir / f"python{_SUFFIX}"
    fake_python.write_text("", encoding="utf-8")
    script = bin_dir / f"repowise{_SUFFIX}"
    script.write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "executable", str(fake_python))
    return script


# ---------------------------------------------------------------------------
# resolve_repowise_command
# ---------------------------------------------------------------------------


def test_resolves_script_next_to_interpreter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _fake_install(tmp_path, monkeypatch)

    resolved = mcp_config.resolve_repowise_command()

    assert resolved == str(script.resolve()).replace("\\", "/")


def test_falls_back_to_bare_name_when_script_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _fake_install(tmp_path, monkeypatch)
    script.unlink()

    assert mcp_config.resolve_repowise_command() == "repowise"


def test_falls_back_to_bare_name_under_temp_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_install(tmp_path, monkeypatch)
    # Re-point the temp dir back over the fake install: now it's transient.
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))

    assert mcp_config.resolve_repowise_command() == "repowise"


def test_falls_back_to_bare_name_in_uv_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "tempfile.gettempdir", lambda: str(tmp_path / "elsewhere-tmp")
    )
    bin_dir = (
        tmp_path
        / "uv"
        / "cache"
        / "archive-v0"
        / "xyz"
        / ("Scripts" if sys.platform == "win32" else "bin")
    )
    bin_dir.mkdir(parents=True)
    (bin_dir / f"repowise{_SUFFIX}").write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "executable", str(bin_dir / f"python{_SUFFIX}"))

    assert mcp_config.resolve_repowise_command() == "repowise"


# ---------------------------------------------------------------------------
# Per-user configs get the absolute command
# ---------------------------------------------------------------------------


def test_register_with_claude_code_pins_absolute_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(
        claude_config, "resolve_repowise_command", lambda: "/opt/venv/bin/repowise"
    )
    repo = tmp_path / "repo"
    repo.mkdir()

    settings_path = claude_config.register_with_claude_code(repo)
    assert settings_path is not None

    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    assert saved["mcpServers"]["repowise"]["command"] == "/opt/venv/bin/repowise"


def test_register_with_claude_desktop_pins_absolute_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(
        claude_config, "resolve_repowise_command", lambda: "/opt/venv/bin/repowise"
    )
    desktop_parent = tmp_path / "home" / "Library" / "Application Support" / "Claude"
    desktop_parent.mkdir(parents=True)
    repo = tmp_path / "repo"
    repo.mkdir()

    config_path = claude_config.register_with_claude_desktop(repo)
    assert config_path is not None

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["mcpServers"]["repowise"]["command"] == "/opt/venv/bin/repowise"


def test_reregistration_refreshes_stale_absolute_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A moved venv self-heals: the next registration overwrites the path."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    repo = tmp_path / "repo"
    repo.mkdir()

    monkeypatch.setattr(
        claude_config, "resolve_repowise_command", lambda: "/old/venv/bin/repowise"
    )
    claude_config.register_with_claude_code(repo)
    monkeypatch.setattr(
        claude_config, "resolve_repowise_command", lambda: "/new/venv/bin/repowise"
    )
    settings_path = claude_config.register_with_claude_code(repo)
    assert settings_path is not None

    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    assert saved["mcpServers"]["repowise"]["command"] == "/new/venv/bin/repowise"


# ---------------------------------------------------------------------------
# Repo-shared configs keep the bare name
# ---------------------------------------------------------------------------


def test_root_mcp_json_keeps_bare_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``.mcp.json`` may be committed — never bake in a machine-local path."""
    _fake_install(tmp_path, monkeypatch)  # absolute path IS resolvable...

    config_path = mcp_config.save_root_mcp_config(tmp_path)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["mcpServers"]["repowise"]["command"] == "repowise"  # ...but unused


def test_codex_config_keeps_bare_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_install(tmp_path, monkeypatch)

    config_path = mcp_config.save_codex_mcp_config(tmp_path)

    saved = tomllib.loads(config_path.read_text(encoding="utf-8"))
    assert saved["mcp_servers"]["repowise"]["command"] == "repowise"


# ---------------------------------------------------------------------------
# repo_shared_repowise_command
# ---------------------------------------------------------------------------

#: The real function; the unit conftest replaces the module attribute per test.
_REPO_SHARED = mcp_config.repo_shared_repowise_command


def test_repo_shared_keeps_the_bare_name_when_path_finds_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_install(tmp_path, monkeypatch)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    monkeypatch.delenv("CONDA_PREFIX", raising=False)
    monkeypatch.setattr("shutil.which", lambda _cmd: "/usr/local/bin/repowise")

    assert _REPO_SHARED() == "repowise"


def test_repo_shared_pins_when_path_finds_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _fake_install(tmp_path, monkeypatch)
    monkeypatch.setattr("shutil.which", lambda _cmd: None)

    assert _REPO_SHARED() == str(script.resolve()).replace("\\", "/")


def test_repo_shared_pins_when_only_an_activated_venv_puts_it_on_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _fake_install(tmp_path, monkeypatch)
    monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path / "venv"))
    monkeypatch.setattr("shutil.which", lambda _cmd: str(script))

    assert _REPO_SHARED() == str(script.resolve()).replace("\\", "/")


def test_repo_shared_stays_bare_without_a_script_to_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python"))
    monkeypatch.setattr("shutil.which", lambda _cmd: None)

    assert _REPO_SHARED() == "repowise"


def test_repo_shared_files_take_the_resolved_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.cli.agent_targets.targets import codex as codex_target

    monkeypatch.setattr(mcp_config, "repo_shared_repowise_command", lambda: "/opt/rw/repowise")

    entry = mcp_config.generate_mcp_config(tmp_path)["mcpServers"]["repowise"]
    assert entry["command"] == "/opt/rw/repowise"
    assert codex_target.server_table(tmp_path)["command"] == "/opt/rw/repowise"


def test_codex_hooks_follow_the_repo_shared_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.cli.agent_targets.targets import codex as codex_target

    pinned = (tmp_path / "bin" / "repowise-augment").as_posix()
    monkeypatch.setattr(mcp_config, "repo_shared_repowise_command", lambda _s="": pinned)
    hooks_path = tmp_path / ".codex" / "hooks.json"
    hooks_path.parent.mkdir()
    # An older install wrote the bare name; a user hook beside it is theirs.
    hooks_path.write_text(
        json.dumps(
            {
                "hooks": {
                    "SessionStart": [
                        {
                            "matcher": "startup|resume|clear",
                            "hooks": [
                                {"type": "command", "command": "repowise-augment --client codex"},
                                {"type": "command", "command": "repowise-augment --mine"},
                            ],
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )

    codex_target.write_hooks_config(tmp_path)

    text = hooks_path.read_text(encoding="utf-8")
    commands = [
        h["command"]
        for groups in json.loads(text)["hooks"].values()
        for g in groups
        for h in g["hooks"]
    ]
    assert f"{pinned} --client codex" in commands
    assert "repowise-augment --client codex" not in commands
    assert "repowise-augment --mine" in commands


def test_a_pinned_codex_hook_is_still_ours_and_resolves(tmp_path: Path) -> None:
    from repowise.core.owned_paths import unpinned_hook_command

    script = tmp_path / f"repowise-augment{_SUFFIX}"
    script.write_text("", encoding="utf-8")
    command = f"{script.as_posix()} --client codex"

    assert unpinned_hook_command(command) == "repowise-augment --client codex"
    assert mcp_config.hook_script_resolves(command, "repowise-augment")


def test_repo_shared_pins_when_only_an_activated_conda_env_puts_it_on_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _fake_install(tmp_path, monkeypatch)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    monkeypatch.setenv("CONDA_PREFIX", str(tmp_path / "venv"))
    monkeypatch.setattr("shutil.which", lambda _cmd: str(script))

    assert _REPO_SHARED() == str(script.resolve()).replace("\\", "/")


def test_a_hook_pinned_to_a_missing_path_does_not_resolve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shutil.which", lambda _cmd: "/usr/bin/repowise-augment")
    gone = f"{(tmp_path / 'gone' / 'repowise-augment').as_posix()} --client codex"

    assert not mcp_config.hook_script_resolves(gone, "repowise-augment")
