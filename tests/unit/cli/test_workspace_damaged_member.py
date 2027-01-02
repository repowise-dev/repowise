"""One member whose wiki.db cannot be read must not stop a workspace update."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.exit_codes import EXIT_DEGRADED
from repowise.cli.helpers import load_state, save_state
from repowise.cli.main import cli
from repowise.core.analysis.health import HEALTH_ANALYZER_VERSION
from repowise.core.analysis.security.patterns import SECURITY_SCANNER_VERSION
from repowise.core.ingestion.extractor_claims import stamp_extractor_claims
from repowise.core.ingestion.language_set import stamp_supported_extensions
from repowise.core.pipeline.full_index import index_repo_full
from repowise.core.repo_config import config_fingerprint
from repowise.core.workspace.config import RepoEntry, WorkspaceConfig
from repowise.core.workspace.update import member_error, update_workspace
from tests.unit.cli.test_workspace_docs_pointer import (
    CURRENT_GIT_HISTORY,
    CURRENT_STORE_FORMAT,
    SYNC_POINTER_KEY,
    _commit_change,
    _git,
    _make_git_repo,
)

_DOCS_MODES = {
    "index-only": {"docs_enabled": False},
    "docs": {"docs_mode": "deterministic", "docs_enabled": True},
}


def _workspace(root: Path, docs_state: dict | None = None) -> tuple[Path, Path]:
    """``good`` and ``bad``, both indexed at HEAD, with ``bad``'s wiki.db damaged."""
    repos = []
    for alias in ("good", "bad"):
        repo = _make_git_repo(root / alias)
        asyncio.run(index_repo_full(repo))
        # Every stamp current, so only a new commit makes a member stale.
        state = {
            SYNC_POINTER_KEY: _git(repo, "rev-parse", "HEAD"),
            "config_fingerprint": config_fingerprint(repo),
            "health_analyzer_version": HEALTH_ANALYZER_VERSION,
            "security_scanner_version": SECURITY_SCANNER_VERSION,
            **(docs_state or _DOCS_MODES["index-only"]),
            **CURRENT_GIT_HISTORY,
            **CURRENT_STORE_FORMAT,
        }
        stamp_extractor_claims(state)
        stamp_supported_extensions(state)
        save_state(repo, state)
        repos.append(repo)
    WorkspaceConfig(
        version=1,
        repos=[RepoEntry(alias=r.parent.name, path=f"{r.parent.name}/repo") for r in repos],
    ).save(root)
    good, bad = repos
    for name in ("wiki.db", "wiki.db-wal", "wiki.db-shm"):
        (bad / ".repowise" / name).unlink(missing_ok=True)
    (bad / ".repowise" / "wiki.db").write_text("not a database", encoding="utf-8")
    return good, bad


def _update(root: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.chdir(root)
    monkeypatch.setenv("COLUMNS", "300")
    return CliRunner().invoke(cli, ["update", "--workspace"])


@pytest.mark.parametrize("mode", list(_DOCS_MODES))
@pytest.mark.parametrize("bad_is_behind", [False, True])
def test_a_damaged_member_is_named_and_the_others_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, bad_is_behind: bool
) -> None:
    good, bad = _workspace(tmp_path, _DOCS_MODES[mode])
    head = _commit_change(good, "c.py", "def gamma():\n    return 3\n", "add c.py")
    old = load_state(bad)[SYNC_POINTER_KEY]
    if bad_is_behind:
        _commit_change(bad, "c.py", "def gamma():\n    return 3\n", "add c.py")

    result = _update(tmp_path, monkeypatch)

    assert result.exit_code == EXIT_DEGRADED, result.output
    assert load_state(good)[SYNC_POINTER_KEY] == head
    assert load_state(bad)[SYNC_POINTER_KEY] == old
    assert "bad: its index cannot be read" in result.output
    assert "repowise init" in result.output
    assert "1 repo(s) failed to update (bad)" in result.output.strip().splitlines()[-1]


def test_a_damaged_member_is_not_called_up_to_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _workspace(tmp_path)

    # Twice: the first run must not record the member as refreshed.
    for _ in range(2):
        result = _update(tmp_path, monkeypatch)
        assert result.exit_code == EXIT_DEGRADED, result.output
        assert "bad: its index cannot be read" in result.output
        assert "1 repo(s) up to date" in result.output
        assert "All repos are up to date" not in result.output


def test_a_member_that_fails_its_restamp_and_its_update_is_named_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good, bad = _workspace(tmp_path)
    _commit_change(good, "c.py", "def gamma():\n    return 3\n", "add c.py")
    # A repair still owed is work the core pass sees and the scan does not.
    save_state(bad, {**load_state(bad), "pending_repair": {"base": "x", "steps": []}})

    result = _update(tmp_path, monkeypatch)

    assert "1 repo(s) failed to update (bad)" in result.output


def test_only_a_damaged_index_of_its_own_gets_the_recovery_steps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    damaged = sqlite3.DatabaseError("file is not a database")
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)

    assert "Move wiki.db" in member_error(damaged)
    locked = "database is locked"
    assert member_error(sqlite3.OperationalError(locked)) == locked
    # A configured database is not the member's wiki.db.
    monkeypatch.setenv("REPOWISE_DB_URL", "sqlite+aiosqlite:///shared.db")
    assert member_error(damaged) == "file is not a database"


def test_the_core_pass_reports_a_damaged_member_as_a_result(tmp_path: Path) -> None:
    """`repowise watch` restamps up-to-date members through the core pass."""
    good, _bad = _workspace(tmp_path)
    head = _commit_change(good, "c.py", "def gamma():\n    return 3\n", "add c.py")

    results = asyncio.run(
        update_workspace(tmp_path, WorkspaceConfig.load(tmp_path), run_hooks=False)
    )

    by_alias = {r.alias: r for r in results}
    assert by_alias["good"].updated and load_state(good)[SYNC_POINTER_KEY] == head
    assert "its index cannot be read" in by_alias["bad"].error
    assert by_alias["bad"].skipped_reason is None


def test_a_docs_member_with_a_held_prune_is_not_called_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from repowise.cli.commands.update_cmd import command, workspace

    config = WorkspaceConfig(version=1, repos=[RepoEntry(alias="held", path="held")])
    monkeypatch.setattr(command, "run_update", lambda **_: command.UpdateOutcome.PRUNE_REFUSED)

    tally = workspace._update_docs_members(tmp_path, config, {"held"}, {})
    outcome = workspace._workspace_outcome(prune_held=tally.prune_held, failed=tally.failed)

    assert (tally.updated, tally.failed, tally.changed) == (1, [], [])
    assert outcome == command.UpdateOutcome.PRUNE_REFUSED
    assert "failed to update" not in capsys.readouterr().out


def test_status_names_the_damaged_member_and_its_way_out(tmp_path: Path) -> None:
    _workspace(tmp_path)

    shown = " ".join(CliRunner().invoke(cli, ["status", str(tmp_path)]).output.split())
    output = CliRunner().invoke(cli, ["status", str(tmp_path), "--format", "json"]).output

    assert "1 with a damaged index" in shown
    assert "Move wiki.db" in shown
    assert "broken path mapping" not in shown
    assert "repowise init bad" not in shown
    rows = {r["alias"]: r for r in json.loads(output[output.index("{\n") :])["repos"]}
    assert rows["bad"]["damage"]["remedy"].startswith("Move wiki.db")
    assert rows["good"]["damage"] is None
