"""Migration 0170: the ``function_churn`` column on repositories."""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path

from alembic import command
from alembic.config import Config

from repowise.core.persistence.database import create_engine, init_db


def _columns(db_path: Path) -> set[str]:
    with closing(sqlite3.connect(db_path)) as conn:
        return {row[1] for row in conn.execute('PRAGMA table_info("repositories")')}


def _config(db_path: Path) -> Config:
    root = Path(__file__).resolve().parents[3] / "packages" / "core"
    config = Config()
    config.set_main_option("script_location", str(root / "alembic"))
    config.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{db_path}")
    return config


def test_the_migration_adds_and_drops_the_column(tmp_path: Path) -> None:
    db_path = tmp_path / "wiki.db"
    config = _config(db_path)
    command.upgrade(config, "0170")
    assert "function_churn" in _columns(db_path)
    command.downgrade(config, "0169")
    assert "function_churn" not in _columns(db_path)


def test_a_store_that_init_db_made_already_has_it(tmp_path: Path) -> None:
    db_path = tmp_path / "wiki.db"

    async def build() -> None:
        engine = create_engine(f"sqlite+aiosqlite:///{db_path}")
        await init_db(engine)
        await engine.dispose()

    asyncio.run(build())
    assert "function_churn" in _columns(db_path)
    config = _config(db_path)
    command.stamp(config, "0169")
    command.upgrade(config, "0170")
    assert "function_churn" in _columns(db_path)
