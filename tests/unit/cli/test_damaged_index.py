"""A damaged ``wiki.db`` ends a command with the way out. A locked one does not."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from repowise.cli.main import cli
from repowise.core.damaged_index import damaged_index
from repowise.core.persistence.database import (
    create_engine,
    get_repo_db_path,
    init_db,
    read_only_url,
)

INIT = ("init", "--index-only", "-y", "--no-workspace", "--no-editor-setup")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("REPOWISE_SKIP_EDITOR_SETUP", "1")
    for name in ("REPOWISE_DB_URL", "REPOWISE_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "shop"
    root.mkdir()
    (root / "app.py").write_text("def pay():\n    return 1\n", encoding="utf-8")
    git = ("git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com")
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "first"], check=True)
    get_repo_db_path(root).parent.mkdir()
    return root


async def _store(root: Path) -> Path:
    engine = create_engine(f"sqlite:///{get_repo_db_path(root).as_posix()}")
    await init_db(engine)
    await engine.dispose()
    return get_repo_db_path(root)


async def _read(db: Path, url: str = "") -> DBAPIError:
    """The error of a first read of *db* that gives up on a lock at once."""
    engine = create_engine(url or f"sqlite:///{db.as_posix()}", busy_timeout_ms=0)
    try:
        with pytest.raises(DBAPIError) as failed:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT * FROM repositories"))
        return failed.value
    finally:
        await engine.dispose()


def _overwrite_pages(db: Path) -> None:
    """Leave the header, and so a SQLite file, with nothing readable behind it."""
    size = db.stat().st_size
    with db.open("r+b") as f:
        f.seek(100)
        f.write(os.urandom(size - 100))


async def test_overwritten_pages_are_damage_and_the_message_names_the_file(repo: Path) -> None:
    db = await _store(repo)
    _overwrite_pages(db)
    problem, steps = damaged_index(await _read(db)) or ("", "")
    assert str(db) in problem
    assert "wiki.db, wiki.db-wal and wiki.db-shm" in steps
    assert "repowise init" in steps
    assert "not carried over" in steps


async def test_a_store_opened_read_only_is_named_by_its_path(tmp_path: Path) -> None:
    db = tmp_path / "my shop" / "wiki.db"
    db.parent.mkdir()
    db.write_text("not a database", encoding="utf-8")
    problem, _ = damaged_index(await _read(db, read_only_url(db))) or ("", "")
    assert f"The index at {db.resolve()} is damaged" in problem


async def test_a_locked_index_is_not_damaged(repo: Path) -> None:
    db = await _store(repo)
    holder = sqlite3.connect(db, isolation_level=None)
    try:
        holder.execute("PRAGMA journal_mode=DELETE")
        holder.execute("BEGIN EXCLUSIVE")
        error = await _read(db)
    finally:
        holder.close()
    assert "locked" in str(error)
    assert damaged_index(error) is None


def test_another_damaged_sqlite_file_is_not_the_index(tmp_path: Path) -> None:
    (tmp_path / ".coverage").write_text("not a database", encoding="utf-8")
    with pytest.raises(sqlite3.DatabaseError) as failed:
        sqlite3.connect(tmp_path / ".coverage").execute("SELECT 1 FROM t")
    assert damaged_index(failed.value) is None


@pytest.mark.parametrize("command", [INIT, ("update", "--index-only")], ids=["init", "update"])
def test_a_command_ends_with_the_message_and_leaves_the_file(
    repo: Path, command: tuple[str, ...]
) -> None:
    db = get_repo_db_path(repo)
    db.write_text("not a database", encoding="utf-8")
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    state = {"last_sync_commit": head, "docs_enabled": False, "run_mode": "index-only"}
    (db.parent / "state.json").write_text(json.dumps(state), encoding="utf-8")
    (repo / "app.py").write_text("def pay():\n    return 2\n", encoding="utf-8")

    result = CliRunner().invoke(cli, [command[0], str(repo), *command[1:]])

    assert result.exit_code == 1, result.output
    assert "is damaged and cannot be read" in result.output
    assert "Next: Move wiki.db" in result.output
    assert "Traceback" not in result.output
    assert db.read_text(encoding="utf-8") == "not a database"


def test_doctor_gives_the_way_out_as_the_fix(repo: Path) -> None:
    get_repo_db_path(repo).write_text("not a database", encoding="utf-8")
    result = CliRunner().invoke(cli, ["doctor", str(repo), "--format", "json"])
    assert result.exit_code == 1, result.output
    report = json.loads(result.stdout)
    (row,) = [c for c in report["checks"] if c["id"] == "database"]
    assert "is damaged and cannot be read" in row["detail"]
    assert row["fix"].startswith("Move wiki.db")
    table = " ".join(CliRunner().invoke(cli, ["doctor", str(repo)]).output.split())
    assert "Move wiki.db" in table
