import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import click
import pytest

from repowise.cli import mcp_config
from repowise.cli.agent_adapters import codex as codex_adapter
from repowise.cli.editor_integrations import claude_config


def _repowise_entry(repo_path: Path) -> dict:
    return mcp_config.generate_mcp_config(repo_path)["mcpServers"]


# ---------------------------------------------------------------------------
# Codex project config
# ---------------------------------------------------------------------------


def test_generate_codex_mcp_server_config_uses_no_path_mcp(tmp_path: Path) -> None:
    server = mcp_config.generate_codex_mcp_server_config(tmp_path)

    assert server["command"] == "repowise"
    assert server["args"] == ["mcp"]
    assert server["cwd"] == str(tmp_path.resolve())


def test_save_codex_mcp_config_creates_project_config(tmp_path: Path) -> None:
    config_path = mcp_config.save_codex_mcp_config(tmp_path)

    assert config_path == tmp_path / ".codex" / "config.toml"
    saved = tomllib.loads(config_path.read_text(encoding="utf-8"))
    assert saved["mcp_servers"]["repowise"]["command"] == "repowise"
    assert saved["mcp_servers"]["repowise"]["args"] == ["mcp"]
    assert saved["mcp_servers"]["repowise"]["cwd"] == str(tmp_path.resolve())


def test_save_codex_mcp_config_merges_valid_existing_file(tmp_path: Path) -> None:
    config_path = tmp_path / ".codex" / "config.toml"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        'model = "gpt-5.5"\n\n[mcp_servers.other]\ncommand = "other"\n',
        encoding="utf-8",
    )

    mcp_config.save_codex_mcp_config(tmp_path)

    saved = tomllib.loads(config_path.read_text(encoding="utf-8"))
    assert saved["model"] == "gpt-5.5"
    assert saved["mcp_servers"]["other"]["command"] == "other"
    assert saved["mcp_servers"]["repowise"]["command"] == "repowise"


def test_save_codex_mcp_config_rejects_invalid_existing_file(tmp_path: Path) -> None:
    config_path = tmp_path / ".codex" / "config.toml"
    config_path.parent.mkdir(parents=True)
    original = 'model = "gpt-5.5"\nmodel = "duplicate"\n'
    config_path.write_text(original, encoding="utf-8")

    with pytest.raises(click.ClickException, match=re.escape(str(config_path))):
        mcp_config.save_codex_mcp_config(tmp_path)

    assert config_path.read_text(encoding="utf-8") == original


def test_save_codex_mcp_config_aborts_when_merge_would_duplicate_quoted_key(
    tmp_path: Path,
) -> None:
    # A quoted table spelling the bare-key regex can't match. The pre-write merge
    # validation must abort before producing a duplicate-key file, leaving the
    # user's config untouched.
    config_path = tmp_path / ".codex" / "config.toml"
    config_path.parent.mkdir(parents=True)
    original = '["mcp_servers"."repowise"]\ncommand = "stale"\n'
    config_path.write_text(original, encoding="utf-8")

    with pytest.raises(click.ClickException, match="invalid TOML"):
        mcp_config.save_codex_mcp_config(tmp_path)

    assert config_path.read_text(encoding="utf-8") == original


def test_save_codex_mcp_config_keeps_a_stored_bare_command(
    tmp_path: Path, monkeypatch, repowise_on_path
) -> None:
    config_path = tmp_path / ".codex" / "config.toml"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        '[mcp_servers.repowise]\ncommand = "repowise"\nargs = ["mcp"]\n',
        encoding="utf-8",
    )
    generated = (tmp_path / "venv" / "bin" / "repowise").as_posix()
    monkeypatch.setattr(
        mcp_config, "repo_shared_repowise_command", lambda script="repowise": generated
    )

    mcp_config.save_codex_mcp_config(tmp_path)

    saved = tomllib.loads(config_path.read_text(encoding="utf-8"))
    assert saved["mcp_servers"]["repowise"]["command"] == "repowise"


def test_save_codex_mcp_config_keeps_a_live_absolute_command(tmp_path: Path, monkeypatch) -> None:
    live = tmp_path / "user-install" / "repowise"
    live.parent.mkdir(parents=True)
    live.write_text("", encoding="utf-8")
    config_path = tmp_path / ".codex" / "config.toml"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        f'[mcp_servers.repowise]\ncommand = "{live.as_posix()}"\nargs = ["mcp"]\n',
        encoding="utf-8",
    )
    generated = (tmp_path / "venv" / "bin" / "repowise").as_posix()
    monkeypatch.setattr(
        mcp_config, "repo_shared_repowise_command", lambda script="repowise": generated
    )

    mcp_config.save_codex_mcp_config(tmp_path)

    saved = tomllib.loads(config_path.read_text(encoding="utf-8"))
    assert saved["mcp_servers"]["repowise"]["command"] == live.as_posix()


def test_save_codex_mcp_config_replaces_a_dead_absolute_command(
    tmp_path: Path, monkeypatch
) -> None:
    config_path = tmp_path / ".codex" / "config.toml"
    config_path.parent.mkdir(parents=True)
    dead = (tmp_path / "gone" / "repowise").as_posix()
    config_path.write_text(
        f'[mcp_servers.repowise]\ncommand = "{dead}"\nargs = ["mcp"]\n',
        encoding="utf-8",
    )
    generated = (tmp_path / "venv" / "bin" / "repowise").as_posix()
    monkeypatch.setattr(
        mcp_config, "repo_shared_repowise_command", lambda script="repowise": generated
    )

    mcp_config.save_codex_mcp_config(tmp_path)

    saved = tomllib.loads(config_path.read_text(encoding="utf-8"))
    assert saved["mcp_servers"]["repowise"]["command"] == generated


