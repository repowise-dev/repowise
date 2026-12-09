"""`health --score` in a linked worktree reads the main checkout's index (#6604).

A worktree without an index of its own scored from code shape alone, so an
unchanged file scored higher there than in the main checkout. It now reads
history, coverage and test pairing from the main checkout's index, as the hooks,
MCP and `health --recompute` do, without writing to it. Built on a real
``git worktree add``.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from repowise.cli._helpers.paths import WORKTREE_FALLBACK_ENV
from repowise.cli.commands.health_cmd import health_command
from repowise.cli.helpers import run_async
from repowise.core.persistence.database import init_db
from repowise.core.persistence.models import GitMetadata, Repository


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


async def _build_index(checkout: Path) -> None:
    """An index of *checkout* with its repository row and git history for ``a.py``.

    Four authors with a quarter of the commits each trip ``ownership_risk``, so
    the history deduction is not zero. Left in WAL mode, as repowise's own
    engine leaves a store.
    """
    db_path = checkout / ".repowise" / "wiki.db"
    db_path.parent.mkdir(parents=True)
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    await init_db(engine)
    async with async_sessionmaker(engine)() as session:
        session.add(Repository(id="repo1", name="main", local_path=str(checkout)))
        session.add(
            GitMetadata(
                repository_id="repo1",
                file_path="a.py",
                commit_count_total=40,
                commit_count_90d=25,
                commit_count_30d=12,
                top_authors_json=json.dumps(
                    [{"name": n, "commit_count": 10} for n in ("ana", "bo", "cy", "di")]
                ),
            )
        )
        await session.commit()
    await engine.dispose()
    with sqlite3.connect(db_path) as conn:
        conn.execute("pragma journal_mode=wal")


@pytest.fixture(autouse=True)
def _repo_local_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)
    monkeypatch.delenv(WORKTREE_FALLBACK_ENV, raising=False)


@pytest.fixture()
def main(tmp_path: Path) -> Path:
    """An indexed repository with one commit, and a linked worktree ``wt`` beside it."""
    repo = tmp_path / "main"
    repo.mkdir()
    _git(["init", "-q", "-b", "main"], repo)
    _git(["config", "user.email", "dev@example.com"], repo)
    _git(["config", "user.name", "Dev"], repo)
    (repo / "a.py").write_text("def a(x):\n    if x:\n        return 1\n    return 2\n")
    _git(["add", "-A"], repo)
    _git(["commit", "-qm", "init"], repo)
    run_async(_build_index(repo))
    _git(["worktree", "add", "-q", str(tmp_path / "wt"), "-b", "feat"], repo)
    return repo.resolve()


def _score(checkout: Path) -> dict:
    result = CliRunner().invoke(
        health_command,
        [str(checkout), "--no-workspace", "--score", str(checkout / "a.py"), "--format", "json"],
    )
    assert result.exit_code == 0, result.output
    # The JSON follows the "repowise health: <path>" line.
    return json.loads(result.stdout[result.stdout.index("{") :])


def _dump(db: Path) -> list[str]:
    with sqlite3.connect(db) as conn:
        return list(conn.iterdump())


def test_a_worktree_without_an_index_scores_with_the_main_checkouts_history(main):
    worktree = main.parent / "wt"
    db = main / ".repowise" / "wiki.db"
    before = (db.read_bytes(), _dump(db))

    payload = _score(worktree)

    assert payload["history_source"] == "index"
    assert payload["files"][0]["head_history"] > 0
    assert not (worktree / ".repowise").exists()
    assert (db.read_bytes(), _dump(db)) == before


def test_an_unchanged_file_scores_the_same_in_the_worktree_and_the_main_checkout(main):
    in_main = _score(main)["files"][0]
    in_worktree = _score(main.parent / "wt")["files"][0]

    assert in_worktree["head_score"] == in_main["head_score"]
    assert in_worktree["head_history"] == in_main["head_history"]


def test_a_worktree_does_not_upgrade_the_main_checkouts_older_index(main):
    """The main checkout's index is only borrowed: an older one is not upgraded from here."""
    with sqlite3.connect(main / ".repowise" / "wiki.db") as conn:
        conn.execute("drop table coverage_files")

    payload = _score(main.parent / "wt")

    assert payload["history_source"] == "none"
    with sqlite3.connect(main / ".repowise" / "wiki.db") as conn:
        tables = {
            row[0] for row in conn.execute("select name from sqlite_master where type='table'")
        }
    assert "coverage_files" not in tables
