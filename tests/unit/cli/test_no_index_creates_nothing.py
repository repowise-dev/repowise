"""A command that reads the index says there is none, and makes no store on the way."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.main import cli
from repowise.core.persistence.database import create_engine, get_repo_db_path, init_db


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("REPOWISE_DB_URL", "REPOWISE_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "shop"
    root.mkdir()
    (root / "app.py").write_text("def pay():\n    return 1\n", encoding="utf-8")
    git = ("git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com")
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "first"], check=True)
    monkeypatch.chdir(root)
    return root


@pytest.mark.parametrize(
    ("command", "code"),
    [
        (("evidence", "status"), 0),
        (("evidence", "status", "--compare"), 0),
        (("evidence", "tests"), 0),
        (("coverage", "status"), 0),
        (("coverage", "export"), 1),
        (("perf", "check", "--save", "base"), 2),
    ],
    ids=lambda value: " ".join(value) if isinstance(value, tuple) else "",
)
def test_a_reader_says_so_and_makes_no_store(repo: Path, command: tuple, code: int) -> None:
    result = CliRunner().invoke(cli, list(command))

    assert result.exit_code == code, result.output
    assert "No index" in result.output
    assert "repowise init" in result.output
    assert not (repo / ".repowise").exists()


async def test_a_source_sync_has_nothing_to_store_into(repo: Path) -> None:
    from repowise.cli.commands.sources_cmd import _sync

    assert await _sync(repo, []) is None
    assert not (repo / ".repowise").exists()


async def _empty_store(root: Path) -> None:
    get_repo_db_path(root).parent.mkdir()
    engine = create_engine(f"sqlite:///{get_repo_db_path(root).as_posix()}")
    await init_db(engine)
    await engine.dispose()


def _status(root: Path) -> None:
    shown = CliRunner().invoke(cli, ["status", str(root)])
    assert shown.exit_code == 0, shown.output
    assert "No index yet. Run `repowise init`." in shown.output
    assert "Path mapping broken" not in shown.output
    document = CliRunner().invoke(cli, ["status", str(root), "--format", "json"])
    payload = json.loads(document.output[document.output.index("{") :])
    assert payload["indexed"] is False


def test_status_calls_a_store_nothing_was_indexed_into_no_index(repo: Path) -> None:
    asyncio.run(_empty_store(repo))
    _status(repo)


def test_status_after_a_history_scan_says_there_is_no_index(repo: Path) -> None:
    scan = CliRunner().invoke(cli, ["security", "scan", "--history"])
    assert scan.exit_code == 0, scan.output
    _status(repo)