def test_generate_codex_hooks_config_uses_supported_events_only() -> None:
    config = mcp_config.generate_codex_hooks_config()
    hooks = config["hooks"]

    # UserPromptSubmit is retired: it registered an unmatched hook that fired on
    # every prompt and returned the byte-identical static block SessionStart had
    # already delivered.
    assert set(hooks) == {"SessionStart", "PostToolUse"}
    assert hooks["SessionStart"][0]["matcher"] == "startup|resume|clear"
    # Derived from the adapter, never spelled here: Codex calls its shell tool
    # `shell_command` on current releases and `Bash` on older ones, and a
    # matcher naming only `Bash` selects nothing on a current Codex while
    # looking exactly like a working one.
    assert hooks["PostToolUse"][0]["matcher"] == codex_adapter.SHELL_TOOL_MATCHER
    assert "shell_command" in hooks["PostToolUse"][0]["matcher"]
    assert hooks["PostToolUse"][1]["matcher"] == "apply_patch|Edit|Write"
    # 10, matching the Claude Code entries. 30 was an unreconciled ceiling
    # rather than a considered budget.
    assert [
        hook["timeout"]
        for entries in hooks.values()
        for entry in entries
        for hook in entry["hooks"]
    ] == [10] * 3


def test_save_codex_hooks_config_creates_hooks_json_and_feature_flag(
    tmp_path: Path,
) -> None:
    hooks_path = mcp_config.save_codex_hooks_config(tmp_path)

    assert hooks_path == tmp_path / ".codex" / "hooks.json"
    saved_hooks = json.loads(hooks_path.read_text(encoding="utf-8"))
    assert "PreToolUse" not in saved_hooks["hooks"]
    assert "UserPromptSubmit" not in saved_hooks["hooks"]
    assert saved_hooks["hooks"]["SessionStart"][0]["hooks"][0]["command"] == (
        "repowise-augment --client codex"
    )

    saved_config = tomllib.loads((tmp_path / ".codex" / "config.toml").read_text())
    assert saved_config["features"]["hooks"] is True
    assert "hooks" not in saved_config


def test_save_codex_hooks_config_merges_without_duplicates(tmp_path: Path) -> None:
    hooks_path = tmp_path / ".codex" / "hooks.json"
    hooks_path.parent.mkdir(parents=True)
    hooks_path.write_text(
        json.dumps(
            {
                "hooks": {
                    "SessionStart": [
                        {
                            "matcher": "startup",
                            "hooks": [{"type": "command", "command": "echo existing"}],
                        }
                    ]
                },
                "custom": {"preserved": True},
            }
        ),
        encoding="utf-8",
    )
    config_path = tmp_path / ".codex" / "config.toml"
    config_path.write_text("[features]\nfoo = true\n", encoding="utf-8")

    mcp_config.save_codex_hooks_config(tmp_path)
    mcp_config.save_codex_hooks_config(tmp_path)

    saved_hooks = json.loads(hooks_path.read_text(encoding="utf-8"))
    assert saved_hooks["custom"] == {"preserved": True}
    assert saved_hooks["hooks"]["SessionStart"][0]["matcher"] == "startup"
    repowise_commands = [
        hook["command"]
        for entries in saved_hooks["hooks"].values()
        for entry in entries
        for hook in entry["hooks"]
        if hook["command"] == "repowise-augment --client codex"
    ]
    assert len(repowise_commands) == 3

    saved_config = tomllib.loads(config_path.read_text(encoding="utf-8"))
    assert saved_config["features"]["foo"] is True
    assert saved_config["features"]["hooks"] is True


def _legacy_hooks_document() -> dict:
    """A ``.codex/hooks.json`` exactly as installs before the retirement wrote it."""
    return {
        "hooks": {
            "SessionStart": [
                {
                    "matcher": "startup|resume|clear",
                    "hooks": [
                        {
                            "type": "command",
                            "command": "repowise-augment --client codex",
                            "timeout": 30,
                            "statusMessage": "Loading repowise context...",
                        }
                    ],
                }
            ],
            "UserPromptSubmit": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": "repowise-augment --client codex",
                            "timeout": 30,
                            "statusMessage": "Loading repowise context...",
                        }
                    ]
                }
            ],
        }
    }


def _write_hooks(tmp_path: Path, document: dict) -> Path:
    hooks_path = tmp_path / ".codex" / "hooks.json"
    hooks_path.parent.mkdir(parents=True, exist_ok=True)
    hooks_path.write_text(json.dumps(document), encoding="utf-8")
    return hooks_path


def test_save_codex_hooks_config_retires_user_prompt_submit_in_place(
    tmp_path: Path,
) -> None:
    """The merge is additive, so retiring an event needs a migration to reach disk.

    Without one, every install that predates the retirement keeps firing a hook
    on every prompt forever: reinstalling appends nothing (the matcher is already
    ours) and reports success, so there is no repair a user could even attempt.
    """
    hooks_path = _write_hooks(tmp_path, _legacy_hooks_document())

    mcp_config.save_codex_hooks_config(tmp_path)

    saved = json.loads(hooks_path.read_text(encoding="utf-8"))["hooks"]
    assert "UserPromptSubmit" not in saved
    assert set(saved) == {"SessionStart", "PostToolUse"}


def test_save_codex_hooks_config_moves_shipped_timeout_but_not_a_user_raised_one(
    tmp_path: Path,
) -> None:
    """30 was ours and moves; anything else was a choice and stays."""
    document = _legacy_hooks_document()
    document["hooks"]["SessionStart"][0]["hooks"][0]["timeout"] = 120
    hooks_path = _write_hooks(tmp_path, document)

    mcp_config.save_codex_hooks_config(tmp_path)

    saved = json.loads(hooks_path.read_text(encoding="utf-8"))["hooks"]
    assert saved["SessionStart"][0]["hooks"][0]["timeout"] == 120
    assert [hook["timeout"] for entry in saved["PostToolUse"] for hook in entry["hooks"]] == [
        10,
        10,
    ]


def test_save_codex_hooks_config_migration_spares_a_user_hook_on_a_retired_event(
    tmp_path: Path,
) -> None:
    """We remove our command from ``UserPromptSubmit``, never the user's event."""
    document = _legacy_hooks_document()
    document["hooks"]["UserPromptSubmit"].append(
        {"hooks": [{"type": "command", "command": "echo mine"}]}
    )
    document["hooks"]["UserPromptSubmit"][0]["hooks"].append(
        {"type": "command", "command": "echo alongside"}
    )
    hooks_path = _write_hooks(tmp_path, document)

    mcp_config.save_codex_hooks_config(tmp_path)

    saved = json.loads(hooks_path.read_text(encoding="utf-8"))["hooks"]
    remaining = [hook["command"] for entry in saved["UserPromptSubmit"] for hook in entry["hooks"]]
    assert remaining == ["echo alongside", "echo mine"]


