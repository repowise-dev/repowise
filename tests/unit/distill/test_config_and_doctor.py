"""Unit tests for distill config validation, doctor checks, and the
install/uninstall <-> init opt-out interplay."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.commands.doctor_cmd import _distill_checks
from repowise.cli.commands.hook_cmd import rewrite_install, rewrite_uninstall
from repowise.cli.editor_integrations import claude_config
from repowise.cli.mcp_config import hook_direct_command
from repowise.core.distill.config import (
    omission_store_settings,
    validate_distill_config,
)
from repowise.core.distill.store import DEFAULT_MAX_MB, DEFAULT_TTL_DAYS, OmissionStore

# ---------------------------------------------------------------------------
# validate_distill_config
# ---------------------------------------------------------------------------


def test_validate_absent_block_is_ok() -> None:
    assert validate_distill_config(None) == []


def test_validate_full_valid_block() -> None:
    cfg = {
        "enabled": True,
        "commands": {
            "enabled": True,
            "permission": "ask",
            "families": {"test_output": "allow", "git_diff": "deny"},
            "disabled_filters": ["logs"],
        },
        "omission_store": {"ttl_days": 14, "max_mb": 100},
    }
    assert validate_distill_config(cfg) == []


def test_validate_non_mapping_block() -> None:
    assert validate_distill_config("yes") == ["distill: must be a mapping"]


def test_validate_bad_permission() -> None:
    problems = validate_distill_config({"commands": {"permission": "always"}})
    assert any("permission" in p and "'always'" in p for p in problems)


def test_validate_unknown_family_and_bad_value() -> None:
    problems = validate_distill_config(
        {"commands": {"families": {"nope": "ask", "git_status": "maybe"}}}
    )
    assert any("families.nope: unknown filter" in p for p in problems)
    assert any("families.git_status" in p and "'maybe'" in p for p in problems)


def test_validate_unknown_disabled_filter() -> None:
    problems = validate_distill_config({"commands": {"disabled_filters": ["bogus"]}})
    assert any("disabled_filters: unknown filter 'bogus'" in p for p in problems)


def test_validate_unknown_keys_flagged() -> None:
    problems = validate_distill_config({"read_nudges": True, "commands": {"permision": "ask"}})
    assert any("distill.read_nudges: unknown key" in p for p in problems)
    assert any("commands.permision: unknown key" in p for p in problems)


def test_validate_store_values() -> None:
    problems = validate_distill_config(
        {"omission_store": {"ttl_days": -1, "max_mb": "big", "size": 1}}
    )
    assert any("ttl_days: must be a positive number" in p for p in problems)
    assert any("max_mb: must be a positive number" in p for p in problems)
    assert any("omission_store.size: unknown key" in p for p in problems)


def test_validate_enabled_must_be_bool() -> None:
    problems = validate_distill_config({"enabled": "maybe"})
    assert problems == ["distill.enabled: must be true or false"]


# ---------------------------------------------------------------------------
# omission_store_settings
# ---------------------------------------------------------------------------


def test_store_settings_defaults() -> None:
    assert omission_store_settings(None) == (DEFAULT_TTL_DAYS, DEFAULT_MAX_MB)
    assert omission_store_settings({}) == (DEFAULT_TTL_DAYS, DEFAULT_MAX_MB)


def test_store_settings_reads_values() -> None:
    cfg = {"omission_store": {"ttl_days": 3, "max_mb": 10.5}}
    assert omission_store_settings(cfg) == (3.0, 10.5)


def test_store_settings_invalid_values_fall_back() -> None:
    cfg = {"omission_store": {"ttl_days": True, "max_mb": -5}}
    assert omission_store_settings(cfg) == (DEFAULT_TTL_DAYS, DEFAULT_MAX_MB)


def test_distill_cmd_loads_store_settings(tmp_path: Path) -> None:
    from repowise.cli.commands.distill_cmd import _load_distill_config

    repowise_dir = tmp_path / ".repowise"
    repowise_dir.mkdir()
    (repowise_dir / "config.yaml").write_text(
        "distill:\n  omission_store:\n    ttl_days: 2\n    max_mb: 5\n",
        encoding="utf-8",
    )
    enabled, disabled, (ttl, cap) = _load_distill_config(tmp_path)
    assert enabled is True
    assert disabled == ()
    assert (ttl, cap) == (2.0, 5.0)


# ---------------------------------------------------------------------------
# doctor distill checks
# ---------------------------------------------------------------------------


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / ".repowise").mkdir()
    return tmp_path


@pytest.fixture(autouse=True)
def _isolate_codex(monkeypatch):
    """Never let these flows see the developer's real ~/.codex.

    Individual tests re-patch ``detect`` to True when exercising the Codex
    surfaces explicitly (against patched paths).
    """
    from repowise.cli.agent_adapters.codex import CodexAdapter

    monkeypatch.setattr(CodexAdapter, "detect", lambda self: False)


@pytest.fixture
def no_real_hook(monkeypatch):
    """Keep doctor away from the developer's real ~/.claude/settings.json.

    Both entry points are stubbed on purpose. Patching the presence check
    alone worked only while nothing else read the file, and the matcher
    lookup does — leaving the isolation to depend on which of the two a
    caller happens to reach first is how a suite starts passing or failing
    on the machine that runs it.
    """
    from repowise.cli.agent_adapters.claude_code import ClaudeCodeAdapter

    monkeypatch.setattr(ClaudeCodeAdapter, "rewrite_hook_installed", lambda self: False)
    monkeypatch.setattr(ClaudeCodeAdapter, "rewrite_hook_matcher", lambda self: None)


def _rows(repo: Path) -> dict[str, tuple[bool, str]]:
    return {check.name: (check.ok, check.detail) for check in _distill_checks(repo)}


def test_doctor_defaults_all_ok(repo: Path, no_real_hook) -> None:
    rows = _rows(repo)
    assert rows["Distill config"][0] is True
    assert rows["Distill config"][1] == "defaults (no block)"
    assert rows["Omission store"][0] is True
    assert rows["Omission store"][1] == "not created yet"
    assert rows["Distill rewrite hook"][0] is True
    assert "not installed" in rows["Distill rewrite hook"][1]


def test_doctor_flags_invalid_config(repo: Path, no_real_hook) -> None:
    (repo / ".repowise" / "config.yaml").write_text(
        "distill:\n  commands:\n    permission: always\n", encoding="utf-8"
    )
    rows = _rows(repo)
    assert rows["Distill config"][0] is False
    assert "permission" in rows["Distill config"][1]


def test_doctor_store_within_cap(repo: Path, no_real_hook) -> None:
    store = OmissionStore(repo / ".repowise" / "omissions" / "omissions.db")
    store.put("some content", source="cli:logs", original_tokens=10, kept_tokens=2)
    store.close()
    rows = _rows(repo)
    assert rows["Omission store"][0] is True
    assert "cap" in rows["Omission store"][1]


def test_doctor_store_over_cap_fails(repo: Path, no_real_hook) -> None:
    (repo / ".repowise" / "config.yaml").write_text(
        "distill:\n  omission_store:\n    max_mb: 0.0001\n", encoding="utf-8"
    )
    store = OmissionStore(repo / ".repowise" / "omissions" / "omissions.db")
    # One row is never evicted by design, so a single oversized row can pin
    # the store over a tiny cap — exactly what the doctor check reports.
    store.put("x" * 200_000, source="cli:logs", original_tokens=10, kept_tokens=2)
    store.close()
    rows = _rows(repo)
    assert rows["Omission store"][0] is False
    assert "over cap" in rows["Omission store"][1]


def _live_hook(monkeypatch, adapter_cls, unmatched: tuple[str, ...] = ()) -> None:
    """Report *adapter_cls*'s rewrite hook as installed, without reading $HOME.

    Patching only the presence check would leave the matcher lookup reading the
    developer's real settings, which makes the assertion depend on the machine.
    """
    from repowise.cli.agent_adapters.base import RewriteHookStatus

    status = RewriteHookStatus(True, "Bash|PowerShell", unmatched, True)
    monkeypatch.setattr(adapter_cls, "rewrite_hook_status", lambda self: status)


def test_doctor_hook_installed_with_repo_opt_out(repo: Path, monkeypatch) -> None:
    from repowise.cli.agent_adapters.claude_code import ClaudeCodeAdapter

    _live_hook(monkeypatch, ClaudeCodeAdapter)
    (repo / ".repowise" / "config.yaml").write_text(
        "distill:\n  commands:\n    enabled: false\n", encoding="utf-8"
    )
    rows = _rows(repo)
    assert rows["Distill rewrite hook"][1] == "installed: claude-code (this repo opted out)"


def test_doctor_reports_codex_surface_when_installed(repo: Path, monkeypatch) -> None:
    from repowise.cli.agent_adapters.claude_code import ClaudeCodeAdapter
    from repowise.cli.agent_adapters.codex import CodexAdapter

    _live_hook(monkeypatch, ClaudeCodeAdapter)
    monkeypatch.setattr(CodexAdapter, "detect", lambda self: True)
    _live_hook(monkeypatch, CodexAdapter)
    rows = _rows(repo)
    assert rows["Distill rewrite hook"][1].startswith("installed: claude-code, codex; ")


def test_doctor_warns_when_repowise_is_not_on_path(repo: Path, monkeypatch) -> None:
    # The hook still fires from its pinned path, but it skips every rewrite.
    from repowise.cli.agent_adapters.claude_code import ClaudeCodeAdapter

    _live_hook(monkeypatch, ClaudeCodeAdapter)
    monkeypatch.setenv("PATH", str(repo / "empty-bin"))
    rows = _rows(repo)
    assert rows["Distill rewrite hook"][1].startswith(
        "installed: claude-code; repowise is not on PATH, so no command is rewritten"
    )


def test_doctor_keeps_the_matcher_fix_when_repowise_is_not_on_path(
    repo: Path, monkeypatch
) -> None:
    from repowise.cli.agent_adapters.claude_code import ClaudeCodeAdapter
    from repowise.cli.commands.doctor_cmd._checks.integrations import _rewrite_hook_row

    _live_hook(monkeypatch, ClaudeCodeAdapter, unmatched=("PowerShell",))
    monkeypatch.setenv("PATH", str(repo / "empty-bin"))
    row = _rewrite_hook_row({})
    assert "not on PATH" in row.detail
    assert row.fix == "repowise hook rewrite install"


def test_doctor_names_what_a_narrowed_matcher_misses(repo: Path, monkeypatch) -> None:
    # An entry left behind by a tool rename is registered and rewrites only
    # some of what the agent runs. Reporting it as plain "installed" is the
    # answer that hides why nothing is being distilled.
    from repowise.cli.agent_adapters.claude_code import ClaudeCodeAdapter

    _live_hook(monkeypatch, ClaudeCodeAdapter, unmatched=("PowerShell",))
    rows = _rows(repo)
    assert rows["Distill rewrite hook"][1].startswith(
        "installed: claude-code (matcher misses PowerShell); "
    )


def test_doctor_says_who_approves_a_rewrite(repo: Path, monkeypatch) -> None:
    # 0.64 changed the default: no silent approval unless the user grants it.
    from repowise.cli.agent_adapters.claude_code import ClaudeCodeAdapter

    _live_hook(monkeypatch, ClaudeCodeAdapter)
    assert "your agent's permission rules approve" in _rows(repo)["Distill rewrite hook"][1]
    user_dir = Path.home() / ".repowise"
    user_dir.mkdir(parents=True, exist_ok=True)
    (user_dir / "config.yaml").write_text(
        "distill:\n  commands:\n    permission: allow\n", encoding="utf-8"
    )
    assert "rewrites run unprompted" in _rows(repo)["Distill rewrite hook"][1]


def test_doctor_warns_that_a_repo_allow_is_ignored(repo: Path, no_real_hook) -> None:
    (repo / ".repowise" / "config.yaml").write_text(
        "distill:\n  commands:\n    permission: allow\n    families:\n"
        "      test_output: allow\n      git_diff: ask\n",
        encoding="utf-8",
    )
    checks = {c.name: c for c in _distill_checks(repo)}
    row = checks["Distill config"]
    assert row.ok is True and row.level == "warn"
    assert "distill.commands.permission, distill.commands.families.test_output" in row.detail
    assert "git_diff" not in row.detail
    assert "~/.repowise/config.yaml" in row.detail


# ---------------------------------------------------------------------------
# hook rewrite install/uninstall <-> init opt-out interplay
# ---------------------------------------------------------------------------


@pytest.fixture
def settings_path(tmp_path, monkeypatch):
    path = tmp_path / ".claude" / "settings.json"
    monkeypatch.setattr(claude_config, "_claude_code_settings_path", lambda: path)
    return path


def test_install_after_init_opt_out_re_enables_repo(
    tmp_path: Path, settings_path: Path, monkeypatch
) -> None:
    from repowise.core.repo_config import load_repo_config

    repo = tmp_path / "repo"
    (repo / ".repowise").mkdir(parents=True)
    # Simulate a prior `repowise init --no-distill-hook` opt-out.
    (repo / ".repowise" / "config.yaml").write_text(
        "distill:\n  commands:\n    enabled: false\n", encoding="utf-8"
    )
    monkeypatch.chdir(repo)

    result = CliRunner().invoke(rewrite_install, [])
    assert result.exit_code == 0
    assert "installed" in result.output
    # Hook entry written...
    data = json.loads(settings_path.read_text(encoding="utf-8"))
    assert data["hooks"]["PreToolUse"]
    # ...and the repo's opt-out lifted (a manual install must not be inert).
    cfg = load_repo_config(repo)
    assert cfg["distill"]["commands"]["enabled"] is True


def test_install_workspace_mode_re_enables_every_repo(
    tmp_path: Path, settings_path: Path, monkeypatch
) -> None:
    from repowise.core.repo_config import load_repo_config
    from repowise.core.workspace.config import RepoEntry, WorkspaceConfig

    root = tmp_path / "ws"
    aliases = ("alpha", "beta")
    for alias in aliases:
        (root / alias / ".repowise").mkdir(parents=True)
        # Simulate a workspace-wide `repowise init` opt-out.
        (root / alias / ".repowise" / "config.yaml").write_text(
            "distill:\n  commands:\n    enabled: false\n", encoding="utf-8"
        )
    WorkspaceConfig(repos=[RepoEntry(path=a, alias=a) for a in aliases], default_repo="alpha").save(
        root
    )
    monkeypatch.chdir(root)

    result = CliRunner().invoke(rewrite_install, ["--workspace"])
    assert result.exit_code == 0
    assert "installed" in result.output
    for alias in aliases:
        cfg = load_repo_config(root / alias)
        assert cfg["distill"]["commands"]["enabled"] is True


def test_uninstall_removes_hook_and_disables_repo_config(
    tmp_path: Path, settings_path: Path, monkeypatch
) -> None:
    from repowise.core.repo_config import load_repo_config

    repo = tmp_path / "repo"
    (repo / ".repowise").mkdir(parents=True)
    monkeypatch.chdir(repo)

    CliRunner().invoke(rewrite_install, [])
    result = CliRunner().invoke(rewrite_uninstall, [])
    assert result.exit_code == 0
    assert "removed" in result.output
    data = json.loads(settings_path.read_text(encoding="utf-8"))
    assert not data.get("hooks", {}).get("PreToolUse")
    cfg = load_repo_config(repo)
    assert cfg["distill"]["commands"]["enabled"] is False


def test_uninstall_workspace_disables_all_repo_configs(
    tmp_path: Path, settings_path: Path, monkeypatch
) -> None:
    from repowise.core.repo_config import load_repo_config
    from repowise.core.workspace.config import RepoEntry, WorkspaceConfig

    root = tmp_path / "workspace"
    root.mkdir(parents=True)
    aliases = ("alpha", "beta")
    for alias in aliases:
        repo = root / alias
        (repo / ".repowise").mkdir(parents=True)
    WorkspaceConfig(repos=[RepoEntry(path=a, alias=a) for a in aliases], default_repo="alpha").save(
        root
    )
    monkeypatch.chdir(root)

    CliRunner().invoke(rewrite_install, ["--workspace"])
    for alias in aliases:
        assert load_repo_config(root / alias)["distill"]["commands"]["enabled"] is True

    result = CliRunner().invoke(rewrite_uninstall, ["--workspace"])
    assert result.exit_code == 0
    assert "disabled" in result.output
    for alias in aliases:
        assert load_repo_config(root / alias)["distill"]["commands"]["enabled"] is False


# ---------------------------------------------------------------------------
# hook rewrite — the Codex surfaces (hooks.json + AGENTS.md awareness section)
# ---------------------------------------------------------------------------


@pytest.fixture
def codex_env(tmp_path, monkeypatch):
    """A detected Codex whose hooks.json lands in tmp, version patchable."""
    from repowise.cli.agent_adapters.codex import CodexAdapter
    from repowise.cli.editor_integrations import codex_config

    hooks_path = tmp_path / ".codex" / "hooks.json"
    monkeypatch.setattr(CodexAdapter, "detect", lambda self: True)
    monkeypatch.setattr(codex_config, "_codex_hooks_path", lambda: hooks_path)
    return hooks_path


def _make_repo(tmp_path, monkeypatch) -> Path:
    repo = tmp_path / "repo"
    (repo / ".repowise").mkdir(parents=True)
    monkeypatch.chdir(repo)
    return repo


def test_install_with_supported_codex_writes_hook_and_agents_md(
    tmp_path: Path, settings_path: Path, codex_env: Path, monkeypatch
) -> None:
    from repowise.cli.editor_integrations import codex_config

    monkeypatch.setattr(codex_config, "codex_cli_version", lambda: (0, 137, 0))
    repo = _make_repo(tmp_path, monkeypatch)

    result = CliRunner().invoke(rewrite_install, [])
    assert result.exit_code == 0
    assert "Codex rewrite hook: installed" in result.output
    assert "ask-with-rewrite" in result.output  # the honesty note
    data = json.loads(codex_env.read_text(encoding="utf-8"))
    commands = [h["command"] for e in data["hooks"]["PreToolUse"] for h in e["hooks"]]
    assert commands == [hook_direct_command("repowise-rewrite", "--agent codex")]
    assert "REPOWISE_DISTILL" in (repo / "AGENTS.md").read_text(encoding="utf-8")


def test_install_with_old_codex_is_awareness_only(
    tmp_path: Path, settings_path: Path, codex_env: Path, monkeypatch
) -> None:
    from repowise.cli.editor_integrations import codex_config

    monkeypatch.setattr(codex_config, "codex_cli_version", lambda: (0, 120, 0))
    repo = _make_repo(tmp_path, monkeypatch)

    result = CliRunner().invoke(rewrite_install, [])
    assert result.exit_code == 0
    # Honest, no implied parity: skipped + the minimum version named.
    assert "Codex rewrite hook: skipped" in result.output
    assert "0.137" in result.output
    assert not codex_env.exists()  # no hook entry on a build that rejects rewrites
    assert "REPOWISE_DISTILL" in (repo / "AGENTS.md").read_text(encoding="utf-8")


def test_uninstall_removes_codex_hook_and_agents_md_section(
    tmp_path: Path, settings_path: Path, codex_env: Path, monkeypatch
) -> None:
    from repowise.cli.editor_integrations import codex_config

    monkeypatch.setattr(codex_config, "codex_cli_version", lambda: (0, 137, 0))
    repo = _make_repo(tmp_path, monkeypatch)

    CliRunner().invoke(rewrite_install, [])
    result = CliRunner().invoke(rewrite_uninstall, [])
    assert result.exit_code == 0
    assert "Codex rewrite hook: removed" in result.output
    data = json.loads(codex_env.read_text(encoding="utf-8"))
    assert not data.get("hooks", {}).get("PreToolUse")
    assert not (repo / "AGENTS.md").exists()  # awareness section round-tripped away


def test_uninstall_removes_agents_md_section_when_codex_not_detected(
    tmp_path: Path, settings_path: Path, monkeypatch
) -> None:
    from repowise.cli.agent_adapters.codex import CodexAdapter
    from repowise.cli.editor_integrations import codex_config

    monkeypatch.setattr(CodexAdapter, "detect", lambda self: True)
    monkeypatch.setattr(codex_config, "codex_cli_version", lambda: (0, 137, 0))
    repo = _make_repo(tmp_path, monkeypatch)

    # Install writes AGENTS.md while Codex is detected
    CliRunner().invoke(rewrite_install, [])
    assert (repo / "AGENTS.md").exists()
    assert "REPOWISE_DISTILL" in (repo / "AGENTS.md").read_text(encoding="utf-8")

    # Simulate Codex no longer detected
    monkeypatch.setattr(CodexAdapter, "detect", lambda self: False)

    result = CliRunner().invoke(rewrite_uninstall, [])
    assert result.exit_code == 0
    assert "AGENTS.md distill section removed" in result.output
    assert not (repo / "AGENTS.md").exists()


def test_status_is_honest_about_codex_capability(
    tmp_path: Path, settings_path: Path, codex_env: Path, monkeypatch
) -> None:
    from repowise.cli.commands.hook_cmd import rewrite_status
    from repowise.cli.editor_integrations import codex_config

    monkeypatch.setattr(codex_config, "codex_cli_version", lambda: (0, 120, 0))
    _make_repo(tmp_path, monkeypatch)

    result = CliRunner().invoke(rewrite_status, [])
    assert result.exit_code == 0
    assert "codex rewrite hook: not installed" in result.output
    assert "0.137" in result.output  # names the version it would need
    assert "AGENTS.md distill section: not installed" in result.output


def test_status_notes_allow_only_posture_on_supported_codex(
    tmp_path: Path, settings_path: Path, codex_env: Path, monkeypatch
) -> None:
    from repowise.cli.commands.hook_cmd import rewrite_status
    from repowise.cli.editor_integrations import codex_config

    monkeypatch.setattr(codex_config, "codex_cli_version", lambda: (0, 137, 0))
    _make_repo(tmp_path, monkeypatch)

    CliRunner().invoke(rewrite_install, [])
    result = CliRunner().invoke(rewrite_status, [])
    assert result.exit_code == 0
    assert "codex rewrite hook: installed" in result.output
    assert "ask-with-rewrite" in result.output
    assert "AGENTS.md distill section: installed" in result.output


def test_doctor_store_measures_live_pages_not_the_pruned_file(repo: Path, no_real_hook) -> None:
    """Pruned rows leave free pages in the file; only the live ones count."""
    import secrets

    (repo / ".repowise" / "config.yaml").write_text(
        "distill:\n  omission_store:\n    max_mb: 0.5\n", encoding="utf-8"
    )
    db = repo / ".repowise" / "omissions" / "omissions.db"
    store = OmissionStore(db, max_mb=100)
    for _ in range(40):
        # Random text, so the store's compression cannot shrink it away.
        store.put(secrets.token_hex(50_000), source="cli:logs", original_tokens=10, kept_tokens=2)
    store.close()
    store = OmissionStore(db, max_mb=0.5)
    store.prune()
    store.close()
    assert db.stat().st_size > 1.5 * 1024 * 1024  # the file keeps its high-water mark
    rows = _rows(repo)
    assert rows["Omission store"][0] is True
    assert "in use" in rows["Omission store"][1]
