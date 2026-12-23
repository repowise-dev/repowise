"""Two processes that open one old SQLite store at once both succeed and lose no row.

One opener is held before a chosen statement while another opens the same store.
"""

from __future__ import annotations

import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.exc import DBAPIError

from repowise.core.persistence import create_engine, init_db
from repowise.core.persistence.database import _relax_not_null
from repowise.core.persistence.models import AnswerCache, Base, Page

REBUILT = {"health_file_metrics": "score", "health_snapshots": "hotspot_health"}
_INDEX = min(str(index.name) for index in Page.__table__.indexes)


def _open(path: Path, before_statement, failed: list[str] | None = None, **options) -> None:
    async def run() -> None:
        engine = create_engine(f"sqlite+aiosqlite:///{path.as_posix()}", **options)

        @event.listens_for(engine.sync_engine, "handle_error")
        def _(context) -> None:
            if failed is not None:
                failed.append(f"{context.original_exception}: {context.statement}")

        @event.listens_for(engine.sync_engine, "before_cursor_execute")
        def _(conn, cursor, statement, *rest) -> None:
            before_statement(statement.strip())

        try:
            await init_db(engine)
        finally:
            await engine.dispose()

    asyncio.run(run())


def _add_row(db: sqlite3.Connection, table: str) -> None:
    """One row with a value in every column that needs one."""
    values = {
        name: "2026-01-01" if kind == "DATETIME" else 1
        for _, name, kind, required, default, _ in db.execute(f"PRAGMA table_info({table})")
        if required and default is None
    }
    marks = ", ".join("?" * len(values))
    db.execute(f"INSERT INTO {table} ({', '.join(values)}) VALUES ({marks})", [*values.values()])


@pytest.fixture
def old_store(tmp_path: Path) -> Path:
    """Lacks a table, a column and an index, and has two columns that are still NOT NULL."""
    path = tmp_path / "wiki.db"
    _open(path, lambda _: None)
    with closing(sqlite3.connect(path)) as db:
        db.execute(f"DROP TABLE {AnswerCache.__tablename__}")
        db.execute("ALTER TABLE decision_records DROP COLUMN verification")
        db.execute(f"DROP INDEX {_INDEX}")
        _add_row(db, "repositories")
        for table, column in REBUILT.items():
            query = "SELECT sql FROM sqlite_master WHERE name = ?"
            (ddl,) = db.execute(query, (table,)).fetchone()
            assert f"\t{column} FLOAT," in ddl
            db.execute(f"DROP TABLE {table}")
            db.execute(ddl.replace(f"\t{column} FLOAT,", f"\t{column} FLOAT NOT NULL,"))
            _add_row(db, table)
        db.commit()
    return path


@pytest.mark.parametrize(
    "held_before",
    [
        "BEGIN IMMEDIATE",
        *(
            f'{statement}{table}"'
            for table in REBUILT
            for statement in ('INSERT INTO "_rebuild_', 'DROP TABLE "', 'ALTER TABLE "_rebuild_')
        ),
        f"CREATE TABLE {AnswerCache.__tablename__}",
        'ALTER TABLE "decision_records" ADD COLUMN "verification"',
        f"CREATE INDEX {_INDEX}",
    ],
)
def test_a_second_opener_at_any_step_costs_nothing(old_store: Path, held_before: str) -> None:
    statements: list[str] = []
    second: list[Exception | None] = []

    def hold(statement: str) -> None:
        statements.append(statement)
        if statement.replace("IF NOT EXISTS ", "").startswith(held_before) and not second:
            with ThreadPoolExecutor(1) as other:
                opened = other.submit(_open, old_store, statements.append, busy_timeout_ms=50)
            second.append(opened.exception())

    failed: list[str] = []
    _open(old_store, hold, failed)

    # On Python 3.11 a failed statement can freeze the process (see ``_sqlite_write``).
    assert not failed
    (error,) = second
    # Kept out by the first opener's write lock, or done.
    assert error is None or (isinstance(error, DBAPIError) and "locked" in str(error))
    with closing(sqlite3.connect(old_store)) as db:
        names = {name for (name,) in db.execute("SELECT name FROM sqlite_master")}
        assert {AnswerCache.__tablename__, _INDEX} <= names
        assert not [name for name in names if name.startswith("_rebuild_")]
        assert "verification" in {r[1] for r in db.execute("PRAGMA table_info(decision_records)")}
        for table, column in REBUILT.items():
            required = {r[1]: r[3] for r in db.execute(f"PRAGMA table_info({table})")}
            assert not required[column]
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (1,)
            assert sum(s.startswith(f'DROP TABLE "{table}"') for s in statements) == 1


@pytest.mark.parametrize("in_transaction", [False, True])
def test_a_rebuild_that_fails_keeps_the_table_and_the_open_transaction(
    old_store: Path, in_transaction: bool
) -> None:
    engine = sa.create_engine(f"sqlite:///{old_store.as_posix()}")

    @event.listens_for(engine, "before_cursor_execute")
    def _(conn, cursor, statement, *rest) -> None:
        if statement.startswith('ALTER TABLE "_rebuild_'):
            raise RuntimeError("stopped")

    with engine.connect() as connection:
        if in_transaction:
            connection.execute(sa.text("UPDATE repositories SET name = 'renamed'"))
        with pytest.raises(RuntimeError, match="stopped"):
            _relax_not_null(connection, Base.metadata.tables["health_snapshots"])
        connection.commit()
    engine.dispose()

    with closing(sqlite3.connect(old_store)) as db:
        assert db.execute("SELECT count(*) FROM health_snapshots").fetchone() == (1,)
        tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master")}
        assert "_rebuild_health_snapshots" not in tables
        renamed = db.execute("SELECT name = 'renamed' FROM repositories").fetchone()
        assert renamed == (in_transaction,)
