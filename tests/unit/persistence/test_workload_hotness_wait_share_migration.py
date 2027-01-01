"""Wait share migrations preserve ranks and distinguish function waits from run totals."""

import sqlite3
from contextlib import closing
from pathlib import Path

from alembic import command

from tests.unit.persistence.test_function_blame_commit_shas_migration import _alembic_config


def test_wait_share_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "wiki.db"
    config = _alembic_config(path)
    command.upgrade(config, "0170")
    with closing(sqlite3.connect(path)) as db:
        db.execute(
            "INSERT INTO workload_hotness "
            "(repository_id, run_id, symbol_id, rank, tier, freshness, ordering_only) "
            "VALUES ('repo', 'r1', 'm.py::f', 1, 'ranked', 'current', 0)"
        )
        db.commit()
        command.upgrade(config, "0171")
        query = "SELECT rank, tier, wait_share FROM workload_hotness"
        assert db.execute(query).fetchall() == [(1, "ranked", None)]
        db.execute("UPDATE workload_hotness SET wait_share = 0.6534")
        db.commit()
        assert db.execute(query).fetchall() == [(1, "ranked", 0.6534)]
        command.downgrade(config, "0170")
        assert "wait_share" not in {r[1] for r in db.execute("PRAGMA table_info(workload_hotness)")}
        assert db.execute("SELECT rank, tier FROM workload_hotness").fetchall() == [(1, "ranked")]
        command.upgrade(config, "0171")
        assert db.execute(query).fetchall() == [(1, "ranked", None)]


def test_upgrade_after_init_db_has_reconciled_the_column(tmp_path: Path) -> None:
    import asyncio

    from repowise.core.persistence.database import create_engine, init_db

    path = tmp_path / "wiki.db"
    config = _alembic_config(path)
    command.upgrade(config, "0170")

    async def reconcile() -> None:
        engine = create_engine(f"sqlite+aiosqlite:///{path}")
        try:
            await init_db(engine)
        finally:
            await engine.dispose()

    asyncio.run(reconcile())
    with closing(sqlite3.connect(path)) as db:
        columns = {r[1]: r[2:5] for r in db.execute("PRAGMA table_info(workload_hotness)")}
        assert columns["wait_share"] == ("FLOAT", 0, None)
    command.upgrade(config, "0171")
    command.upgrade(config, "0172")


def test_symbol_wait_share_migrates_only_the_matching_basis(tmp_path: Path) -> None:
    path = tmp_path / "wiki.db"
    config = _alembic_config(path)
    command.upgrade(config, "0171")
    with closing(sqlite3.connect(path)) as db:
        db.execute(
            "INSERT INTO symbol_hotness (repository_id, symbol_id, run_id, rank, wait_share, built_at) "
            "VALUES ('repo', 'f', 'old', 1, 0.9, CURRENT_TIMESTAMP), "
            "('repo', 'g', 'old', 2, 0.9, CURRENT_TIMESTAMP)"
        )
        db.execute(
            "INSERT INTO workload_hotness "
            "(repository_id, symbol_id, run_id, rank, tier, freshness, ordering_only, wait_share) "
            "VALUES ('repo', 'f', 'old', 1, 'ranked', 'current', 0, 0.65), "
            "('repo', 'g', 'new', 1, 'ranked', 'current', 0, 0.4)"
        )
        db.commit()
        command.upgrade(config, "0172")
        query = "SELECT wait_share, own_wait_share FROM symbol_hotness ORDER BY symbol_id"
        assert db.execute(query).fetchall() == [(0.9, 0.65), (0.9, None)]
        command.downgrade(config, "0171")
        assert "own_wait_share" not in {r[1] for r in db.execute("PRAGMA table_info(symbol_hotness)")}
        command.upgrade(config, "0172")
        assert db.execute(query).fetchall() == [(0.9, 0.65), (0.9, None)]


def test_upgrade_from_alternate_0171(tmp_path: Path) -> None:
    path = tmp_path / "wiki.db"
    config = _alembic_config(path)
    command.upgrade(config, "0170")
    command.stamp(config, "0171")
    command.upgrade(config, "0172")
    with closing(sqlite3.connect(path)) as db:
        db.execute("SELECT wait_share FROM workload_hotness")
        db.execute("SELECT own_wait_share FROM symbol_hotness")
