"""Alembic environment for repowise async migrations.

Uses the run_sync pattern: context.run_migrations() is synchronous and must
be called inside an ``await connection.run_sync(...)`` block.

The database URL is resolved from (in order):
1. The DATABASE_URL environment variable.
2. The ``sqlalchemy.url`` value in alembic.ini.
"""

from __future__ import annotations

import asyncio
import os
from logging.config import fileConfig

from alembic import context
from alembic.util import CommandError
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import create_async_engine

# Import the Base so Alembic can detect schema changes for autogenerate.
from repowise.core.persistence.models import Base

# Alembic Config object (access to alembic.ini values)
config = context.config

# Set up logging from alembic.ini
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

_RECOVERY_DOCS = (
    "https://github.com/repowise-dev/repowise/blob/main/docs/reference/CONFIG.md"
    "#alembic-migrations-optional"
)


def _get_url() -> str:
    url = os.environ.get("DATABASE_URL") or config.get_main_option("sqlalchemy.url", "")
    if not url:
        raise RuntimeError(
            "No database URL configured. "
            "Set the DATABASE_URL environment variable or sqlalchemy.url in alembic.ini."
        )
    # Normalise to async driver prefix
    if url.startswith("sqlite://") and "aiosqlite" not in url:
        url = url.replace("sqlite://", "sqlite+aiosqlite://", 1)
    elif (
        url.startswith("postgresql://") or url.startswith("postgres://")
    ) and "asyncpg" not in url:
        url = url.replace("://", "+asyncpg://", 1)
    return url


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode (no live DB connection required)."""
    url = _get_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def _refuse_unversioned_tables(connection: Connection) -> None:
    """Stop an upgrade that would replay 0001 over tables created at startup."""
    migration = context.get_context()
    # ``stamp`` passes a sequence here and ``current`` passes nothing.
    if not isinstance(migration.opts.get("destination_rev"), str):
        return
    # Unqualified names resolve through search_path, as they do in the migrations.
    schemas = {
        table: schema
        for table, schema in connection.execute(
            text(
                "SELECT c.relname, n.nspname FROM pg_catalog.pg_class c "
                "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                "WHERE c.oid IN (to_regclass('wiki_pages'), to_regclass('alembic_version'))"
            )
        )
    }
    tables_in, history_in = schemas.get("wiki_pages"), schemas.get("alembic_version")
    if tables_in is None or (history_in == tables_in and migration.get_current_heads()):
        return
    elsewhere = (
        f" (alembic_version is in schema {history_in}, check search_path)"
        if history_in not in (None, tables_in)
        else ""
    )
    raise CommandError(
        f"Found repowise tables in schema {tables_in} without alembic history{elsewhere}. "
        "Nothing was changed. Repowise creates and updates its tables at startup, so a "
        "database kept that way needs no migration job. To run migrations on it anyway, "
        f"see {_RECOVERY_DOCS}"
    )


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        if connection.dialect.name == "postgresql":
            _refuse_unversioned_tables(connection)
        context.run_migrations()


async def run_async_migrations() -> None:
    url = _get_url()
    connectable = create_async_engine(url)
    try:
        async with connectable.connect() as connection:
            await connection.run_sync(do_run_migrations)
    finally:
        await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode (requires a live DB connection)."""
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