def test_save_codex_hooks_config_survives_shapes_we_did_not_write(tmp_path: Path) -> None:
    """A file the user owns can hold anything; the migration answers, never raises."""
    document = _legacy_hooks_document()
    document["hooks"]["SessionStart"][0]["hooks"].append({"type": "command", "command": 7})
    document["hooks"]["UserPromptSubmit"].append("not-an-entry")
    document["hooks"]["Whatever"] = "not-a-list"
    hooks_path = _write_hooks(tmp_path, document)

    mcp_config.save_codex_hooks_config(tmp_path)

    saved = json.loads(hooks_path.read_text(encoding="utf-8"))["hooks"]
    assert saved["Whatever"] == "not-a-list"
    assert saved["UserPromptSubmit"] == ["not-an-entry"]
    assert {"type": "command", "command": 7} in saved["SessionStart"][0]["hooks"]


def test_save_codex_hooks_config_rejects_invalid_existing_file(tmp_path: Path) -> None:
    hooks_path = tmp_path / ".codex" / "hooks.json"
    hooks_path.parent.mkdir(parents=True)
    original = '{\n  "hooks": {},\n}\n'
    hooks_path.write_text(original, encoding="utf-8")

    with pytest.raises(click.ClickException, match=re.escape(str(hooks_path))):
        mcp_config.save_codex_hooks_config(tmp_path)

    assert hooks_path.read_text(encoding="utf-8") == original


def test_codex_detection_requires_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("shutil.which", lambda _cmd: None)

    assert not mcp_config.is_codex_cli_installed()
    assert not mcp_config.is_codex_logged_in()


