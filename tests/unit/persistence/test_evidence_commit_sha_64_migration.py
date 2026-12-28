"""Migration 0156: evidence commit SHA columns support SHA-256."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from alembic import command

from repowise.core.persistence.models import (
    EvidenceRun,
    EvidenceTestStats,
    SymbolHotness,
)
from tests.unit.persistence.test_wiki_pages_content_hash_migration import (
    _alembic_config,
)

_COLUMNS = (
    ("evidence_runs", "commit_sha"),
    ("evidence_test_stats", "last_commit_sha"),
    ("symbol_hotness", "evidence_commit_sha"),
)


def _column_length(db_path: Path, table: str, column: str) -> int:
    with sqlite3.connect(db_path) as db:
        columns = db.execute(f'PRAGMA table_info("{table}")').fetchall()

    for item in columns:
        if item[1] == column:
            # SQLite reports types such as VARCHAR(40).
            return int(item[2].split("(")[1].split(")")[0])

    raise AssertionError(f"Column {table}.{column} does not exist")


def test_models_declare_64_character_evidence_shas() -> None:
    assert EvidenceRun.__table__.c.commit_sha.type.length == 64
    assert EvidenceTestStats.__table__.c.last_commit_sha.type.length == 64
    assert SymbolHotness.__table__.c.evidence_commit_sha.type.length == 64


def test_migration_widens_all_evidence_sha_columns(tmp_path: Path) -> None:
    db_path = tmp_path / "wiki.db"
    config = _alembic_config(db_path)

    # Revision 0155 creates the original evidence tables with VARCHAR(40).
    command.upgrade(config, "0155")

    for table, column in _COLUMNS:
        assert _column_length(db_path, table, column) == 40

    # Revision 0156 must widen all three columns.
    command.upgrade(config, "head")

    for table, column in _COLUMNS:
        assert _column_length(db_path, table, column) == 64


def test_downgrade_restores_40_character_columns_when_safe(tmp_path: Path) -> None:
    db_path = tmp_path / "wiki.db"
    config = _alembic_config(db_path)

    command.upgrade(config, "head")
    command.downgrade(config, "0155")

    for table, column in _COLUMNS:
        assert _column_length(db_path, table, column) == 40


def test_downgrade_refuses_to_truncate_sha256_values(tmp_path: Path) -> None:
    db_path = tmp_path / "wiki.db"
    config = _alembic_config(db_path)

    command.upgrade(config, "head")

    sha256 = "a" * 64

    with sqlite3.connect(db_path) as db:
        db.execute(
            """
            INSERT INTO evidence_runs (
                id, repository_id, run_key, kind, format, source,
                workload_name, workload_class, ingested_at, commit_sha
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "run-1",
                "repo-1",
                "key-1",
                "profile",
                "test",
                "cli",
                "test workload",
                "entry_point",
                "2026-11-29T00:00:00",
                sha256,
            ),
        )

    with pytest.raises(RuntimeError, match="values longer than 40 characters"):
        command.downgrade(config, "0155")

    # The failed downgrade must leave the 64-character value intact.
    with sqlite3.connect(db_path) as db:
        stored_sha = db.execute(
            "SELECT commit_sha FROM evidence_runs WHERE id = ?",
            ("run-1",),
        ).fetchone()[0]

    assert stored_sha == sha256
