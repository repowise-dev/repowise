"""CLI coverage for ``repowise security scan``."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from click.testing import CliRunner

from repowise.cli.commands.security_cmd import security_command
from repowise.cli.main import cli


def test_security_scan_without_history_prints_stub_hint() -> None:
    result = CliRunner().invoke(cli, ["security", "scan"])

    assert result.exit_code == 0, result.output
    assert "Working-tree scanning runs automatically" in result.output
    assert "--history" in result.output


def test_security_scan_help_lists_history_flags() -> None:
    result = CliRunner().invoke(cli, ["security", "scan", "--help"])

    assert result.exit_code == 0
    assert "--history" in result.output
    assert "--since" in result.output
    assert "--to" in result.output
    assert "--all-patterns" in result.output
    # ``--output`` still works but is hidden: the machine-readable axis is
    # spelled ``--format`` everywhere now, and --help documents one name.
    assert "--format" in result.output
    assert "--output" not in result.output


@dataclass
class _FakeSummary:
    commits_scanned: int = 2
    blobs_scanned: int = 3
    files_scanned: int = 4
    findings_inserted: int = 1
    by_severity: dict[str, int] = field(default_factory=lambda: {"high": 1})
    by_kind: dict[str, int] = field(default_factory=lambda: {"hardcoded_secret": 1})


async def _fake_init_db(_engine: object) -> None:
    return None


class _FakeScanner:
    last_kwargs: ClassVar[dict[str, Any]] = {}

    def __init__(self, _session: object, _repo_id: object) -> None:
        pass

    async def scan_history(self, *_args: object, **kwargs: object) -> _FakeSummary:
        type(self).last_kwargs = dict(kwargs)
        return _FakeSummary()


def test_security_scan_history_json_wires_secrets_only_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".repowise").mkdir()
    _git(repo, "init", "-q")

    target = SimpleNamespace(
        is_workspace=False,
        repo_path=repo,
        notice=lambda *_a, **_k: None,
        primary_path=lambda: None,
        single_repo_path=lambda: repo,
    )

    async def _fake_get_repository_by_path(_session: object, _path: str) -> object:
        return SimpleNamespace(id=1)

    class _FakeSessionCtx:
        async def __aenter__(self) -> SimpleNamespace:
            return SimpleNamespace(commit=self._commit)

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def _commit(self) -> None:
            return None

    monkeypatch.setattr(
        "repowise.cli.commands.security_cmd.resolve_command_target",
        lambda path=None: target,
    )
    monkeypatch.setattr(
        "repowise.cli.commands.security_cmd.ensure_repowise_dir",
        lambda _p: None,
    )
    monkeypatch.setattr(
        "repowise.cli.commands.security_cmd.get_db_url_for_repo",
        lambda _p: "sqlite+aiosqlite:///:memory:",
    )
    monkeypatch.setattr(
        "repowise.cli.commands.security_cmd.run_async",
        lambda coro: __import__("asyncio").run(coro),
    )

    # Patch modules imported inside the command body.
    import repowise.core.analysis.history_scan as history_scan
    import repowise.core.persistence as persistence
    import repowise.core.persistence.crud as crud

    monkeypatch.setattr(history_scan, "HistorySecurityScanner", _FakeScanner)
    monkeypatch.setattr(persistence, "create_engine", lambda _url: object())
    monkeypatch.setattr(persistence, "create_session_factory", lambda _engine: object())
    monkeypatch.setattr(persistence, "init_db", _fake_init_db)
    monkeypatch.setattr(persistence, "get_session", lambda _sf: _FakeSessionCtx())
    monkeypatch.setattr(crud, "get_repository_by_path", _fake_get_repository_by_path)

    _FakeScanner.last_kwargs = {}
    result = CliRunner().invoke(
        security_command,
        ["scan", "--history", "--path", str(repo), "--output", "json"],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["commits_scanned"] == 2
    assert payload["findings_inserted"] == 1
    assert _FakeScanner.last_kwargs.get("secrets_only") is True
    assert _FakeScanner.last_kwargs.get("since") is None
    assert _FakeScanner.last_kwargs.get("to") is None


def test_security_scan_history_all_patterns_disables_secrets_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".repowise").mkdir()
    _git(repo, "init", "-q")
    _git(repo, "commit", "-qm", "i", "--allow-empty")
    _git(repo, "tag", "v1.0.0")

    target = SimpleNamespace(
        is_workspace=False,
        repo_path=repo,
        notice=lambda *_a, **_k: None,
        primary_path=lambda: None,
        single_repo_path=lambda: repo,
    )

    async def _fake_get_repository_by_path(_session: object, _path: str) -> object:
        return SimpleNamespace(id=1)

    class _FakeSessionCtx:
        async def __aenter__(self) -> SimpleNamespace:
            return SimpleNamespace(commit=self._commit)

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def _commit(self) -> None:
            return None

    monkeypatch.setattr(
        "repowise.cli.commands.security_cmd.resolve_command_target",
        lambda path=None: target,
    )
    monkeypatch.setattr(
        "repowise.cli.commands.security_cmd.ensure_repowise_dir",
        lambda _p: None,
    )
    monkeypatch.setattr(
        "repowise.cli.commands.security_cmd.get_db_url_for_repo",
        lambda _p: "sqlite+aiosqlite:///:memory:",
    )
    monkeypatch.setattr(
        "repowise.cli.commands.security_cmd.run_async",
        lambda coro: __import__("asyncio").run(coro),
    )

    import repowise.core.analysis.history_scan as history_scan
    import repowise.core.persistence as persistence
    import repowise.core.persistence.crud as crud

    monkeypatch.setattr(history_scan, "HistorySecurityScanner", _FakeScanner)
    monkeypatch.setattr(persistence, "create_engine", lambda _url: object())
    monkeypatch.setattr(persistence, "create_session_factory", lambda _engine: object())
    monkeypatch.setattr(persistence, "init_db", _fake_init_db)
    monkeypatch.setattr(persistence, "get_session", lambda _sf: _FakeSessionCtx())
    monkeypatch.setattr(crud, "get_repository_by_path", _fake_get_repository_by_path)

    _FakeScanner.last_kwargs = {}
    result = CliRunner().invoke(
        security_command,
        [
            "scan",
            "--history",
            "--path",
            str(repo),
            "--all-patterns",
            "--since",
            "v1.0.0",
            "--to",
            "HEAD",
            "--output",
            "json",
        ],
    )

    assert result.exit_code == 0, result.output
    assert _FakeScanner.last_kwargs.get("secrets_only") is False
    assert _FakeScanner.last_kwargs.get("since") == "v1.0.0"
    assert _FakeScanner.last_kwargs.get("to") == "HEAD"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def test_security_scan_history_runs_in_a_repo_that_was_never_indexed(tmp_path: Path) -> None:
    """#5978: the history scan used to query ``repositories`` before any table existed."""
    repo = tmp_path / "c"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "m.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "i")

    result = CliRunner().invoke(
        security_command,
        ["scan", "--history", "--path", str(repo), "--format", "json"],
    )

    assert result.exit_code == 0, result.output
    assert "Traceback" not in result.output
    payload = json.loads(result.output)
    assert payload["commits_scanned"] == 1
    assert payload["findings_inserted"] == 0

    # The store left behind is a real one, so the next command can read it.
    again = CliRunner().invoke(
        security_command,
        ["scan", "--history", "--path", str(repo), "--format", "json"],
    )
    assert again.exit_code == 0, again.output