def test_codex_detection_uses_resolved_executable(monkeypatch: pytest.MonkeyPatch) -> None:
    codex_cmd = str(Path("tmp") / "codex.CMD")
    calls: list[list[str]] = []

    def fake_run(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args == [codex_cmd, "--version"]:
            return subprocess.CompletedProcess(args, 0, stdout="codex-cli 0.130.0", stderr="")
        if args == [codex_cmd, "login", "status"]:
            return subprocess.CompletedProcess(args, 0, stdout="Authenticated", stderr="")
        return subprocess.CompletedProcess(args, 1, stdout="", stderr="")

    monkeypatch.setattr("shutil.which", lambda cmd: codex_cmd if cmd == "codex" else None)
    monkeypatch.setattr("subprocess.run", fake_run)

    assert mcp_config.is_codex_cli_installed()
    assert mcp_config.is_codex_logged_in()
    assert [codex_cmd, "--version"] in calls
    assert [codex_cmd, "login", "status"] in calls


def test_codex_login_detection_uses_exit_code_not_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex_cmd = "codex"
    monkeypatch.setattr("shutil.which", lambda cmd: codex_cmd if cmd == "codex" else None)

    def fake_run(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args == [codex_cmd, "--version"]:
            return subprocess.CompletedProcess(args, 0, stdout="codex-cli 0.130.0", stderr="")
        if args == [codex_cmd, "login", "status"]:
            return subprocess.CompletedProcess(args, 0, stdout="Authenticated", stderr="")
        raise AssertionError(f"Unexpected args: {args}")

    monkeypatch.setattr("subprocess.run", fake_run)

    assert mcp_config.is_codex_logged_in()


def test_codex_login_detection_fails_on_nonzero_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex_cmd = "codex"
    monkeypatch.setattr("shutil.which", lambda cmd: codex_cmd if cmd == "codex" else None)

    def fake_run(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args == [codex_cmd, "--version"]:
            return subprocess.CompletedProcess(args, 0, stdout="codex-cli 0.130.0", stderr="")
        if args == [codex_cmd, "login", "status"]:
            return subprocess.CompletedProcess(args, 1, stdout="Logged in cached text", stderr="")
        raise AssertionError(f"Unexpected args: {args}")

    monkeypatch.setattr("subprocess.run", fake_run)

    assert not mcp_config.is_codex_logged_in()


# ---------------------------------------------------------------------------
# Root .mcp.json
# ---------------------------------------------------------------------------


def test_save_root_mcp_config_creates_missing_file(tmp_path: Path) -> None:
    config_path = mcp_config.save_root_mcp_config(tmp_path)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert "repowise" in saved["mcpServers"]


def test_save_root_mcp_config_merges_valid_existing_file(tmp_path: Path) -> None:
    config_path = tmp_path / ".mcp.json"
    config_path.write_text(
        json.dumps(
            {
                "mcpServers": {"other": {"command": "other"}},
                "custom": {"preserved": True},
            }
        ),
        encoding="utf-8",
    )

    mcp_config.save_root_mcp_config(tmp_path)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["mcpServers"]["other"] == {"command": "other"}
    assert "repowise" in saved["mcpServers"]
    assert saved["custom"] == {"preserved": True}


def test_save_root_mcp_config_rejects_invalid_existing_file(tmp_path: Path) -> None:
    config_path = tmp_path / ".mcp.json"
    original = '{\n  "mcpServers": {},\n}\n'
    config_path.write_text(original, encoding="utf-8")

    with pytest.raises(click.ClickException, match=re.escape(str(config_path))):
        mcp_config.save_root_mcp_config(tmp_path)

    assert config_path.read_text(encoding="utf-8") == original


def test_merge_mcp_entry_creates_missing_file(tmp_path: Path) -> None:
    config_path = tmp_path / "settings.json"

    assert mcp_config.merge_mcp_entry(config_path, _repowise_entry(tmp_path))

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert "repowise" in saved["mcpServers"]


def test_merge_mcp_entry_merges_valid_existing_file(tmp_path: Path) -> None:
    config_path = tmp_path / "settings.json"
    config_path.write_text(
        json.dumps(
            {
                "mcpServers": {"existing": {"command": "existing"}},
                "permissions": {"allow": ["Bash(git status:*)"]},
            }
        ),
        encoding="utf-8",
    )

    assert mcp_config.merge_mcp_entry(config_path, _repowise_entry(tmp_path))

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["mcpServers"]["existing"] == {"command": "existing"}
    assert "repowise" in saved["mcpServers"]
    assert saved["permissions"] == {"allow": ["Bash(git status:*)"]}


def test_merge_mcp_entry_rejects_invalid_existing_file(tmp_path: Path) -> None:
    config_path = tmp_path / "settings.json"
    original = '{\n  "permissions": {},\n}\n'
    config_path.write_text(original, encoding="utf-8")

    with pytest.raises(click.ClickException, match=re.escape(str(config_path))):
        mcp_config.merge_mcp_entry(config_path, _repowise_entry(tmp_path))

    assert config_path.read_text(encoding="utf-8") == original


# ---------------------------------------------------------------------------
# Re-registration must not wipe user-added per-server keys (issue #307)
# ---------------------------------------------------------------------------


def test_merge_mcp_entry_preserves_user_env_block(tmp_path: Path) -> None:
    """A user-added ``env`` block (BYOK keys) survives re-registration."""
    config_path = tmp_path / "settings.json"
    config_path.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "repowise": {
                        "command": "old-command",
                        "args": ["stale"],
                        "env": {"OPENAI_API_KEY": "sk-secret"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    assert mcp_config.merge_mcp_entry(config_path, _repowise_entry(tmp_path))

    repowise = json.loads(config_path.read_text(encoding="utf-8"))["mcpServers"]["repowise"]
    # User env preserved...
    assert repowise["env"] == {"OPENAI_API_KEY": "sk-secret"}
    # ...while generated fields are refreshed to the current values.
    assert repowise["command"] == "repowise"
    assert repowise["args"][:2] == ["mcp", str(tmp_path.resolve()).replace("\\", "/")]


def test_save_root_mcp_config_preserves_user_env_block(tmp_path: Path) -> None:
    """``.mcp.json`` re-write keeps a user ``env`` block on the repowise entry."""
    config_path = tmp_path / ".mcp.json"
    config_path.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "repowise": {
                        "command": "old-command",
                        "args": ["stale"],
                        "env": {"DEEPSEEK_API_KEY": "dk-secret"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    mcp_config.save_root_mcp_config(tmp_path)

    repowise = json.loads(config_path.read_text(encoding="utf-8"))["mcpServers"]["repowise"]
    assert repowise["env"] == {"DEEPSEEK_API_KEY": "dk-secret"}
    assert repowise["command"] == "repowise"


def test_rewrite_replaces_an_older_description(tmp_path: Path) -> None:
    """Only the description differs: the next write still lands it, beside the user's keys."""
    config_path = tmp_path / ".mcp.json"
    current = _repowise_entry(tmp_path)["repowise"]
    stored = {**current, "description": "older text", "env": {"K": "v"}}
    config_path.write_text(json.dumps({"mcpServers": {"repowise": stored}}), encoding="utf-8")

    mcp_config.save_root_mcp_config(tmp_path)

    repowise = json.loads(config_path.read_text(encoding="utf-8"))["mcpServers"]["repowise"]
    assert repowise == {**current, "env": {"K": "v"}}


def test_save_root_mcp_config_keeps_a_stored_bare_command(
    tmp_path: Path, monkeypatch, repowise_on_path
) -> None:
    config_path = tmp_path / ".mcp.json"
    config_path.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "repowise": {
                        "command": "repowise",
                        "args": ["mcp", "old"],
                        "env": {"DEEPSEEK_API_KEY": "dk-secret"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    generated = (tmp_path / "venv" / "bin" / "repowise").as_posix()
    monkeypatch.setattr(
        mcp_config, "repo_shared_repowise_command", lambda script="repowise": generated
    )

    mcp_config.save_root_mcp_config(tmp_path)

    repowise = json.loads(config_path.read_text(encoding="utf-8"))["mcpServers"]["repowise"]
    assert repowise["command"] == "repowise"
    assert repowise["env"] == {"DEEPSEEK_API_KEY": "dk-secret"}


def test_save_root_mcp_config_keeps_a_live_absolute_command(tmp_path: Path, monkeypatch) -> None:
    live = tmp_path / "user-install" / "repowise"
    live.parent.mkdir(parents=True)
    live.write_text("", encoding="utf-8")
    config_path = tmp_path / ".mcp.json"
    config_path.write_text(
        json.dumps({"mcpServers": {"repowise": {"command": live.as_posix(), "args": ["mcp"]}}}),
        encoding="utf-8",
    )
    generated = (tmp_path / "venv" / "bin" / "repowise").as_posix()
    monkeypatch.setattr(
        mcp_config, "repo_shared_repowise_command", lambda script="repowise": generated
    )

    mcp_config.save_root_mcp_config(tmp_path)

    repowise = json.loads(config_path.read_text(encoding="utf-8"))["mcpServers"]["repowise"]
    assert repowise["command"] == live.as_posix()


def test_save_root_mcp_config_replaces_a_dead_absolute_command(tmp_path: Path, monkeypatch) -> None:
    config_path = tmp_path / ".mcp.json"
    dead = (tmp_path / "gone" / "repowise").as_posix()
    config_path.write_text(
        json.dumps({"mcpServers": {"repowise": {"command": dead, "args": ["mcp"]}}}),
        encoding="utf-8",
    )
    generated = (tmp_path / "venv" / "bin" / "repowise").as_posix()
    monkeypatch.setattr(
        mcp_config, "repo_shared_repowise_command", lambda script="repowise": generated
    )

    mcp_config.save_root_mcp_config(tmp_path)

    repowise = json.loads(config_path.read_text(encoding="utf-8"))["mcpServers"]["repowise"]
    assert repowise["command"] == generated


def test_vscode_extension_writes_the_cli_description() -> None:
    """The extension and ``repowise init`` write one entry, so neither rewrites the other's."""
    source = Path(__file__).parents[3] / "packages" / "vscode" / "src" / "features" / "mcp.ts"
    description = mcp_config.generate_mcp_config(None)["mcpServers"]["repowise"]["description"]
    text = source.read_text(encoding="utf-8")
    pattern = r"const MCP_DESCRIPTION =\s*" + re.escape(json.dumps(description)) + ";"
    assert re.search(pattern, text)
    assert "description: MCP_DESCRIPTION" in text


# ---------------------------------------------------------------------------
# install_claude_code_hooks — fresh installs
# ---------------------------------------------------------------------------


def _repowise_entries(saved: dict, event: str) -> list:
    """``(matcher, command)`` for the repowise hooks registered on *event*."""
    return [
        (entry.get("matcher"), h["command"])
        for entry in saved["hooks"].get(event, [])
        for h in entry["hooks"]
        if "repowise" in h.get("command", "")
    ]


#: What a fresh install puts under PostToolUse: the augment entry, and the
#: capture prompt's shell entry, which ships on.
_INSTALLED_POST = [
    (claude_config._AUGMENT_MATCHER, claude_config._augment_hook_command()),
    (claude_config._CAPTURE_MATCHER, claude_config._capture_hook_command()),
]


def _post_repowise_entries(saved: dict) -> list:
    return _repowise_entries(saved, "PostToolUse")


def _session_start_repowise_entries(saved: dict) -> list:
    return _repowise_entries(saved, "SessionStart")


def test_install_claude_code_hooks_creates_missing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fresh install: a PostToolUse entry plus the SessionStart context hook.
    Enrichment routes through a single PostToolUse matcher; PreToolUse is
    intentionally absent because it can't see actual result counts."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    settings_path = claude_config.install_claude_code_hooks()

    assert settings_path == tmp_path / ".claude" / "settings.json"
    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    assert "PreToolUse" not in saved["hooks"]
    assert _post_repowise_entries(saved) == _INSTALLED_POST
    assert _session_start_repowise_entries(saved) == [
        ("startup|resume|clear", claude_config._augment_hook_command())
    ]
    assert _repowise_entries(saved, "SubagentStart") == [
        (claude_config._SUBAGENT_START_MATCHER, claude_config._augment_hook_command())
    ]
    assert _repowise_entries(saved, "PostToolUseFailure") == [
        (claude_config._FAILURE_MATCHER, claude_config._augment_hook_command())
    ]


def test_install_then_uninstall_removes_subagent_start_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    settings_path = claude_config.install_claude_code_hooks()
    installed = json.loads(settings_path.read_text(encoding="utf-8"))
    assert _repowise_entries(installed, "SubagentStart")

    assert claude_config.uninstall_claude_code_augment_hooks() is True
    uninstalled = json.loads(settings_path.read_text(encoding="utf-8"))
    assert "SubagentStart" not in uninstalled.get("hooks", {})


def test_the_failure_matcher_covers_only_tools_that_take_a_path() -> None:
    """A Bash failure is a command line, not a path, and would wake the hook
    for a question this surface cannot answer."""
    matched = set(claude_config._FAILURE_MATCHER.split("|"))
    assert matched == {"Read", "Edit", "Write", "Grep", "Glob", "NotebookEdit"}
    assert "Bash" not in matched and "PowerShell" not in matched


def test_install_claude_code_hooks_preserves_user_pretool_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """User-defined PreToolUse hooks (non-repowise) are never touched."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(
        json.dumps(
            {
                "permissions": {"allow": ["Bash(git status:*)"]},
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Read",
                            "hooks": [{"type": "command", "command": "echo read"}],
                        }
                    ]
                },
            }
        ),
        encoding="utf-8",
    )

    assert claude_config.install_claude_code_hooks() == settings_path

    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    assert saved["permissions"] == {"allow": ["Bash(git status:*)"]}
    # User's PreToolUse Read hook stays intact.
    assert saved["hooks"]["PreToolUse"][0]["matcher"] == "Read"
    assert saved["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "echo read"
    # PostToolUse now has the repowise hook.
    assert _post_repowise_entries(saved) == _INSTALLED_POST


# ---------------------------------------------------------------------------
# install_claude_code_hooks — migrating existing repowise installs
# ---------------------------------------------------------------------------


def test_install_claude_code_hooks_migrates_pre_0_6_1_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pre-0.6.1 entries used the legacy ``repowise augment`` Click command.
    Installer should drop the PreToolUse repowise entry entirely (the new
    design moves enrichment to PostToolUse) and rewrite + widen the
    PostToolUse entry to ``Bash|Grep|Glob|Read|Edit|Write`` with ``repowise-augment``."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Grep|Glob",
                            "hooks": [{"type": "command", "command": "repowise augment"}],
                        }
                    ],
                    "PostToolUse": [
                        {
                            "matcher": "Bash",
                            "hooks": [{"type": "command", "command": "repowise augment"}],
                        }
                    ],
                }
            }
        ),
        encoding="utf-8",
    )

    assert claude_config.install_claude_code_hooks() == settings_path

    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    assert "PreToolUse" not in saved["hooks"]
    assert _post_repowise_entries(saved) == _INSTALLED_POST


def test_install_claude_code_hooks_migrates_pre_0_6_2_matcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """0.6.1 entries had ``repowise-augment`` already but kept matcher=Bash.
    The matcher should widen to ``Bash|Grep|Glob|Read|Edit|Write`` so the same hook covers
    Grep/Glob enrichment too."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Grep|Glob",
                            "hooks": [{"type": "command", "command": "repowise-augment"}],
                        }
                    ],
                    "PostToolUse": [
                        {
                            "matcher": "Bash",
                            "hooks": [{"type": "command", "command": "repowise-augment"}],
                        }
                    ],
                }
            }
        ),
        encoding="utf-8",
    )

    assert claude_config.install_claude_code_hooks() == settings_path

    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    assert "PreToolUse" not in saved["hooks"]
    assert _post_repowise_entries(saved) == _INSTALLED_POST


def test_install_claude_code_hooks_idempotent_on_current_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Running install twice should leave settings.json in the same shape."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    claude_config.install_claude_code_hooks()
    first = (tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8")
    claude_config.install_claude_code_hooks()
    second = (tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8")
    assert first == second


# ---------------------------------------------------------------------------
# migrate_claude_code_hooks — self-heal path
# ---------------------------------------------------------------------------


def test_migrate_claude_code_hooks_handles_full_legacy_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Self-heal on a pre-0.6.1 settings.json: drop PreToolUse repowise
    entry, migrate command + matcher on PostToolUse, write back."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Grep|Glob",
                            "hooks": [{"type": "command", "command": "repowise augment"}],
                        }
                    ],
                    "PostToolUse": [
                        {
                            "matcher": "Bash",
                            "hooks": [{"type": "command", "command": "repowise augment"}],
                        }
                    ],
                }
            }
        ),
        encoding="utf-8",
    )

    assert claude_config.migrate_claude_code_hooks() is True

    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    assert "PreToolUse" not in saved["hooks"]
    assert _post_repowise_entries(saved) == _INSTALLED_POST

    # Idempotent: a second run finds nothing to do.
    assert claude_config.migrate_claude_code_hooks() is False


