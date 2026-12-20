"""Exercise the Alembic upgrade path without a PostgreSQL service.

The integration suite checks real catalog SQL and rollback. Here Alembic
loads the actual env.py and revision graph, with database results supplied
by the tests so the unit-test shards exercise the adoption decisions.
"""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import Connection
from sqlalchemy.dialects import postgresql

from repowise.core.persistence import postgres_baseline as baseline


@pytest.fixture
def migration(monkeypatch):
    context = Mock(spec=MigrationContext)
    context.get_current_heads.return_value = ()
    for method in ("get_current_heads", "stamp", "run_migrations"):
        monkeypatch.setattr(MigrationContext, method, getattr(context, method))
    return context


@pytest.fixture
def db(monkeypatch):
    connection = MagicMock(spec=Connection)
    connection.dialect = postgresql.dialect()
    connection.in_transaction.return_value = True
    connection.execute.return_value.all.return_value = [("public", "repositories", "public")]
    engine = MagicMock()
    engine.dispose = AsyncMock()
    engine.connect.return_value.__aenter__.return_value.run_sync = AsyncMock(
        side_effect=lambda callback: callback(connection)
    )
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/test")
    monkeypatch.setattr("sqlalchemy.ext.asyncio.create_async_engine", Mock(return_value=engine))
    return connection


def _config() -> Config:
    config = Config()
    scripts = Path(__file__).resolve().parents[3] / "packages" / "core" / "alembic"
    config.set_main_option("script_location", str(scripts))
    return config


def _upgrade(target="head"):
    command.upgrade(_config(), target)


def test_current_and_explicit_stamp_bypass_automatic_adoption(db, migration):
    command.current(_config())
    command.stamp(_config(), "0001")
    db.execute.assert_not_called()
    migration.stamp.assert_not_called()
    assert migration.run_migrations.call_count == 2


@pytest.mark.parametrize("fresh", [True, False])
def test_normal_upgrade_skips_adoption(db, migration, fresh):
    if fresh:
        db.execute.return_value.all.return_value = []
        db.scalar.return_value = None
    else:
        migration.get_current_heads.return_value = ("0001",)
    _upgrade()
    migration.stamp.assert_not_called()
    migration.run_migrations.assert_called_once()
    db.exec_driver_sql.assert_not_called()


@pytest.mark.parametrize("visible", [True, False])
def test_wrong_search_path_stops_before_upgrade(db, migration, visible):
    db.execute.return_value.all.return_value = (
        [("other", "wiki_pages", "public")] if visible else []
    )
    db.scalar.return_value = "other"
    with pytest.raises(RuntimeError, match=r"other.*search_path"):
        _upgrade()
    migration.stamp.assert_not_called()
    migration.run_migrations.assert_not_called()


def test_older_destination_cannot_adopt_newer_schema(db, migration):
    with pytest.raises(RuntimeError, match="0167 or later"):
        _upgrade("0166")
    migration.stamp.assert_not_called()


@pytest.mark.parametrize(
    ("heads", "error"),
    [
        ([(), (), ("0167",)], None),
        ([(), ("0166",)], "history changed"),
        ([(), (), ()], "after stamping"),
    ],
)
def test_stamp_requires_stable_history_and_readback(db, migration, monkeypatch, heads, error):
    verify = Mock()
    monkeypatch.setattr(baseline, "verify_baseline", verify)
    migration.get_current_heads.side_effect = heads
    if error:
        with pytest.raises(RuntimeError, match=error):
            _upgrade()
        migration.run_migrations.assert_not_called()
    else:
        _upgrade()
        migration.run_migrations.assert_called_once()
    verify.assert_called_once_with(db)
    if len(heads) == 2:
        migration.stamp.assert_not_called()
    else:
        migration.stamp.assert_called_once()
        assert migration.stamp.call_args.args[1] == "0167"


@pytest.mark.parametrize(
    ("answers", "reason"),
    [
        (["private"], "public schema"),
        (["public", True], "another schema"),
        (["public", False, False], "pgvector"),
    ],
)
def test_invalid_target_stops_before_locking(db, migration, answers, reason):
    db.scalar.side_effect = answers
    with pytest.raises(RuntimeError, match=reason):
        _upgrade()
    db.scalars.assert_not_called()
    migration.stamp.assert_not_called()


def test_catalog_is_order_independent_but_detects_changed_definitions(db):
    rows = [("columns", "a", "int"), ("columns", "b", "text")]
    db.execute.side_effect = [rows, rows[::-1], [rows[0], ("columns", "b", "int")]]
    expected = baseline._catalog(db)
    assert baseline._catalog(db) == expected
    assert baseline._catalog(db) != expected


def test_partial_schema_is_not_locked(db):
    db.scalars.return_value.all.return_value = ["repositories", "alembic_version"]
    with pytest.raises(RuntimeError, match="90 application tables"):
        baseline._lock_baseline_tables(db)
    db.exec_driver_sql.assert_not_called()


def test_invalid_history_table_refused_under_lock(db):
    names = [f"t{i}" for i in range(89)] + ['quoted"name', "alembic_version"]
    db.scalars.return_value.all.return_value = names
    db.scalar.side_effect = [True, False]
    with pytest.raises(RuntimeError, match="alembic_version definition"):
        baseline._lock_baseline_tables(db)
    lock = db.exec_driver_sql.call_args.args[0]
    assert 'public."quoted""name"' in lock
    assert 'public."alembic_version"' in lock
    assert lock.endswith("IN SHARE ROW EXCLUSIVE MODE NOWAIT")


def test_catalog_cannot_mix_profiles(db, migration, monkeypatch):
    mixed = dict(baseline._MIGRATED, indexes=baseline._RECONCILED["indexes"])
    monkeypatch.setattr(baseline, "_catalog", lambda _: mixed)
    db.scalars.return_value.all.return_value = [f"t{i}" for i in range(90)]
    db.scalar.side_effect = ["public", False, True, False]
    with pytest.raises(RuntimeError, match="Schema differs"):
        _upgrade()
    migration.stamp.assert_not_called()


@pytest.mark.parametrize("pending", [None, "0077", "0091", "0109", "0114"])
def test_check_pending_data_only_after_catalog_match(db, migration, monkeypatch, pending):
    monkeypatch.setattr(baseline, "_catalog", lambda _: baseline._MIGRATED)
    db.scalars.return_value.all.return_value = [f"t{i}" for i in range(90)]
    db.scalar.side_effect = ["public", False, True, False, pending]
    if pending:
        with pytest.raises(RuntimeError, match=f"migration {pending}"):
            _upgrade()
        migration.stamp.assert_not_called()
    else:
        baseline.verify_baseline(db)
    query = str(db.scalar.call_args.args[0])
    assert "attribution_known_count" in query
    assert all(f"THEN '{revision}'" in query for revision in baseline._PENDING)
