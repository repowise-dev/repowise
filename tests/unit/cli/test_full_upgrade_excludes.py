"""``update --full`` walks the git history of the files the index has, not of excluded ones."""

from __future__ import annotations

import asyncio
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest

from repowise.cli.commands import upgrade_flow


def test_the_full_git_tier_leaves_excluded_files_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)

    def git(*args: str) -> None:
        who = ("-c", "user.name=Ada", "-c", "user.email=ada@example.invalid")
        subprocess.run(["git", *who, *args], cwd=tmp_path, capture_output=True, check=True)

    for name in ("app/main.py", "vendor/lib.py"):
        (tmp_path / name).parent.mkdir()
        (tmp_path / name).write_text("X = 1\n", encoding="utf-8")
    git("init", "-q")
    git("add", "app", "vendor")
    git("commit", "-qm", "feat: start")
    (tmp_path / ".repowise").mkdir()

    async def backfill(*excludes: str) -> dict[str, dict]:
        engine, sf, repo_id = await upgrade_flow._open_repository(tmp_path)
        try:
            rows, _coverage = await upgrade_flow._backfill_git(
                sf,
                repo_id,
                tmp_path,
                exclude_patterns=list(excludes),
                commit_limit=None,
                follow_renames=False,
            )
        finally:
            await engine.dispose()
        return rows

    # The row of an exclude added later leaves too.
    assert asyncio.run(backfill()).keys() == {"app/main.py", "vendor/lib.py"}
    assert asyncio.run(backfill("vendor/")).keys() == {"app/main.py"}
    with closing(sqlite3.connect(tmp_path / ".repowise" / "wiki.db")) as db:
        assert db.execute("SELECT file_path FROM git_metadata").fetchall() == [("app/main.py",)]

    # Also when the walk has no file left to read.
    assert asyncio.run(backfill("vendor/", "app/")) == {}
    with closing(sqlite3.connect(tmp_path / ".repowise" / "wiki.db")) as db:
        assert db.execute("SELECT file_path FROM git_metadata").fetchall() == []
