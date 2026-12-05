"""Migration 0158: the command a run ran, on evidence_runs and symbol_hotness."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from tests.unit.persistence.test_function_blame_commit_shas_migration import _alembic_config

_TABLES = ("evidence_runs", "symbol_hotness")


def _has_column(db_path: Path) -> dict[str, bool]:
    conn = sqlite3.connect(db_path)
    try:
        return {
            table: "workload_command"
            in {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}
            for table in _TABLES
        }
    finally:
        conn.close()


def test_the_migration_adds_and_drops_the_column_on_both_tables(tmp_path: Path) -> None:
    from alembic import command

    db_path = tmp_path / "wiki.db"
    config = _alembic_config(db_path)
    command.upgrade(config, "0158")
    assert _has_column(db_path) == {"evidence_runs": True, "symbol_hotness": True}
    command.downgrade(config, "0157")
    assert _has_column(db_path) == {"evidence_runs": False, "symbol_hotness": False}
    command.upgrade(config, "0158")
    assert _has_column(db_path) == {"evidence_runs": True, "symbol_hotness": True}
