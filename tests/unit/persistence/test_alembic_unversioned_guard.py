"""The guard in alembic's env.py, without a PostgreSQL server.

Alembic loads the real env.py and revision graph; the catalog rows are supplied
here. ``tests/integration/test_postgres_unversioned_upgrade.py`` runs the query.
"""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.util import CommandError
from sqlalchemy import Connection
from sqlalchemy.dialects import postgresql


@pytest.fixture
def migration(monkeypatch):
    context = Mock(spec=MigrationContext)
    context.get_current_heads.return_value = ()
    for method in ("get_current_heads", "run_migrations"):
        monkeypatch.setattr(MigrationContext, method, getattr(context, method))
    return context


@pytest.fixture
def engine(monkeypatch):
    connection = MagicMock(spec=Connection)
    connection.dialect = postgresql.dialect()
    connection.in_transaction.return_value = True
    engine = MagicMock(connection=connection)
    engine.dispose = AsyncMock()
    engine.connect.return_value.__aenter__.return_value.run_sync = AsyncMock(
        side_effect=lambda callback: callback(connection)
    )
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/test")
    monkeypatch.setattr("sqlalchemy.ext.asyncio.create_async_engine", Mock(return_value=engine))
    return engine


@pytest.fixture
def config() -> Config:
    config = Config()
    scripts = Path(__file__).resolve().parents[3] / "packages" / "core" / "alembic"
    config.set_main_option("script_location", str(scripts))
    return config


@pytest.mark.parametrize(
    ("tables", "heads"),
    [
        ([], ()),
        ([("wiki_pages", "public"), ("alembic_version", "public")], ("0001",)),
    ],
    ids=["fresh", "versioned"],
)
def test_fresh_and_versioned_databases_upgrade(engine, migration, config, tables, heads):
    engine.connection.execute.return_value = tables
    migration.get_current_heads.return_value = heads
    command.upgrade(config, "head")
    migration.run_migrations.assert_called_once()


@pytest.mark.parametrize(
    ("tables", "heads", "message"),
    [
        ([("wiki_pages", "public")], (), "needs no migration job"),
        ([("wiki_pages", "public"), ("alembic_version", "public")], (), "without alembic history"),
        (
            [("wiki_pages", "app"), ("alembic_version", "public")],
            ("0001",),
            "alembic_version is in schema public, check search_path",
        ),
    ],
    ids=["no history", "empty history", "history of another schema"],
)
def test_tables_without_history_stop_the_upgrade(engine, migration, config, tables, heads, message):
    engine.connection.execute.return_value = tables
    migration.get_current_heads.return_value = heads
    with pytest.raises(CommandError, match=message):
        command.upgrade(config, "head")
    migration.run_migrations.assert_not_called()
    engine.dispose.assert_awaited_once()


def test_current_and_stamp_are_not_guarded(engine, migration, config):
    engine.connection.execute.return_value = [("wiki_pages", "public")]
    command.current(config)
    command.stamp(config, "0001")
    assert migration.run_migrations.call_count == 2


def test_refusal_links_to_the_recovery_steps(engine, migration, config):
    engine.connection.execute.return_value = [("wiki_pages", "public")]
    with pytest.raises(CommandError) as refusal:
        command.upgrade(config, "head")
    path, anchor = str(refusal.value).split("/blob/main/")[1].split("#")
    docs = (Path(__file__).resolve().parents[3] / path).read_text(encoding="utf-8")
    assert anchor == "alembic-migrations-optional"
    assert "### Alembic migrations (optional)" in docs
