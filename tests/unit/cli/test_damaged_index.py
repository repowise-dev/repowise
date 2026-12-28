"""A damaged ``wiki.db`` ends a command with the way out. A locked one does not."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner
from sqlalchemy import text
from sqlalchemy.dialects.sqlite.aiosqlite import AsyncAdapt_aiosqlite_cursor
from sqlalchemy.exc import DBAPIError

from repowise.cli._helpers.db import _note_damage, repo_index_session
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


async def test_damage_shows_where_a_cursor_cannot_be_closed_after_its_connection(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SQLAlchemy 2.1 raises there and 2.0 does not, so the test holds 2.0 to it too."""
    close = AsyncAdapt_aiosqlite_cursor.close

    def strict_close(self: AsyncAdapt_aiosqlite_cursor) -> None:
        _ = self._adapt_connection.driver_connection.in_transaction  # raises when closed
        close(self)

    monkeypatch.setattr(AsyncAdapt_aiosqlite_cursor, "close", strict_close)
    db = await _store(repo)
    _overwrite_pages(db)
    problem, _ = damaged_index(await _read(db)) or ("", "")
    assert str(db) in problem


async def test_an_index_that_cannot_be_opened_is_not_damaged(repo: Path) -> None:
    db = get_repo_db_path(repo)
    db.mkdir()
    error = await _read(db)
    assert "unable to open" in str(error)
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
    assert "Next: Move wiki.db" in table
    assert "setup step" not in table
    assert "Evidence freshness" not in table


def test_the_mcp_server_ends_with_the_message_and_no_traceback(repo: Path) -> None:
    db = get_repo_db_path(repo)
    db.write_text("not a database", encoding="utf-8")
    hello = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"},
        },
    }
    ended = subprocess.run(
        [sys.executable, "-c", "from repowise.cli.main import cli; cli()", "mcp", str(repo)],
        input=json.dumps(hello) + "\n",
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert ended.returncode == 1, ended.stderr
    assert "is damaged and cannot be read" in ended.stderr
    assert "Next: Move wiki.db" in ended.stderr
    assert "Traceback" not in ended.stderr
    assert db.read_text(encoding="utf-8") == "not a database"


_READERS = [
    ("status", "{repo}"),
    ("health", "{repo}"),
    ("next", "{repo}"),
    ("search", "pay", "{repo}"),
    ("ask", "how do we pay", "--path", "{repo}"),
    ("context", "app.py", "--path", "{repo}"),
    ("why", "app.py", "--path", "{repo}"),
    ("symbol", "app.py::pay", "--path", "{repo}"),
    ("decision", "list", "{repo}"),
]


@pytest.mark.parametrize("command", _READERS, ids=[c[0] for c in _READERS])
def test_a_command_that_reads_the_index_gives_a_person_the_way_out(
    repo: Path, command: tuple[str, ...]
) -> None:
    get_repo_db_path(repo).write_text("not a database", encoding="utf-8")
    args = [a.format(repo=repo) for a in command]

    shown = CliRunner().invoke(cli, args)
    assert shown.exit_code == 1, shown.output
    assert "is damaged and cannot be read" in shown.output
    assert "Next: Move wiki.db" in shown.output
    for wrong in ("this tool", "Path mapping", "no repowise index", "sqlalche.me"):
        assert wrong not in shown.output

    document = CliRunner().invoke(cli, [*args, "--format", "json"])
    assert document.exit_code == 1, document.output
    # Older click mixes stderr, where the progress lines go, into the output.
    payload = json.loads(document.output[document.output.index("{") :])
    assert "is damaged and cannot be read" in payload["error"]
    assert payload["remedy"].startswith("Move wiki.db")


@pytest.mark.parametrize("table", ["health_file_metrics", "decision_records"])
async def test_status_ends_on_damage_in_a_table_behind_the_pages(repo: Path, table: str) -> None:
    db = await _store(repo)
    # An indexed repository: without state and files, status says there is no index.
    (db.parent / "state.json").write_text('{"total_pages": 1}', encoding="utf-8")
    con = sqlite3.connect(db)
    con.execute(
        "INSERT INTO repositories (id, name, url, local_path, default_branch, settings_json, "
        "created_at, updated_at) VALUES ('r', 'shop', '', ?, 'main', '{}', "
        "'2026-01-01 00:00:00', '2026-01-01 00:00:00')",
        (str(repo),),
    )
    con.commit()
    pages = con.execute("SELECT rootpage FROM sqlite_master WHERE tbl_name = ?", (table,)).fetchall()
    (size,) = con.execute("PRAGMA page_size").fetchone()
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()
    with db.open("r+b") as f:
        for (page,) in pages:
            f.seek((page - 1) * size)
            f.write(b"\xff" * size)

    result = await asyncio.to_thread(CliRunner().invoke, cli, ["status", str(repo)])

    assert result.exit_code == 1, result.output
    assert "is damaged and cannot be read" in result.output


@pytest.mark.parametrize(
    "command",
    [
        ("risk", "HEAD"),
        ("impacted-tests", "HEAD"),
        ("coverage", "check", "HEAD~1...HEAD"),
        ("dead-code",),
        ("components", "list"),
        ("evidence", "setup"),
    ],
    ids=lambda command: command[0],
)
def test_a_command_that_answers_without_an_index_names_the_damage(
    repo: Path, monkeypatch: pytest.MonkeyPatch, command: tuple[str, ...]
) -> None:
    monkeypatch.chdir(repo)
    (repo / "app.py").write_text("def pay():\n    return 2\n", encoding="utf-8")
    git = ("git", "-c", "user.name=t", "-c", "user.email=t@example.com")
    subprocess.run([*git, "commit", "-qam", "second"], check=True)
    without = CliRunner().invoke(cli, command)
    get_repo_db_path(repo).write_text("not a database", encoding="utf-8")
    _note_damage.cache_clear()

    result = CliRunner().invoke(cli, command)

    assert result.exit_code == without.exit_code, result.output
    assert "is damaged and cannot be read" in result.output
    assert "Going on without it" in result.output


async def test_a_gate_goes_on_without_the_index_and_says_so(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    get_repo_db_path(repo).write_text("not a database", encoding="utf-8")
    _note_damage.cache_clear()
    for _ in range(2):
        async with repo_index_session(repo) as opened:
            assert opened is None
    assert capsys.readouterr().err.count("Going on without it") == 1
    with pytest.raises(DBAPIError):
        async with repo_index_session(repo, required=True):
            pass
