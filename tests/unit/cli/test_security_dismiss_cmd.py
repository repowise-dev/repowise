"""``repowise security dismiss`` and ``security dismissals``, and the gate reading their file."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest
import yaml
from click.testing import CliRunner

from repowise.cli.commands.security_cmd import security_command
from repowise.core.analysis.security.dismissals import dismissals_path, today_utc
from tests.unit.analysis.test_security_gate_extras import KEY, _write, init_repo
from tests.unit.analysis.test_security_gate_extras import _commit as _commit_all

_AGENT_VARS = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CURSOR_AGENT", "CODEX_SANDBOX")


@pytest.fixture(autouse=True)
def _as_a_person(monkeypatch):
    for name in _AGENT_VARS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def repo(tmp_path):
    repo = init_repo(tmp_path)
    _write(repo, "tool.py", "import os\nos.system(cmd)\n")
    _commit_all(repo, "tool")
    return repo


def _run(repo, *args: str):
    return CliRunner().invoke(security_command, [*args, "--path", str(repo)])


def _check(repo, *args: str):
    return _run(repo, "check", "main...HEAD", *args)


def _finding_id(repo) -> str:
    doc = json.loads(_check(repo, "--format", "json").stdout)
    return doc["findings"][0]["fingerprint"][:8]


def _entries(repo) -> list[dict]:
    return yaml.safe_load(dismissals_path(repo).read_text(encoding="utf-8"))["dismissals"]


def test_dismissing_by_the_printed_id_passes_the_gate_and_lists_the_reason(repo):
    assert _check(repo).exit_code == 1
    fid = _finding_id(repo)
    assert fid in _check(repo).output
    result = _run(repo, "dismiss", fid, "--reason", "false_positive", "--note", "Fixed argv.")
    assert result.exit_code == 0, result.output
    assert "Commit it with the change" in result.output
    (entry,) = _entries(repo)
    assert entry["kind"] == "os_system" and entry["dismissed_by"] == "t <t@t.co>"
    after = _check(repo, "--format", "json")
    assert after.exit_code == 0, after.output
    (row,) = json.loads(after.stdout)["gate"]["suppressed"]
    assert row["source"] == "dismissal" and row["dismissal"]["note"] == "Fixed argv."


def test_a_high_finding_without_a_note_is_refused(repo):
    result = _run(repo, "dismiss", _finding_id(repo), "--reason", "false_positive")
    assert result.exit_code == 1
    assert "has no note" in result.output
    assert not dismissals_path(repo).exists()


def test_a_provider_key_cannot_be_a_test_fixture(repo):
    _write(repo, "cfg.py", f"AWS = '{KEY}'\n")
    _commit_all(repo, "key")
    doc = json.loads(_check(repo, "--format", "json").stdout)
    key = next(f for f in doc["findings"] if f["kind"] == "aws_access_key")
    result = _run(repo, "dismiss", key["fingerprint"][:8], "--reason", "test_fixture", "--note", "x")
    assert result.exit_code == 1 and "provider key format" in result.output
    ok = _run(repo, "dismiss", key["fingerprint"][:8], "--reason", "revoked", "--note", "Rotated.")
    assert ok.exit_code == 0, ok.output


def test_accepted_risk_needs_an_expiry_within_a_year(repo):
    fid = _finding_id(repo)
    args = ("dismiss", fid, "--reason", "accepted_risk", "--note", "Later.")
    assert "needs expires" in _run(repo, *args).output
    assert "at most 365 days" in _run(repo, *args, "--expires", "400d").output
    assert _run(repo, *args, "--expires", "90d").exit_code == 0
    (entry,) = _entries(repo)
    assert entry["expires"] == today_utc() + timedelta(days=90)


def test_an_unknown_id_says_how_to_name_a_history_only_secret(repo):
    result = _run(repo, "dismiss", "deadbeef", "--reason", "false_positive")
    assert result.exit_code == 1
    assert "--kind and --file" in result.output


def test_a_path_scope_dismisses_kinds_under_a_glob(repo):
    result = _run(
        repo,
        "dismiss",
        "--paths",
        "*.py",
        "--kinds",
        "os_system",
        "--reason",
        "test_fixture",
        "--note",
        "Scripts.",
    )
    assert result.exit_code == 0, result.output
    assert _check(repo).exit_code == 0


def test_an_agent_proposes_and_only_a_person_confirms(repo, monkeypatch):
    fid = _finding_id(repo)
    monkeypatch.setenv("CLAUDECODE", "1")
    result = _run(repo, "dismiss", fid, "--reason", "false_positive", "--note", "Fixed argv.")
    assert result.exit_code == 0 and "Proposed" in result.output
    (entry,) = _entries(repo)
    assert entry["proposed_by"] == "agent:claude_code" and "dismissed_by" not in entry
    assert _check(repo).exit_code == 1  # a proposal silences nothing
    refused = _run(repo, "dismissals", "confirm", entry["id"])
    assert refused.exit_code == 3
    monkeypatch.delenv("CLAUDECODE")
    assert _run(repo, "dismissals", "confirm", entry["id"]).exit_code == 0
    assert _entries(repo)[0]["dismissed_by"] == "t <t@t.co>"
    assert _check(repo).exit_code == 0


def _expired_entry(repo) -> None:
    fid = _finding_id(repo)
    assert _run(repo, "dismiss", fid, "--reason", "false_positive", "--note", "n").exit_code == 0
    raw = dismissals_path(repo).read_text(encoding="utf-8")
    yesterday = (today_utc() - timedelta(days=1)).isoformat()
    dismissals_path(repo).write_text(
        raw.replace("dismissed_at:", f"expires: {yesterday}\n  dismissed_at:"), encoding="utf-8"
    )


def test_an_expired_entry_fails_the_check_warns_the_gate_and_prunes(repo):
    _expired_entry(repo)
    gate = _check(repo)
    assert gate.exit_code == 1
    assert "1 dismissal(s) in .repowise/security-dismissals.yaml expired" in gate.output
    assert "expired" in gate.output
    check = _run(repo, "dismissals", "check", "--format", "json")
    assert check.exit_code == 1
    assert json.loads(check.stdout)["passed"] is False
    listed = json.loads(_run(repo, "dismissals", "list", "--format", "json").stdout)
    assert listed["dismissals"][0]["state"] == "expired"
    assert _run(repo, "dismissals", "prune").exit_code == 0
    assert _entries(repo) == []
    assert _run(repo, "dismissals", "check").exit_code == 0


def test_an_invalid_file_stops_the_gate_and_the_check(repo):
    path = dismissals_path(repo)
    path.parent.mkdir(exist_ok=True)
    path.write_text("version: 1\ndismissals:\n- reason: nope\n", encoding="utf-8")
    gate = _check(repo, "--format", "json")
    assert gate.exit_code == 2 and json.loads(gate.stdout)["error"] == "dismissals_invalid"
    check = _run(repo, "dismissals", "check", "--format", "json")
    assert check.exit_code == 2 and json.loads(check.stdout)["error"] == "dismissals_invalid"


def test_the_expiry_flag_takes_a_date(repo):
    fid = _finding_id(repo)
    until = (date.today() + timedelta(days=30)).isoformat()
    args = ("dismiss", fid, "--reason", "false_positive", "--note", "n", "--expires", until)
    assert _run(repo, *args).exit_code == 0
    assert _run(repo, "dismiss", fid, "--reason", "false_positive", "--expires", "soon").exit_code == 1
