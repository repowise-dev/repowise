from __future__ import annotations

import json
from io import StringIO
from pathlib import Path

from rich.console import Console

from repowise.cli import mcp_config
from repowise.cli.editor_integrations.defaults import get_default_editor_integrations
from repowise.cli.editor_integrations.vscode import VSCodeSetup
from repowise.cli.editor_setup import EditorSetupOptions


def _silent_console() -> Console:
    return Console(file=StringIO(), force_terminal=False)


def _repowise_server_args(repo_path: Path) -> list[str]:
    return mcp_config.generate_mcp_config(repo_path)["mcpServers"]["repowise"]["args"]


# ---------------------------------------------------------------------------
# .vscode/mcp.json writer
# ---------------------------------------------------------------------------


def test_save_vscode_mcp_config_creates_missing_file(tmp_path: Path) -> None:
    config_path = mcp_config.save_vscode_mcp_config(tmp_path)

    assert config_path == tmp_path / ".vscode" / "mcp.json"
    saved = json.loads(config_path.read_text(encoding="utf-8"))
    server = saved["servers"]["repowise"]
    assert server["type"] == "stdio"
    assert server["command"] == "repowise"
    # Path arg mirrors the repo-shared .mcp.json convention exactly.
    assert server["args"] == _repowise_server_args(tmp_path)


def test_save_vscode_mcp_config_ends_with_newline_and_two_space_indent(tmp_path: Path) -> None:
    config_path = mcp_config.save_vscode_mcp_config(tmp_path)
    text = config_path.read_text(encoding="utf-8")

    assert text.endswith("\n")
    assert '\n  "servers"' in text


def test_save_vscode_mcp_config_merges_and_preserves_foreign_servers(tmp_path: Path) -> None:
    config_path = tmp_path / ".vscode" / "mcp.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        json.dumps(
            {
                "servers": {"other": {"type": "stdio", "command": "other"}},
                "inputs": [{"id": "token"}],
            }
        ),
        encoding="utf-8",
    )

    mcp_config.save_vscode_mcp_config(tmp_path)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["servers"]["other"] == {"type": "stdio", "command": "other"}
    assert "repowise" in saved["servers"]
    assert saved["inputs"] == [{"id": "token"}]


