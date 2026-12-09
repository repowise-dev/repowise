"""The rewrite hook leaves alone any command a Claude Code deny or ask rule matches.

Claude Code matches permission rules against the command a hook returns, so a
rule written for ``make`` stops matching ``repowise distill ... make`` (#7019).
These tests pin that the hook checks the command as the agent wrote it, in
every settings file Claude Code reads rules from.
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

from repowise.cli import claude_rules, rewrite_hook
from repowise.cli.claude_rules import _forms, _pattern_matches, user_rule_for
from repowise.cli.rewrite_hook import BAIL_USER_RULE, decide


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / ".repowise").mkdir(parents=True)
    return root


def _settings(path: Path, deny=(), ask=(), allow=()) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"permissions": {"deny": list(deny), "ask": list(ask), "allow": list(allow)}}),
        encoding="utf-8",
    )


def _user_settings(**rules) -> None:
    _settings(Path.home() / ".claude" / "settings.json", **rules)


def _reason(command: str, cwd: Path, shell: str = "posix") -> str:
    return rewrite_hook._decide(command, str(cwd), shell)[1]


class TestPatternMatching:
    """Rows from Claude Code's documented wildcard table."""

    @pytest.mark.parametrize(
        ("pattern", "command", "expected"),
        [
            ("npm run build", "npm run build", True),
            ("npm run build", "npm run build --watch", False),
            ("npm run *", "npm run build", True),
            ("npm run *", "npm run", True),
            ("npm run *", "npm install", False),
            ("git log * main", "git log --oneline main", True),
            ("git log * main", "git log main", False),
            ("git * main", "git push origin main", True),
            ("ls *", "ls -la", True),
            ("ls *", "lsof", False),
            ("ls*", "lsof", True),
            ("* --help *", "npm --help x", True),
            ("* --help *", "npm --help", False),
            ("make:*", "make marker", True),
            ("make:*", "make", True),
            ("helm upgrade:*", "helm upgrade x --dry-run", True),
        ],
    )
    def test_documented_rows(self, pattern, command, expected) -> None:
        assert _pattern_matches(pattern, command) is expected

    def test_forms_cover_subcommands_assignments_and_wrappers(self) -> None:
        forms = _forms("FOO=1 timeout -s KILL 30 make marker && git status | head -5 2>/dev/null")
        assert {"make marker", "git status", "head -5"} <= forms

    @pytest.mark.parametrize(
        ("command", "inner"),
        [
            ("nice -n 5 make all", "make all"),
            ("nohup pytest -x", "pytest -x"),
            ("time cargo build", "cargo build"),
            ("stdbuf -o L pytest", "pytest"),
            ("command make", "make"),
            ("xargs grep foo", "grep foo"),
            ('"make" marker', "make marker"),
        ],
    )
    def test_wrappers_are_looked_through(self, command, inner) -> None:
        assert inner in _forms(command)