@pytest.mark.parametrize(
    "legacy_matcher",
    ["Bash|Grep|Glob", "Bash|Grep|Glob|Read|Edit|Write"],
)
def test_migrate_claude_code_hooks_widens_legacy_matchers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, legacy_matcher: str
) -> None:
    """Pre-read-intelligence installs used ``Bash|Grep|Glob``; pre-PowerShell
    installs lacked the PowerShell tool. Both widen to the current matcher."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(
        json.dumps(
            {
                "hooks": {
                    "PostToolUse": [
                        {
                            "matcher": legacy_matcher,
                            "hooks": [{"type": "command", "command": "repowise-augment"}],
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )

    assert claude_config.migrate_claude_code_hooks() is True
    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    assert _post_repowise_entries(saved) == _INSTALLED_POST


def test_migrate_claude_code_hooks_never_widens_user_matcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A legacy matcher whose hook list contains a user hook is left alone."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(
        json.dumps(
            {
                "hooks": {
                    # Commands are already in the guarded shape, so the only
                    # migration that could fire here is the matcher widening
                    # this test is about.
                    "PostToolUse": [
                        {
                            "matcher": "Bash|Grep|Glob",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": claude_config._augment_hook_command(),
                                },
                                {"type": "command", "command": "my-linter"},
                            ],
                        },
                        claude_config._capture_entry(),
                    ],
                    # SessionStart, SubagentStart and PostToolUseFailure already present so
                    # their backfills (separate migrations) can't mask the
                    # matcher no-op under test.
                    "SessionStart": [
                        {
                            "matcher": "startup|resume|clear",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": claude_config._augment_hook_command(),
                                }
                            ],
                        }
                    ],
                    "SubagentStart": [claude_config._subagent_start_entry()],
                    "PostToolUseFailure": [claude_config._failure_entry()],
                    "Stop": [claude_config._stop_entry()],
                }
            }
        ),
        encoding="utf-8",
    )

    assert claude_config.migrate_claude_code_hooks() is False
    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    assert saved["hooks"]["PostToolUse"][0]["matcher"] == "Bash|Grep|Glob"


def test_migrate_claude_code_hooks_preserves_user_sibling_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A PreToolUse entry with a user-defined sibling hook in the same
    matcher block should keep the sibling and only drop the repowise hook."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Grep|Glob",
                            "hooks": [
                                {"type": "command", "command": "repowise-augment"},
                                {"type": "command", "command": "echo hi"},
                            ],
                        }
                    ],
                }
            }
        ),
        encoding="utf-8",
    )

    assert claude_config.migrate_claude_code_hooks() is True
    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    pre = saved["hooks"]["PreToolUse"]
    assert len(pre) == 1
    assert [h["command"] for h in pre[0]["hooks"]] == ["echo hi"]


def test_migrate_claude_code_hooks_noop_when_already_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No write when settings.json is already in the current shape."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    # The guarded command, not the bare script name: a bare name is now a
    # legacy shape the migration rewrites, so using it here would assert a
    # no-op that must not happen.
    payload = {
        "hooks": {
            "PostToolUse": [
                {
                    "matcher": claude_config._AUGMENT_MATCHER,
                    "hooks": [
                        {"type": "command", "command": claude_config._augment_hook_command()}
                    ],
                },
                claude_config._capture_entry(),
            ],
            "SessionStart": [
                {
                    "matcher": "startup|resume|clear",
                    "hooks": [
                        {"type": "command", "command": claude_config._augment_hook_command()}
                    ],
                }
            ],
            "SubagentStart": [claude_config._subagent_start_entry()],
            "PostToolUseFailure": [claude_config._failure_entry()],
            "Stop": [claude_config._stop_entry()],
        }
    }
    original = json.dumps(payload, indent=2) + "\n"
    settings_path.write_text(original, encoding="utf-8")
    mtime_before = settings_path.stat().st_mtime_ns

    assert claude_config.migrate_claude_code_hooks() is False
    assert settings_path.read_text(encoding="utf-8") == original
    assert settings_path.stat().st_mtime_ns == mtime_before


def test_migrate_claude_code_hooks_backfills_session_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Installs that predate the SessionStart context hook get it added,
    gated on the augment PostToolUse hook being present (so migration never
    installs anything for a user who removed repowise hooks on purpose)."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(
        json.dumps(
            {
                "hooks": {
                    "PostToolUse": [
                        {
                            "matcher": "Bash|PowerShell|Grep|Glob|Read|Edit|Write",
                            "hooks": [{"type": "command", "command": "repowise-augment"}],
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )

    assert claude_config.migrate_claude_code_hooks() is True
    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    assert _session_start_repowise_entries(saved) == [
        ("startup|resume|clear", claude_config._augment_hook_command())
    ]
    # Idempotent on the second pass.
    assert claude_config.migrate_claude_code_hooks() is False


def test_migrate_narrows_the_shell_tools_out_of_an_existing_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bash and PowerShell are dropped from an install that already has them.

    Every previous matcher change widened, so migration had only ever been
    exercised in that direction. This one narrows: shell tools were 51% of hook
    invocations and 0.7% of emissions, and the cost is interpreter start, which
    no gate inside the hook can avoid. An existing machine has to get the fix
    without a re-init, so the old wide matcher is in the legacy tuple.
    """
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(
        json.dumps(
            {
                "hooks": {
                    "PostToolUse": [
                        {
                            "matcher": (
                                "Bash|PowerShell|Grep|Glob|Read|Edit|Write|mcp__.*[Rr]epowise.*__.*"
                            ),
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": claude_config._augment_hook_command(),
                                }
                            ],
                        },
                        # Somebody else's hook on the same event, carrying the
                        # same matcher. Rewriting it would silently change a
                        # tool the user pointed it at on purpose.
                        {
                            "matcher": (
                                "Bash|PowerShell|Grep|Glob|Read|Edit|Write|mcp__.*[Rr]epowise.*__.*"
                            ),
                            "hooks": [{"type": "command", "command": "node theirs.js"}],
                        },
                    ]
                }
            }
        ),
        encoding="utf-8",
    )

    assert claude_config.migrate_claude_code_hooks() is True
    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    entries = saved["hooks"]["PostToolUse"]
    assert entries[0]["matcher"] == claude_config._AUGMENT_MATCHER
    assert "Bash" not in entries[0]["matcher"]
    assert "PowerShell" not in entries[0]["matcher"]
    assert entries[1]["matcher"] == (
        "Bash|PowerShell|Grep|Glob|Read|Edit|Write|mcp__.*[Rr]epowise.*__.*"
    )