def test_save_vscode_mcp_config_preserves_user_env_block(tmp_path: Path) -> None:
    config_path = tmp_path / ".vscode" / "mcp.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        json.dumps(
            {
                "servers": {
                    "repowise": {
                        "type": "stdio",
                        "command": "old-command",
                        "args": ["stale"],
                        "env": {"OPENAI_API_KEY": "sk-secret"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    mcp_config.save_vscode_mcp_config(tmp_path)

    repowise = json.loads(config_path.read_text(encoding="utf-8"))["servers"]["repowise"]
    assert repowise["env"] == {"OPENAI_API_KEY": "sk-secret"}
    assert repowise["command"] == "repowise"


def test_save_vscode_mcp_config_is_idempotent(tmp_path: Path) -> None:
    mcp_config.save_vscode_mcp_config(tmp_path)
    first = (tmp_path / ".vscode" / "mcp.json").read_text(encoding="utf-8")
    mcp_config.save_vscode_mcp_config(tmp_path)
    second = (tmp_path / ".vscode" / "mcp.json").read_text(encoding="utf-8")

    assert first == second


def test_save_vscode_mcp_config_rejects_jsonc_without_writing(tmp_path: Path) -> None:
    config_path = tmp_path / ".vscode" / "mcp.json"
    config_path.parent.mkdir(parents=True)
    original = '{\n  // workspace MCP servers\n  "servers": {}\n}\n'
    config_path.write_text(original, encoding="utf-8")

    try:
        mcp_config.save_vscode_mcp_config(tmp_path)
        raise AssertionError("expected ValueError on JSONC content")
    except ValueError:
        pass

    assert config_path.read_text(encoding="utf-8") == original


def test_save_vscode_mcp_config_keeps_a_stored_bare_command(
    tmp_path: Path, monkeypatch, repowise_on_path
) -> None:
    repo = tmp_path / "repo"
    config_path = repo / ".vscode" / "mcp.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        json.dumps(
            {
                "servers": {
                    "repowise": {"type": "stdio", "command": "repowise", "args": ["mcp", "old"]}
                }
            }
        ),
        encoding="utf-8",
    )
    generated = (tmp_path / "venv" / "bin" / "repowise").as_posix()
    monkeypatch.setattr(
        mcp_config, "repo_shared_repowise_command", lambda script="repowise": generated
    )

    mcp_config.save_vscode_mcp_config(repo)

    entry = json.loads(config_path.read_text(encoding="utf-8"))["servers"]["repowise"]
    assert entry["command"] == "repowise"
    assert entry["args"] == _repowise_server_args(repo)


def test_save_vscode_mcp_config_keeps_a_live_absolute_command(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    config_path = repo / ".vscode" / "mcp.json"
    config_path.parent.mkdir(parents=True)
    live = tmp_path / "user-install" / "repowise"
    live.parent.mkdir(parents=True)
    live.write_text("", encoding="utf-8")
    config_path.write_text(
        json.dumps(
            {
                "servers": {
                    "repowise": {
                        "type": "stdio",
                        "command": live.as_posix(),
                        "args": ["mcp"],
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

    mcp_config.save_vscode_mcp_config(repo)

    entry = json.loads(config_path.read_text(encoding="utf-8"))["servers"]["repowise"]
    assert entry["command"] == live.as_posix()


def test_save_vscode_mcp_config_replaces_a_dead_absolute_command(
    tmp_path: Path, monkeypatch
) -> None:
    repo = tmp_path / "repo"
    config_path = repo / ".vscode" / "mcp.json"
    config_path.parent.mkdir(parents=True)
    dead = (tmp_path / "gone" / "repowise").as_posix()
    config_path.write_text(
        json.dumps({"servers": {"repowise": {"type": "stdio", "command": dead, "args": ["mcp"]}}}),
        encoding="utf-8",
    )
    generated = (tmp_path / "venv" / "bin" / "repowise").as_posix()
    monkeypatch.setattr(
        mcp_config, "repo_shared_repowise_command", lambda script="repowise": generated
    )

    mcp_config.save_vscode_mcp_config(repo)

    entry = json.loads(config_path.read_text(encoding="utf-8"))["servers"]["repowise"]
    assert entry["command"] == generated


def test_save_vscode_mcp_config_replaces_a_live_wrapper_or_directory(
    tmp_path: Path, monkeypatch
) -> None:
    repo = tmp_path / "repo"
    config_path = repo / ".vscode" / "mcp.json"
    config_path.parent.mkdir(parents=True)
    wrapper = tmp_path / "bin" / "uv.exe"
    wrapper.parent.mkdir(parents=True)
    wrapper.write_text("", encoding="utf-8")
    directory = tmp_path / "repowise"
    directory.mkdir()
    generated = (tmp_path / "venv" / "bin" / "repowise").as_posix()
    monkeypatch.setattr(
        mcp_config, "repo_shared_repowise_command", lambda script="repowise": generated
    )

    for command in (wrapper.as_posix(), directory.as_posix()):
        config_path.write_text(
            json.dumps(
                {
                    "servers": {
                        "repowise": {
                            "type": "stdio",
                            "command": command,
                            "args": ["run", "repowise", "mcp"],
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        mcp_config.save_vscode_mcp_config(repo)
        entry = json.loads(config_path.read_text(encoding="utf-8"))["servers"]["repowise"]
        assert entry["command"] == generated
        assert entry["args"] == _repowise_server_args(repo)


def test_vscode_setup_warns_when_it_writes_a_venv_command(tmp_path: Path, monkeypatch) -> None:
    generated = (tmp_path / "venv" / "bin" / "repowise").as_posix()
    monkeypatch.setattr(
        mcp_config, "repo_shared_repowise_command", lambda script="repowise": generated
    )
    output = StringIO()
    console = Console(file=output, force_terminal=False, width=200)

    VSCodeSetup().write_project_files(console, tmp_path, EditorSetupOptions())

    text = output.getvalue()
    assert "absolute path into a virtualenv" in text
    assert generated in text


def test_vscode_setup_does_not_warn_for_a_bare_or_non_venv_command(
    tmp_path: Path, monkeypatch
) -> None:
    bare_output = StringIO()
    bare_console = Console(file=bare_output, force_terminal=False, width=200)
    monkeypatch.setattr(
        mcp_config, "repo_shared_repowise_command", lambda script="repowise": "repowise"
    )
    VSCodeSetup().write_project_files(bare_console, tmp_path / "bare", EditorSetupOptions())
    assert "virtualenv" not in bare_output.getvalue()

    other = (tmp_path / "opt" / "venv-tools" / "repowise").as_posix()
    monkeypatch.setattr(mcp_config, "repo_shared_repowise_command", lambda script="repowise": other)
    other_output = StringIO()
    other_console = Console(file=other_output, force_terminal=False, width=200)
    VSCodeSetup().write_project_files(other_console, tmp_path / "other", EditorSetupOptions())
    assert "virtualenv" not in other_output.getvalue()


def test_vscode_setup_refresh_warns_when_it_replaces_a_dead_command(
    tmp_path: Path, monkeypatch
) -> None:
    repo = tmp_path / "repo"
    config_path = repo / ".vscode" / "mcp.json"
    config_path.parent.mkdir(parents=True)
    dead = (tmp_path / "gone" / "repowise").as_posix()
    config_path.write_text(
        json.dumps({"servers": {"repowise": {"type": "stdio", "command": dead, "args": ["mcp"]}}}),
        encoding="utf-8",
    )
    generated = (tmp_path / "venv" / "bin" / "repowise").as_posix()
    monkeypatch.setattr(
        mcp_config, "repo_shared_repowise_command", lambda script="repowise": generated
    )
    output = StringIO()
    console = Console(file=output, force_terminal=False, width=200)

    VSCodeSetup().refresh_project_files(console, repo, EditorSetupOptions())

    assert "absolute path into a virtualenv" in output.getvalue()
    entry = json.loads(config_path.read_text(encoding="utf-8"))["servers"]["repowise"]
    assert entry["command"] == generated


def test_vscode_install_notes_a_venv_pinned_command(tmp_path: Path, monkeypatch) -> None:
    from repowise.cli.agent_targets.targets.vscode import TARGET
    from repowise.cli.agent_targets.types import Scope

    repo = tmp_path / "repo"
    repo.mkdir()
    generated = (tmp_path / "venv" / "bin" / "repowise").as_posix()
    monkeypatch.setattr(
        mcp_config, "repo_shared_repowise_command", lambda script="repowise": generated
    )

    result = TARGET.install(Scope.PROJECT, repo_path=repo)

    assert any("virtualenv" in note for note in result.notes)


def test_pinned_in_venv_recognizes_an_active_virtualenv(tmp_path: Path, monkeypatch) -> None:
    from repowise.cli.agent_targets.formats.server_entry import pinned_in_venv

    install = tmp_path / "toolchain" / "bin" / "repowise"
    install.parent.mkdir(parents=True)
    monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path / "toolchain"))
    monkeypatch.delenv("CONDA_PREFIX", raising=False)

    assert pinned_in_venv(install.as_posix())


def test_pinned_in_venv_recognizes_an_active_conda_env(tmp_path: Path, monkeypatch) -> None:
    from repowise.cli.agent_targets.formats.server_entry import pinned_in_venv

    install = tmp_path / "conda" / "bin" / "repowise"
    install.parent.mkdir(parents=True)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    monkeypatch.setenv("CONDA_PREFIX", str(tmp_path / "conda"))

    assert pinned_in_venv(install.as_posix())


def test_pinned_in_venv_ignores_an_unrelated_active_env(tmp_path: Path, monkeypatch) -> None:
    from repowise.cli.agent_targets.formats.server_entry import pinned_in_venv

    install = tmp_path / "standalone" / "bin" / "repowise"
    install.parent.mkdir(parents=True)
    monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path / "elsewhere"))
    monkeypatch.delenv("CONDA_PREFIX", raising=False)

    assert not pinned_in_venv(install.as_posix())


# ---------------------------------------------------------------------------
# .vscode/extensions.json writer
# ---------------------------------------------------------------------------


def test_save_vscode_extensions_config_creates_missing_file(tmp_path: Path) -> None:
    config_path = mcp_config.save_vscode_extensions_config(tmp_path)

    assert config_path == tmp_path / ".vscode" / "extensions.json"
    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["recommendations"] == ["repowise-dev.repowise"]


def test_save_vscode_extensions_config_appends_and_dedupes(tmp_path: Path) -> None:
    config_path = tmp_path / ".vscode" / "extensions.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        json.dumps(
            {
                "recommendations": ["ms-python.python"],
                "unwantedRecommendations": ["some.ext"],
            }
        ),
        encoding="utf-8",
    )

    mcp_config.save_vscode_extensions_config(tmp_path)
    # Second run must not duplicate the entry.
    mcp_config.save_vscode_extensions_config(tmp_path)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["recommendations"] == ["ms-python.python", "repowise-dev.repowise"]
    assert saved["unwantedRecommendations"] == ["some.ext"]


def test_save_vscode_extensions_config_rejects_jsonc_without_writing(tmp_path: Path) -> None:
    config_path = tmp_path / ".vscode" / "extensions.json"
    config_path.parent.mkdir(parents=True)
    original = '{\n  // recommended extensions\n  "recommendations": []\n}\n'
    config_path.write_text(original, encoding="utf-8")

    try:
        mcp_config.save_vscode_extensions_config(tmp_path)
        raise AssertionError("expected ValueError on JSONC content")
    except ValueError:
        pass

    assert config_path.read_text(encoding="utf-8") == original


# ---------------------------------------------------------------------------
# VSCodeSetup integration
# ---------------------------------------------------------------------------


def test_vscode_setup_writes_every_project_file(tmp_path: Path) -> None:
    VSCodeSetup().write_project_files(_silent_console(), tmp_path, EditorSetupOptions())

    assert (tmp_path / ".vscode" / "mcp.json").exists()
    assert (tmp_path / ".vscode" / "extensions.json").exists()
    assert (tmp_path / ".github" / "copilot-instructions.md").exists()


def test_vscode_setup_skips_when_project_file_disabled(tmp_path: Path) -> None:
    VSCodeSetup().write_project_files(
        _silent_console(),
        tmp_path,
        EditorSetupOptions(disabled_project_files=frozenset({"vscode_mcp"})),
    )

    assert not (tmp_path / ".vscode").exists()


def test_vscode_setup_refresh_rewrites_idempotently(tmp_path: Path) -> None:
    console = _silent_console()
    VSCodeSetup().write_project_files(console, tmp_path, EditorSetupOptions())
    mcp_first = (tmp_path / ".vscode" / "mcp.json").read_text(encoding="utf-8")
    ext_first = (tmp_path / ".vscode" / "extensions.json").read_text(encoding="utf-8")

    VSCodeSetup().refresh_project_files(console, tmp_path, EditorSetupOptions())

    assert (tmp_path / ".vscode" / "mcp.json").read_text(encoding="utf-8") == mcp_first
    assert (tmp_path / ".vscode" / "extensions.json").read_text(encoding="utf-8") == ext_first


def test_vscode_setup_prints_only_when_files_are_created_or_updated(tmp_path: Path) -> None:
    # First write creates the files and prints configuration lines
    buf_create = StringIO()
    console_create = Console(file=buf_create, force_terminal=False)
    written_create = VSCodeSetup().write_project_files(
        console_create, tmp_path, EditorSetupOptions()
    )
    out_create = buf_create.getvalue()
    assert "VS Code MCP configured" in out_create
    assert "VS Code extension recommended" in out_create
    assert "Copilot instructions updated" in out_create
    assert len(written_create) == 3

    # Subsequent write finds files unchanged: prints nothing and returns no written paths
    buf_noop = StringIO()
    console_noop = Console(file=buf_noop, force_terminal=False)
    written_noop = VSCodeSetup().write_project_files(console_noop, tmp_path, EditorSetupOptions())
    assert buf_noop.getvalue() == ""
    assert written_noop == []

    # refresh_project_files also stays silent when unchanged
    buf_refresh = StringIO()
    console_refresh = Console(file=buf_refresh, force_terminal=False)
    VSCodeSetup().refresh_project_files(console_refresh, tmp_path, EditorSetupOptions())
    assert buf_refresh.getvalue() == ""


def test_vscode_setup_refresh_never_creates_the_workspace_files(tmp_path: Path) -> None:
    VSCodeSetup().refresh_project_files(_silent_console(), tmp_path, EditorSetupOptions())

    assert not (tmp_path / ".vscode").exists()


def test_vscode_setup_refresh_skips_when_disabled(tmp_path: Path) -> None:
    VSCodeSetup().refresh_project_files(
        _silent_console(),
        tmp_path,
        EditorSetupOptions(disabled_project_files=frozenset({"vscode_mcp"})),
    )

    assert not (tmp_path / ".vscode").exists()


def test_vscode_setup_warns_and_preserves_jsonc_file(tmp_path: Path) -> None:
    config_path = tmp_path / ".vscode" / "mcp.json"
    config_path.parent.mkdir(parents=True)
    original = '{\n  // comment\n  "servers": {}\n}\n'
    config_path.write_text(original, encoding="utf-8")

    output = StringIO()
    console = Console(file=output, force_terminal=False)
    VSCodeSetup().write_project_files(console, tmp_path, EditorSetupOptions())

    # mcp.json is JSONC: left untouched, warning emitted.
    assert config_path.read_text(encoding="utf-8") == original
    assert "left unchanged" in output.getvalue()
    # extensions.json is fresh and still written.
    assert (tmp_path / ".vscode" / "extensions.json").exists()


def test_vscode_setup_register_client_is_noop(tmp_path: Path) -> None:
    assert VSCodeSetup().register_client(_silent_console(), tmp_path) is None


def test_vscode_included_in_default_integrations() -> None:
    integrations = get_default_editor_integrations()
    assert any(isinstance(i, VSCodeSetup) for i in integrations)


def test_vscode_setup_writes_nothing_when_its_project_file_is_disabled(tmp_path: Path) -> None:
    """Unticking VS Code in the agent checklist reaches the writer as this.

    The integration used to own a ``configure_options`` prompt that set the
    flag itself; the checklist sets it now, and this is the half that has to
    keep working. See ``test_editor_setup`` for the checklist's own tests.
    """
    VSCodeSetup().write_project_files(
        _silent_console(),
        tmp_path,
        EditorSetupOptions(disabled_project_files=frozenset({"vscode_mcp"})),
    )
    assert not (tmp_path / ".vscode").exists()
