"""``repowise decision config`` / ``source`` / ``llm`` contracts."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from repowise.cli.main import cli
from repowise.core.analysis.decisions.policy_store import load_policy


@pytest.fixture
def repo(tmp_path: Path, monkeypatch) -> Path:
    (tmp_path / ".repowise").mkdir()
    # Keep provider availability deterministic: the rendered status must not
    # depend on which keys happen to be in the developer's environment.
    monkeypatch.setattr(
        "repowise.cli.commands.decision_config_cmd._provider_available", lambda _p: True
    )
    return tmp_path


def _run(*args) -> object:
    return CliRunner().invoke(cli, list(args))


def _config(repo: Path) -> dict:
    return yaml.safe_load((repo / ".repowise" / "config.yaml").read_text(encoding="utf-8"))


def _write(repo: Path, text: str) -> None:
    (repo / ".repowise" / "config.yaml").write_text(text, encoding="utf-8")


# ---------------------------------------------------------------------------
# show / list
# ---------------------------------------------------------------------------


def test_show_json_lists_every_source(repo: Path):
    result = _run("decision", "config", "show", str(repo), "--format", "json")

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    keys = [s["key"] for s in payload["policy"]["sources"]]
    assert keys == [
        "inline_marker",
        "git_archaeology",
        "adr",
        "pr",
        "comment",
        "session",
        "session_discovery",
        "conventions",
        "cli",
        "agent",
    ]
    assert payload["policy"]["preset"] == "default"


def test_show_table_renders_without_a_config(repo: Path):
    result = _run("decision", "config", "show", str(repo))

    assert result.exit_code == 0, result.output
    assert "Decision capture" in result.output
    assert "inline_marker" in result.output


def test_source_list_and_config_show_agree(repo: Path):
    a = _run("decision", "source", "list", str(repo), "--format", "json")
    b = _run("decision", "config", "show", str(repo), "--format", "json")

    assert json.loads(a.output) == json.loads(b.output)


def test_show_surfaces_a_legacy_key_and_an_unknown_source(repo: Path):
    _write(repo, "decisions:\n  session_mining: false\n  sources:\n    code_comment: false\n")

    result = _run("decision", "config", "show", str(repo), "--format", "json")

    payload = json.loads(result.output)
    assert payload["legacy_keys"] == ["session_mining"]
    assert any("code_comment" in w for w in payload["warnings"])
    session = next(s for s in payload["policy"]["sources"] if s["key"] == "session")
    assert session["enabled"] is False


def test_no_provider_reports_skipped_not_failed(repo: Path, monkeypatch):
    monkeypatch.setattr(
        "repowise.cli.commands.decision_config_cmd._provider_available", lambda _p: False
    )

    result = _run("decision", "config", "show", str(repo), "--format", "json")

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    by_key = {s["key"]: s for s in payload["policy"]["sources"]}
    assert payload["provider_available"] is False
    assert by_key["pr"]["status"] == "skipped_no_provider"
    assert by_key["adr"]["status"] == "deterministic_only"


# ---------------------------------------------------------------------------
# mutations
# ---------------------------------------------------------------------------


def test_llm_off_writes_the_master_switch(repo: Path):
    result = _run("decision", "llm", "--off", str(repo))

    assert result.exit_code == 0, result.output
    assert _config(repo)["decisions"]["llm"] is False


def test_llm_off_leaves_deterministic_sources_enabled(repo: Path):
    _run("decision", "llm", "--off", str(repo))

    payload = json.loads(
        _run("decision", "config", "show", str(repo), "--format", "json").output
    )
    by_key = {s["key"]: s for s in payload["policy"]["sources"]}
    assert by_key["adr"]["enabled"] is True
    assert by_key["adr"]["llm_enabled"] is False
    assert by_key["cli"]["status"] == "always_on"


def test_preset_writes_its_name(repo: Path):
    result = _run("decision", "config", "preset", "local_only", str(repo))

    assert result.exit_code == 0, result.output
    assert _config(repo)["decisions"]["preset"] == "local_only"


def test_an_edit_after_a_preset_drops_the_preset_name(repo: Path):
    _run("decision", "config", "preset", "balanced", str(repo))
    _run("decision", "source", "set", "comment", "--on", str(repo))

    assert "preset" not in _config(repo)["decisions"]
    payload = json.loads(
        _run("decision", "config", "show", str(repo), "--format", "json").output
    )
    assert payload["policy"]["preset"] == "custom"


def test_source_set_toggles_one_source(repo: Path):
    result = _run("decision", "source", "set", "pr", "--off", str(repo))

    assert result.exit_code == 0, result.output
    # Only the source that moved is written; the rest keep their defaults.
    assert _config(repo)["decisions"] == {"sources": {"pr": False}, "update_mining": False}
    assert load_policy(repo).policy.source_enabled("adr")


def test_source_set_can_disable_only_the_model_stage(repo: Path):
    _run("decision", "source", "set", "adr", "--no-llm", str(repo))

    payload = json.loads(
        _run("decision", "config", "show", str(repo), "--format", "json").output
    )
    adr = next(s for s in payload["policy"]["sources"] if s["key"] == "adr")
    assert adr["enabled"] is True
    assert adr["llm_enabled"] is False
    assert adr["status"] == "deterministic_only"


def test_mutations_preserve_unrelated_config_keys(repo: Path):
    _write(repo, "provider: anthropic\nmodel: claude-x\n")

    _run("decision", "llm", "--off", str(repo))

    cfg = _config(repo)
    assert cfg["provider"] == "anthropic"
    assert cfg["model"] == "claude-x"


# ---------------------------------------------------------------------------
# dry run and errors
# ---------------------------------------------------------------------------


def test_dry_run_writes_nothing(repo: Path):
    result = _run("decision", "config", "preset", "off", str(repo), "--dry-run")

    assert result.exit_code == 0, result.output
    assert not (repo / ".repowise" / "config.yaml").exists()


def test_dry_run_json_reports_the_changes(repo: Path):
    result = _run(
        "decision", "llm", "--off", str(repo), "--dry-run", "--format", "json"
    )

    payload = json.loads(result.output)
    assert payload["dry_run"] is True
    assert {c["key"] for c in payload["changes"]} == {"llm"}


def test_dry_run_on_a_no_op_says_so(repo: Path):
    result = _run("decision", "llm", "--on", str(repo), "--dry-run")

    assert result.exit_code == 0, result.output
    assert "No change" in result.output


def test_source_set_without_a_switch_errors(repo: Path):
    result = _run("decision", "source", "set", "adr", str(repo))

    assert result.exit_code != 0
    assert "--on or --off" in result.output
    assert "Next: repowise decision source set adr --on" in result.output


def test_manual_entry_is_not_offered_as_a_switch(repo: Path):
    result = _run("decision", "source", "set", "cli", "--off", str(repo))

    assert result.exit_code != 0


def test_unknown_source_is_rejected(repo: Path):
    result = _run("decision", "source", "set", "code_comment", "--off", str(repo))

    assert result.exit_code != 0


def test_unknown_preset_is_rejected(repo: Path):
    result = _run("decision", "config", "preset", "aggressive", str(repo))

    assert result.exit_code != 0


def test_llm_with_neither_switch_errors(repo: Path):
    result = _run("decision", "llm", str(repo))

    assert result.exit_code != 0
    assert "--on" in result.output


def test_a_broken_config_is_a_clean_error_not_a_traceback(repo: Path):
    _write(repo, "decisions:\n\tsources: {}\n")

    result = _run("decision", "config", "show", str(repo))

    assert result.exit_code != 0
    assert "Could not parse" in result.output
    assert "Traceback" not in result.output


# ---------------------------------------------------------------------------
# config discovery
# ---------------------------------------------------------------------------


def test_discovery_budget_writes_and_reports(repo: Path):
    result = _run(
        "decision", "config", "discovery", str(repo),
        "--max-sessions", "4", "--max-input-tokens", "9000",
        "--format", "json",
    )

    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["policy"]["discovery"] == {
        "max_sessions": 4,
        "max_input_tokens": 9000,
    }
    assert _config(repo)["decisions"]["discovery"] == {
        "max_sessions": 4,
        "max_input_tokens": 9000,
    }


def test_discovery_budget_setting_one_field_keeps_the_other(repo: Path):
    _run("decision", "config", "discovery", str(repo), "--max-input-tokens", "9000")
    _run("decision", "config", "discovery", str(repo), "--max-sessions", "4")

    assert _config(repo)["decisions"]["discovery"] == {
        "max_sessions": 4,
        "max_input_tokens": 9000,
    }


def test_discovery_budget_with_no_flags_only_reports(repo: Path):
    result = _run("decision", "config", "discovery", str(repo), "--format", "json")

    assert result.exit_code == 0, result.output
    assert not (repo / ".repowise" / "config.yaml").exists()


def test_discovery_budget_rejects_an_out_of_range_value(repo: Path):
    result = _run("decision", "config", "discovery", str(repo), "--max-sessions", "0")

    assert result.exit_code != 0
    assert "between 1 and 24" in result.output


def test_discovery_budget_dry_run_writes_nothing(repo: Path):
    result = _run(
        "decision", "config", "discovery", str(repo), "--max-sessions", "4", "--dry-run"
    )

    assert result.exit_code == 0, result.output
    assert "discovery.max_sessions" in result.output
    assert not (repo / ".repowise" / "config.yaml").exists()


def test_discovery_budget_resolves_its_target_like_every_sibling(repo: Path, monkeypatch):
    """It must not bypass workspace/primary-repo redirection with its own resolve()."""
    seen: list[object] = []

    def _spy(path=None, **kw):
        seen.append(path)
        from repowise.cli.helpers import resolve_command_target

        return resolve_command_target(path=path, **kw)

    monkeypatch.setattr("repowise.cli.commands.decision_cmd.resolve_command_target", _spy)
    result = _run("decision", "config", "discovery", str(repo), "--max-sessions", "4")

    assert result.exit_code == 0, result.output
    assert seen == [str(repo)]


def test_switching_discovery_on_is_an_ordinary_source_toggle(repo: Path):
    result = _run("decision", "source", "set", "session_discovery", str(repo), "--on")

    assert result.exit_code == 0, result.output
    assert _config(repo)["decisions"]["sources"]["session_discovery"] is True


def test_show_points_to_init_when_claude_settings_file_is_missing(
    repo: Path, tmp_path: Path, monkeypatch
):
    from repowise.cli.editor_integrations import claude_config

    settings_path = tmp_path / ".claude" / "settings.json"
    monkeypatch.setattr(claude_config, "_claude_code_settings_path", lambda: settings_path)
    monkeypatch.setattr(claude_config, "_plugin_ships_capture_hook", lambda: False)
    _write(repo, "decisions:\n  enabled: true\n  capture_prompt: true\n")

    result = _run("decision", "config", "show", str(repo))

    assert result.exit_code == 0, result.output
    assert "Run `repowise init`" in result.output
    assert "Re-run `repowise decision config capture-prompt --on`." not in result.output


def test_show_recommends_capture_prompt_when_settings_file_lacks_hook(
    repo: Path, tmp_path: Path, monkeypatch
):
    from repowise.cli.editor_integrations import claude_config

    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(claude_config, "_claude_code_settings_path", lambda: settings_path)
    monkeypatch.setattr(claude_config, "_plugin_ships_capture_hook", lambda: False)
    _write(repo, "decisions:\n  enabled: true\n  capture_prompt: true\n")

    result = _run("decision", "config", "show", str(repo))

    assert result.exit_code == 0, result.output
    assert "Re-run `repowise decision config capture-prompt --on`." in result.output
    assert "Run `repowise init`" not in result.output


def test_update_mining_writes_and_a_later_preset_keeps_it(repo: Path):
    result = _run("decision", "config", "update-mining", "--on", str(repo))
    assert result.exit_code == 0, result.output
    assert _config(repo)["decisions"]["update_mining"] is True

    result = _run("decision", "config", "preset", "full", str(repo))
    assert result.exit_code == 0, result.output
    assert _config(repo)["decisions"]["update_mining"] is True

    result = _run("decision", "config", "update-mining", "--off", str(repo))
    assert result.exit_code == 0, result.output
    assert _config(repo)["decisions"]["update_mining"] is False
    shown = _run("decision", "config", "show", str(repo), "--format", "json")
    assert json.loads(shown.output)["policy"]["update_mining"] is False


def test_session_start_writes_and_a_later_preset_keeps_it(repo: Path):
    shown = _run("decision", "config", "show", str(repo), "--format", "json")
    assert json.loads(shown.output)["policy"]["session_start"] is False

    result = _run("decision", "config", "session-start", "--on", str(repo))
    assert result.exit_code == 0, result.output
    assert _config(repo)["decisions"]["session_start"] is True
    assert "Session start: on" in result.output

    result = _run("decision", "config", "preset", "full", str(repo))
    assert result.exit_code == 0, result.output
    assert _config(repo)["decisions"]["session_start"] is True

    result = _run("decision", "config", "session-start", "--off", str(repo))
    assert result.exit_code == 0, result.output
    assert "session_start" not in _config(repo)["decisions"]



def test_upkeep_prompt_writes_and_installs_its_shell_entry(repo: Path, monkeypatch, tmp_path):
    from repowise.cli.editor_integrations import claude_config

    calls = []
    monkeypatch.setattr(claude_config, "set_claude_code_capture_hook", calls.append)

    result = _run("decision", "config", "upkeep-prompt", "--on", str(repo))
    assert result.exit_code == 0, result.output
    assert _config(repo)["decisions"]["upkeep_prompt"] is True
    assert calls == [True]

    result = _run("decision", "config", "upkeep-prompt", "--off", str(repo))
    assert result.exit_code == 0, result.output
    assert "decisions" not in _config(repo)  # off is the default, so nothing is written
    assert calls == [True]


# ---------------------------------------------------------------------------
# mode
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("name", "stored"), [("off", "off"), ("read-only", "read_only")])
def test_mode_writes_one_key(repo: Path, name: str, stored: str):
    result = _run("decision", "config", "mode", name, str(repo), "--format", "json")

    assert result.exit_code == 0, result.output
    block = _config(repo)["decisions"]
    assert block["mode"] == stored
    assert "capture_prompt" not in block and "agent_acceptance" not in block
    assert json.loads(result.output)["policy"]["mode"] == stored


def test_mode_full_leaves_no_mode_key_and_resets_switches(repo: Path):
    _write(repo, "decisions:\n  mode: read_only\n  upkeep_prompt: true\n")

    result = _run("decision", "config", "mode", "full", str(repo))

    assert result.exit_code == 0, result.output
    block = _config(repo).get("decisions") or {}
    assert "mode" not in block
    assert "upkeep_prompt" not in block


def test_a_preset_keeps_the_mode(repo: Path):
    _write(repo, "decisions:\n  mode: read_only\n")

    result = _run("decision", "config", "preset", "balanced", str(repo))

    assert result.exit_code == 0, result.output
    assert _config(repo)["decisions"]["mode"] == "read_only"


def test_mode_dry_run_names_the_change(repo: Path):
    result = _run("decision", "config", "mode", "off", str(repo), "--dry-run")

    assert result.exit_code == 0, result.output
    assert "mode: full -> off" in result.output
    assert not (repo / ".repowise" / "config.yaml").exists()


@pytest.mark.parametrize(
    ("block", "line"),
    [
        ("  mode: read_only\n  sync: true\n", "Sync: pull only"),
        ("  sync: true\n", "Sync: on"),
        ("  enabled: false\n  mode: read_only\n  sync: true\n", None),
        ("  enabled: false\n  sync: true\n", None),
    ],
)
def test_sync_line_matches_what_sync_will_run(repo: Path, block: str, line: str | None):
    """The sync line names a pull only when ``decision pull`` would run one."""
    from repowise.core.analysis.decisions.policy_store import load_policy

    _write(repo, "decisions:\n" + block)

    result = _run("decision", "config", "show", str(repo))

    assert result.exit_code == 0, result.output
    if line is None:
        assert "Sync:" not in result.output
        assert not load_policy(repo).policy.pulls
    else:
        assert line in result.output
        assert load_policy(repo).policy.pulls


# ---------------------------------------------------------------------------
# A required switch
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "llm",
        "config agent-acceptance",
        "config approval",
        "config sync",
        "config update-mining",
        "config session-start",
        "config upkeep-prompt",
        "config capture-prompt",
    ],
)
def test_a_switch_is_refused_without_on_or_off(repo: Path, command: str):
    result = _run("decision", *command.split(), str(repo))

    assert result.exit_code == 2, result.output
    assert "Missing option '--on'" in result.output
    assert not (repo / ".repowise" / "config.yaml").exists()


def test_no_required_option_names_a_default():
    """Click 8.5 takes a written ``default=None`` as the value given, so the
    command runs with it instead of asking for the option."""
    import repowise.cli

    named = []
    for path in Path(repowise.cli.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "option":
                given = {k.arg: k.value for k in node.keywords}
                required = getattr(given.get("required"), "value", False)
                if required and "default" in given:
                    named.append(f"{path.name}:{node.lineno}")
    assert named == []