def test_migrate_backfills_the_failure_hook_for_older_installs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An install predating PostToolUseFailure gains it on self-heal.

    Without this the surface only ever reaches people who install fresh, which
    is the smaller half of the population and the harder one to notice.
    """
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(
        json.dumps(
            {
                "hooks": {
                    "PostToolUse": [
                        {
                            "matcher": claude_config._AUGMENT_MATCHER,
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": claude_config._augment_hook_command(),
                                }
                            ],
                        }
                    ],
                    "SessionStart": [claude_config._session_start_entry()],
                }
            }
        ),
        encoding="utf-8",
    )

    assert claude_config.migrate_claude_code_hooks() is True
    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    assert _repowise_entries(saved, "PostToolUseFailure") == [
        (claude_config._FAILURE_MATCHER, claude_config._augment_hook_command())
    ]
    assert _repowise_entries(saved, "SubagentStart") == [
        (claude_config._SUBAGENT_START_MATCHER, claude_config._augment_hook_command())
    ]
    assert claude_config.migrate_claude_code_hooks() is False


def test_migrate_backfills_the_stop_hook_beside_a_user_stop_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An older install gains the decision Stop entry once, and a user's Stop hook stays."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    mine = {"hooks": [{"type": "command", "command": "notify-send done"}]}
    augment = {"type": "command", "command": claude_config._augment_hook_command()}
    settings_path.write_text(
        json.dumps(
            {
                "hooks": {
                    "PostToolUse": [
                        {"matcher": claude_config._AUGMENT_MATCHER, "hooks": [augment]}
                    ],
                    "Stop": [mine],
                }
            }
        ),
        encoding="utf-8",
    )

    assert claude_config.migrate_claude_code_hooks() is True
    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    assert saved["hooks"]["Stop"][0] == mine
    assert _repowise_entries(saved, "Stop") == [(None, claude_config._stop_hook_command())]
    # Listed like every other user-settings hook, so doctor and `agents refresh` see it.
    assert (
        claude_config.CLAUDE_SETTINGS_LABEL,
        claude_config._stop_hook_command(),
    ) in claude_config.claude_code_hook_commands()
    assert claude_config.migrate_claude_code_hooks() is False


def test_the_stop_command_is_recognised_pinned_or_bare() -> None:
    """Both forms map to the pinned one, so refresh repins it and doctor resolves it."""
    want = claude_config._stop_hook_command()
    assert claude_config._current_command(claude_config._STOP_HOOK_COMMAND) == want
    assert claude_config._current_command(want) == want


def test_migrate_preserves_a_user_failure_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A user's own PostToolUseFailure hook is kept; the repowise entry appends."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(
        json.dumps(
            {
                "hooks": {
                    "PostToolUse": [
                        {
                            "matcher": claude_config._AUGMENT_MATCHER,
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": claude_config._augment_hook_command(),
                                }
                            ],
                        }
                    ],
                    "SessionStart": [claude_config._session_start_entry()],
                    "PostToolUseFailure": [
                        {"hooks": [{"type": "command", "command": "echo mine"}]}
                    ],
                }
            }
        ),
        encoding="utf-8",
    )

    assert claude_config.migrate_claude_code_hooks() is True
    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    failure = saved["hooks"]["PostToolUseFailure"]
    assert failure[0]["hooks"][0]["command"] == "echo mine"
    assert _repowise_entries(saved, "PostToolUseFailure") == [
        (claude_config._FAILURE_MATCHER, claude_config._augment_hook_command())
    ]


def test_migrate_claude_code_hooks_no_session_start_without_augment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A settings.json with only user hooks never gains repowise entries."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(
        json.dumps(
            {
                "hooks": {
                    "PostToolUse": [
                        {
                            "matcher": "Bash",
                            "hooks": [{"type": "command", "command": "my-linter"}],
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )

    assert claude_config.migrate_claude_code_hooks() is False
    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    assert "SessionStart" not in saved["hooks"]
    assert "SubagentStart" not in saved["hooks"]
    assert "PostToolUseFailure" not in saved["hooks"]


def test_migrate_claude_code_hooks_preserves_user_session_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A user's own SessionStart hook is kept; the repowise entry appends."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(
        json.dumps(
            {
                "hooks": {
                    "PostToolUse": [
                        {
                            "matcher": "Bash|PowerShell|Grep|Glob|Read|Edit|Write",
                            "hooks": [{"type": "command", "command": "repowise-augment"}],
                        }
                    ],
                    "SessionStart": [{"hooks": [{"type": "command", "command": "echo mine"}]}],
                }
            }
        ),
        encoding="utf-8",
    )

    assert claude_config.migrate_claude_code_hooks() is True
    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    session = saved["hooks"]["SessionStart"]
    assert session[0]["hooks"][0]["command"] == "echo mine"
    assert _session_start_repowise_entries(saved) == [
        ("startup|resume|clear", claude_config._augment_hook_command())
    ]


def test_migrate_claude_code_hooks_silent_when_settings_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert claude_config.migrate_claude_code_hooks() is False


def test_migrate_claude_code_hooks_silent_on_malformed_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text("{ not json", encoding="utf-8")

    assert claude_config.migrate_claude_code_hooks() is False


def test_plugin_hooks_json_mirrors_settings_entries(repo_root: Path) -> None:
    """The bundled plugin's hooks.json must match what init writes to
    settings.json, in the unpinned form (a plugin ships without the CLI); the
    emission dedup in augment assumes both surfaces fire on the same events."""
    plugin = json.loads(
        (repo_root / "plugins" / "claude-code" / "hooks" / "hooks.json").read_text(encoding="utf-8")
    )
    hooks = plugin["hooks"]

    def rows(bucket: str) -> list:
        return [
            (entry.get("matcher"), h["command"])
            for entry in hooks.get(bucket, [])
            for h in entry["hooks"]
        ]

    assert rows("PostToolUse") == [
        (claude_config._AUGMENT_MATCHER, claude_config._AUGMENT_HOOK_COMMAND),
        (claude_config._CAPTURE_MATCHER, claude_config._CAPTURE_HOOK_COMMAND),
    ]
    assert rows("SessionStart") == [
        (claude_config._SESSION_START_MATCHER, claude_config._AUGMENT_HOOK_COMMAND)
    ]


def test_install_claude_code_hooks_rejects_invalid_existing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    original = '{\n  "permissions": {},\n}\n'
    settings_path.write_text(original, encoding="utf-8")

    with pytest.raises(click.ClickException, match=re.escape(str(settings_path))):
        claude_config.install_claude_code_hooks()

    assert settings_path.read_text(encoding="utf-8") == original


# ---------------------------------------------------------------------------
# Workspace-aware MCP target resolution
#
# Regression coverage for the case where ``repowise init`` is run inside a
# multi-repo workspace. Without workspace-aware resolution, each init
# overwrites ``~/.claude/settings.json`` with the per-repo path, so the
# global MCP server can only see whichever repo was indexed most recently.
# These tests pin the "register the workspace root" behavior in place.
# ---------------------------------------------------------------------------


def _write_workspace_yaml(workspace_root: Path) -> None:
    """Create a minimal valid ``.repowise-workspace.yaml`` at *workspace_root*."""
    (workspace_root / ".repowise-workspace.yaml").write_text(
        "version: 1\nrepos: []\n", encoding="utf-8"
    )


def _registered_repowise_args(settings_path: Path) -> list[str]:
    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    return saved["mcpServers"]["repowise"]["args"]


def test_resolve_mcp_target_returns_repo_path_without_workspace(tmp_path: Path) -> None:
    """Single-repo usage is unchanged: target is the repo path itself."""
    repo = tmp_path / "solo-repo"
    repo.mkdir()
    assert claude_config._resolve_mcp_target(repo) == repo


def test_resolve_mcp_target_returns_workspace_root_when_present(tmp_path: Path) -> None:
    """Inside a workspace, target collapses to the workspace root."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _write_workspace_yaml(workspace)
    repo = workspace / "child-repo"
    repo.mkdir()

    assert claude_config._resolve_mcp_target(repo) == workspace


