"""A full run leaves the findings a person acted on as they were."""

from __future__ import annotations

import asyncio
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.main import cli
from repowise.core.pipeline.full_index import index_repo_full

_HEADLESS = ("--index-only", "--no-hook", "--no-codex", "--no-workspace", "--force", "-y")


def _init_force(repo: Path) -> None:
    done = CliRunner().invoke(cli, ["init", str(repo), *_HEADLESS], catch_exceptions=False)
    assert done.exit_code == 0, done.output


def _index_repo_full(repo: Path) -> None:
    """The run a workspace index and a server job persist through."""
    asyncio.run(index_repo_full(repo))


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)
    root = tmp_path / "repo"
    root.mkdir()
    (root / "util.py").write_text(
        "def used():\n    return 1\n\n\ndef unused():\n    return 2\n", encoding="utf-8"
    )
    (root / "main.py").write_text(
        'from util import used\n\nif __name__ == "__main__":\n    used()\n', encoding="utf-8"
    )
    for args in (
        ["init", "-q", "-b", "main"],
        ["add", "-A"],
        ["-c", "user.name=t", "-c", "user.email=t@e.x", "commit", "-qm", "init"],
    ):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    return root


def _dead_code(repo: Path) -> list[tuple]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        return conn.execute(
            "SELECT file_path, symbol_name, status, note FROM dead_code_findings"
        ).fetchall()


def _dismiss_all(repo: Path) -> None:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        conn.execute(
            "UPDATE dead_code_findings SET status = 'false_positive', note = 'called by cron'"
        )
        conn.commit()


@pytest.mark.parametrize("full_run", [_init_force, _index_repo_full])
def test_a_dismissed_dead_code_finding_stays_dismissed(repo: Path, full_run) -> None:
    full_run(repo)
    found = _dead_code(repo)
    assert ("util.py", "unused", "open", None) in found
    _dismiss_all(repo)

    full_run(repo)

    assert sorted(_dead_code(repo)) == sorted(
        (path, symbol, "false_positive", "called by cron") for path, symbol, _s, _n in found
    )
