"""Migration 0157: the statement step's facts on evidence_statement_stats."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from tests.unit.persistence.test_function_blame_commit_shas_migration import _alembic_config


def _columns(db_path: Path) -> set[str]:
    conn = sqlite3.connect(db_path)
    try:
        return {row[1] for row in conn.execute('PRAGMA table_info("evidence_statement_stats")')}
    finally:
        conn.close()


def test_the_migration_adds_and_drops_both_columns(tmp_path: Path) -> None:
    from alembic import command

    db_path = tmp_path / "wiki.db"
    config = _alembic_config(db_path)
    command.upgrade(config, "0157")
    assert {"site_line", "batched"} <= _columns(db_path)
    command.downgrade(config, "0156")
    assert not {"site_line", "batched"} & _columns(db_path)
    command.upgrade(config, "0157")
    assert {"site_line", "batched"} <= _columns(db_path)
