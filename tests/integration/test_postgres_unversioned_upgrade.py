"""PostgreSQL regression for issue #3066: ``alembic upgrade`` on tables that
startup created stops before 0001 instead of failing on a duplicate table.

Skipped unless a PostgreSQL URL with pgvector is configured. Each test creates
and drops its own database, so the role needs CREATEDB::

    REPOWISE_TEST_PG_URL=postgresql+asyncpg://user@localhost:5432/repowise_test \\
        uv run pytest tests/integration/test_postgres_unversioned_upgrade.py
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from sqlalchemy import insert, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from repowise.core.persistence.database import init_db
from repowise.core.persistence.models import Repository
from repowise.core.persistence.search import FullTextSearch

PG_URL = os.environ.get("REPOWISE_TEST_PG_URL")

pytestmark = pytest.mark.skipif(
    not PG_URL, reason="REPOWISE_TEST_PG_URL not set: PostgreSQL-only regression"
)

CORE_ROOT = Path(__file__).resolve().parents[2] / "packages" / "core"


async def _run(url: str, statement: str) -> object:
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            result = await conn.execute(text(statement))
            return result.scalar() if result.returns_rows else None
    finally:
        await engine.dispose()


def _sql(statement: str) -> object:
    return asyncio.run(_run(os.environ["DATABASE_URL"], statement))


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch) -> Iterator[Config]:
    admin = PG_URL or ""
    name = f"repowise_{uuid4().hex}_test"
    url = make_url(admin).set(drivername="postgresql+asyncpg", database=name)
    monkeypatch.setenv("DATABASE_URL", url.render_as_string(hide_password=False))
    config = Config()
    config.set_main_option("script_location", str(CORE_ROOT / "alembic"))
    asyncio.run(_run(admin, f"CREATE DATABASE {name}"))
    try:
        yield config
    finally:
        asyncio.run(_run(admin, f"DROP DATABASE {name}"))


def _start_app() -> None:
    """Create the schema as a server start does, with one repository in it."""

    async def start() -> None:
        engine = create_async_engine(os.environ["DATABASE_URL"])
        try:
            await init_db(engine)
            await FullTextSearch(engine).ensure_index()
            async with engine.begin() as conn:
                await conn.execute(
                    insert(Repository).values(id="keep", name="kept", local_path="/repo")
                )
        finally:
            await engine.dispose()

    asyncio.run(start())


def _head(config: Config) -> str | None:
    return ScriptDirectory.from_config(config).get_current_head()


@pytest.mark.parametrize("empty_history", [False, True])
def test_upgrade_stops_before_the_first_migration(database: Config, empty_history: bool) -> None:
    _start_app()
    if empty_history:
        _sql("CREATE TABLE alembic_version (version_num varchar(32) PRIMARY KEY)")
    with pytest.raises(CommandError, match="schema public without alembic history"):
        command.upgrade(database, "head")
    assert _sql("SELECT name FROM repositories WHERE id = 'keep'") == "kept"
    assert (_sql("SELECT to_regclass('alembic_version')") is not None) == empty_history


def test_documented_recovery_keeps_the_data(database: Config) -> None:
    _start_app()
    _sql("CREATE EXTENSION IF NOT EXISTS vector")
    _sql("ALTER TABLE wiki_pages ADD COLUMN IF NOT EXISTS embedding vector(1536)")
    command.stamp(database, "head")
    command.upgrade(database, "head")
    assert _sql("SELECT version_num FROM alembic_version") == _head(database)
    assert _sql("SELECT name FROM repositories WHERE id = 'keep'") == "kept"


def test_fresh_and_versioned_databases_upgrade(database: Config) -> None:
    command.upgrade(database, "0001")
    command.upgrade(database, "head")
    assert _sql("SELECT version_num FROM alembic_version") == _head(database)


def test_history_of_another_schema_does_not_count(database: Config) -> None:
    command.upgrade(database, "0001")
    _sql("CREATE SCHEMA app")
    _sql("CREATE TABLE app.wiki_pages (id integer PRIMARY KEY)")
    name = make_url(os.environ["DATABASE_URL"]).database
    _sql(f"ALTER DATABASE {name} SET search_path TO app, public")
    with pytest.raises(CommandError, match="alembic_version is in schema public"):
        command.upgrade(database, "head")
    assert _sql("SELECT version_num FROM public.alembic_version") == "0001"