def test_resolve_mcp_target_finds_workspace_through_multiple_ancestors(
    tmp_path: Path,
) -> None:
    """``find_workspace_root`` walks up arbitrarily deep, not just one level."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _write_workspace_yaml(workspace)
    deep = workspace / "a" / "b" / "c" / "repo"
    deep.mkdir(parents=True)

    assert claude_config._resolve_mcp_target(deep) == workspace


def test_resolve_mcp_target_keeps_a_nested_non_member_repo(tmp_path: Path) -> None:
    """A git repo cloned under a workspace it is not a member of registers itself."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _write_workspace_yaml(workspace)
    clone = workspace / "test-repos" / "clone"
    (clone / ".git").mkdir(parents=True)

    assert claude_config._resolve_mcp_target(clone) == clone


def test_register_with_claude_code_new_entry_follows_the_launch_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new Claude Code entry names no repo: Claude Code starts it in the project."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")

    workspace = tmp_path / "ws"
    workspace.mkdir()
    _write_workspace_yaml(workspace)
    repo = workspace / "engine"
    repo.mkdir()

    settings_path = claude_config.register_with_claude_code(repo)
    assert settings_path is not None
    assert _registered_repowise_args(settings_path) == ["mcp", "--transport", "stdio"]


def test_register_with_claude_code_sibling_inits_dont_clobber(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An entry pinned to the workspace root stays there when a sibling inits."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")

    workspace = tmp_path / "ws"
    workspace.mkdir()
    _write_workspace_yaml(workspace)
    engine = workspace / "engine"
    engine.mkdir()
    ops = workspace / "ops"
    ops.mkdir()

    settings = tmp_path / "home" / ".claude.json"
    claude_config.register_with_claude_code(engine)
    claude_config.merge_mcp_entry(
        settings, claude_config.generate_mcp_config(workspace)["mcpServers"]
    )
    first_args = _registered_repowise_args(settings)

    claude_config.register_with_claude_code(ops)
    second_args = _registered_repowise_args(settings)

    assert first_args == second_args
    assert Path(first_args[1]) == workspace.resolve()


def test_register_with_claude_code_solo_repo_follows_the_launch_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Outside a workspace a new entry names no repo either."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")

    solo = tmp_path / "solo"
    solo.mkdir()

    settings_path = claude_config.register_with_claude_code(solo)
    assert settings_path is not None
    assert _registered_repowise_args(settings_path) == ["mcp", "--transport", "stdio"]


def test_register_with_claude_desktop_uses_workspace_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``register_with_claude_desktop`` mirrors the workspace-aware behavior."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(sys, "platform", "darwin")

    # Pre-create the Claude Desktop parent dir so the registration proceeds
    desktop_parent = tmp_path / "home" / "Library" / "Application Support" / "Claude"
    desktop_parent.mkdir(parents=True)

    workspace = tmp_path / "ws"
    workspace.mkdir()
    _write_workspace_yaml(workspace)
    repo = workspace / "engine"
    repo.mkdir()

    config_path = claude_config.register_with_claude_desktop(repo)
    assert config_path is not None

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    args = saved["mcpServers"]["repowise"]["args"]
    assert Path(args[1]) == workspace.resolve()