class TestDecideHonorsRules:
    def test_user_deny_rule_stops_the_rewrite(self, repo) -> None:
        # The #7019 repro: deny Bash(make:*), agent runs `make marker`.
        assert decide("make marker", str(repo)) is not None
        _user_settings(deny=["Bash(make:*)"])
        assert decide("make marker", str(repo)) is None
        assert _reason("make marker", repo) == BAIL_USER_RULE

    def test_user_ask_rule_stops_the_rewrite(self, repo) -> None:
        _user_settings(ask=["Bash(pip install *)"])
        assert decide("pip install somepkg", str(repo)) is None
        assert decide("git status", str(repo)) is not None

    def test_allow_rules_rewrite_and_allow(self, repo) -> None:
        _user_settings(allow=["Bash(make:*)"])
        assert decide("make marker", str(repo)).permission == "allow"

    def test_deny_beats_allow(self, repo) -> None:
        _user_settings(allow=["Bash(make *)"], deny=["Bash(make deploy)"])
        assert decide("make all", str(repo)).permission == "allow"
        assert decide("make deploy", str(repo)) is None

    def test_ask_beats_allow(self, repo) -> None:
        _user_settings(allow=["Bash(pytest *)"], ask=["Bash(pytest *)"])
        assert decide("pytest -x", str(repo)) is None

    def test_committed_project_allow_does_not_count(self, repo) -> None:
        # Shared project settings arrive with a clone; their deny still counts.
        _settings(repo / ".claude" / "settings.json", allow=["Bash(pip install *)"])
        assert decide("pip install x", str(repo)).permission == "ask"

    def test_local_and_managed_allow_count(self, repo, tmp_path) -> None:
        _settings(repo / ".claude" / "settings.local.json", allow=["Bash(pytest *)"])
        _settings(tmp_path / "managed-claude" / "managed-settings.json", allow=["Bash(make *)"])
        assert decide("pytest -x", str(repo)).permission == "allow"
        assert decide("make all", str(repo)).permission == "allow"

    @pytest.mark.parametrize(
        "command",
        ["FOO=1 pytest -x", "PYTEST" + " -x", "pytest -x && make"],
    )
    def test_allow_is_matched_strictly(self, repo, command) -> None:
        # An assignment, a different case or an unallowed part means no allow.
        _user_settings(allow=["Bash(pytest *)"])
        assert user_rule_for(command, str(repo)) is None

    def test_bare_bash_allow_allows_everything(self, repo) -> None:
        _user_settings(allow=["Bash"])
        assert user_rule_for("git status && pytest -x", str(repo)) == "allow"

    def test_glob_allow_is_not_a_tool_allow(self, repo) -> None:
        _user_settings(allow=["*"])
        assert user_rule_for("pytest -x", str(repo)) is None

    def test_unrelated_rule_leaves_rewrites_alone(self, repo) -> None:
        _user_settings(deny=["Bash(git push *)", "Read(./.env)", "mcp__*"])
        assert decide("git status", str(repo)) is not None
        assert decide("pytest -x", str(repo)) is not None

    def test_project_settings_committed_in_the_repo(self, repo) -> None:
        _settings(repo / ".claude" / "settings.json", deny=["Bash(pytest *)"])
        assert decide("pytest -x", str(repo)) is None

    def test_project_local_settings(self, repo) -> None:
        _settings(repo / ".claude" / "settings.local.json", ask=["Bash(git status)"])
        assert decide("git status", str(repo)) is None

    def test_settings_above_a_nested_cwd(self, repo) -> None:
        nested = repo / "packages" / "core"
        nested.mkdir(parents=True)
        _settings(repo / ".claude" / "settings.json", deny=["Bash(pytest *)"])
        assert decide("pytest -x", str(nested)) is None

    def test_claude_project_dir(self, repo, tmp_path, monkeypatch) -> None:
        project = tmp_path / "elsewhere"
        _settings(project / ".claude" / "settings.json", deny=["Bash(pytest *)"])
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project))
        assert decide("pytest -x", str(repo)) is None

    def test_claude_config_dir(self, repo, tmp_path, monkeypatch) -> None:
        config_dir = tmp_path / "claude-config"
        _settings(config_dir / "settings.json", deny=["Bash(pytest *)"])
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config_dir))
        assert decide("pytest -x", str(repo)) is None

    def test_server_managed_cache(self, repo) -> None:
        _settings(Path.home() / ".claude" / "remote-settings.json", deny=["Bash(make *)"])
        assert decide("make all", str(repo)) is None

    def test_managed_settings_and_drop_ins(self, repo, tmp_path) -> None:
        managed = tmp_path / "managed-claude"  # see conftest
        _settings(managed / "managed-settings.json", deny=["Bash(helm upgrade *)"])
        _settings(managed / "managed-settings.d" / "20-security.json", deny=["Bash(pip install *)"])
        assert decide("helm upgrade app chart --dry-run", str(repo)) is None
        assert decide("pip install x", str(repo)) is None
        assert decide("git status", str(repo)) is not None

    @pytest.mark.parametrize(
        "command",
        [
            "git status && make",
            "make; git status",
            "pytest -q | head -5",
            "ls && make all 2>/dev/null",
            "FOO=1 make all",
        ],
    )
    def test_any_subcommand_matching_stops_the_rewrite(self, repo, command) -> None:
        assert decide(command, str(repo)) is not None
        _user_settings(deny=["Bash(make *)", "Bash(head *)"])
        assert decide(command, str(repo)) is None

    @pytest.mark.parametrize("rule", ["Bash", "Bash(*)", "*", "PowerShell"])
    def test_whole_tool_rules(self, repo, rule) -> None:
        _user_settings(ask=[rule])
        assert decide("git status", str(repo)) is None

    def test_powershell_rule(self, repo) -> None:
        _user_settings(deny=["PowerShell(Git Status)"])
        assert decide("git status", str(repo), shell="powershell") is None

    def test_broken_settings_file_is_skipped(self, repo) -> None:
        path = Path.home() / ".claude" / "settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")
        assert decide("git status", str(repo)) is not None

    def test_a_failure_reads_as_ask(self, repo, monkeypatch) -> None:
        def boom(*_a):
            raise RuntimeError("x")

        monkeypatch.setattr(claude_rules, "settings_files", boom)
        assert user_rule_for("git status", str(repo)) == "ask"


def test_hook_emits_nothing_for_a_denied_command(monkeypatch, repo) -> None:
    _user_settings(deny=["Bash(make:*)"])
    payload = {
        "session_id": "s1",
        "cwd": str(repo),
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "make marker"},
    }
    stdout = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "argv", ["repowise-rewrite"])
    with pytest.raises(SystemExit):
        rewrite_hook.main()
    assert stdout.getvalue() == ""