@pytest.mark.parametrize("bound", ["--since", "--to"])
def test_a_history_scan_of_an_unknown_revision_is_an_error(tmp_path: Path, bound: str) -> None:
    repo = tmp_path / "c"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "m.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "i")
    args = ["scan", "--history", bound, "v1.0-typo", "--path", str(repo)]

    shown = CliRunner().invoke(security_command, args)
    assert shown.exit_code == 2, shown.output
    assert "unknown revision 'v1.0-typo'" in " ".join(shown.output.split())
    assert "Findings stored" not in shown.output

    document = CliRunner().invoke(security_command, [*args, "--format", "json"])
    assert document.exit_code == 2, document.output
    assert json.loads(document.output)["error"] == "change_unreadable"
    assert not (repo / ".repowise").exists()


def test_a_history_scan_takes_the_ranges_git_takes(tmp_path: Path) -> None:
    from repowise.core.analysis.history_scan import check_range

    _git(tmp_path, "init", "-q")
    _git(tmp_path, "commit", "-qm", "i", "--allow-empty")
    _git(tmp_path, "tag", "v1.0.0")
    for to in ("HEAD", "v1.0.0..HEAD", "v1.0.0...HEAD", "v1.0.0.."):
        check_range(tmp_path, None, to)
    with pytest.raises(ValueError, match="unknown revision 'v9'"):
        check_range(tmp_path, None, "v9..HEAD")


def test_a_history_scan_outside_git_is_an_error(tmp_path: Path) -> None:
    result = CliRunner().invoke(security_command, ["scan", "--history", "--path", str(tmp_path)])
    assert result.exit_code == 2, result.output
    assert "git cannot read" in " ".join(result.output.split())
    assert not (tmp_path / ".repowise").exists()
