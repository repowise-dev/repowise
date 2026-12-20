"""Alembic environment for repowise async migrations.

Uses the run_sync pattern: context.run_migrations() is synchronous and must
be called inside an ``await connection.run_sync(...)`` block.

The database URL is resolved from (in order):
1. The DATABASE_URL environment variable.
2. The ``sqlalchemy.url`` value in alembic.ini.
"""

from __future__ import annotations

import asyncio
import logging
import os
from logging.config import fileConfig

from alembic import context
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


def _postgres_tables(connection: Connection) -> list[str]:
    """Find visible initial tables and reject a misdirected search path."""
    # An unqualified version table can resolve to a different schema than the
    # tables that 0001 would create. Check before Alembic creates its own table.
    rows = connection.execute(
        text("""
            SELECT n.nspname, c.relname, current_schema()
            FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE pg_catalog.pg_table_is_visible(c.oid)
              AND c.relname IN ('alembic_version', 'repositories', 'wiki_pages',
                                'generation_jobs', 'wiki_page_versions', 'graph_nodes',
                                'graph_edges', 'webhook_events', 'wiki_symbols')
            ORDER BY c.relname
        """)
    ).all()
    for schema, table, target in rows:
        if schema != target:
            raise RuntimeError(
                f"Found {schema}.{table} outside the target schema {target}. "
                "Check DATABASE_URL and search_path before migrating RepoWise."
            )
    tables = [table for _, table, _ in rows if table != "alembic_version"]
    if not tables:
        # A misconfigured job may see an entirely empty schema while the
        # application uses another one. Do not initialize a second repository.
        other = connection.scalar(
            text("""
                SELECT n.nspname
                FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                WHERE c.relname IN ('repositories', 'wiki_pages')
                  AND c.relkind IN ('r', 'p') AND c.relpersistence <> 't'
                GROUP BY n.nspname HAVING count(*) = 2
                LIMIT 1
            """)
        )
        if other:
            raise RuntimeError(
                f"Found RepoWise tables in schema {other} outside the empty target. "
                "Check DATABASE_URL and search_path before migrating."
            )
        return []
    return tables


def _check_postgres_baseline(connection: Connection) -> None:
    """Guard online upgrades without interfering with inspection or explicit stamp."""
    migration = context.get_context()
    # Alembic passes a sequence for stamp and no destination for current.
    destination = migration.opts.get("destination_rev")
    if not isinstance(destination, str) or destination == "base":
        return

    tables = _postgres_tables(connection)
    if not tables or migration.get_current_heads():
        return

    from repowise.core.persistence.postgres_baseline import REVISION, verify_baseline

    # Both upgrade and downgrade carry a string destination. Fail closed for
    # other callbacks and for destinations that do not include our baseline.
    if getattr(migration.opts.get("fn"), "__name__", "") != "upgrade" or not any(
        rev.revision == REVISION for rev in context.script.iterate_revisions(destination, "base")
    ):
        raise RuntimeError(
            f"Cannot adopt legacy tables for this operation. Expected upgrade to {REVISION} or later."
        )
    try:
        verify_baseline(connection)
        if migration.get_current_heads():
            raise RuntimeError("Alembic history changed during verification. Retry the upgrade.")
    except RuntimeError as exc:
        raise RuntimeError(
            f"Found legacy RepoWise tables ({', '.join(tables)}) without Alembic "
            f"history. Refusing to replay 0001. {exc} Check DATABASE_URL and search_path. "
            "Verify the schema and data against a specific revision before stamping. "
            "See https://github.com/repowise-dev/repowise/issues/3066."
        ) from exc
    # Use this transaction and connection so a failed later upgrade also
    # rolls back the stamp. Never record the moving head as the baseline.
    migration.stamp(context.script, REVISION)
    if migration.get_current_heads() != (REVISION,):
        raise RuntimeError("Could not verify the PostgreSQL baseline after stamping.")
    logging.getLogger("alembic.runtime.migration").info("Verified PostgreSQL baseline %s", REVISION)


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        if connection.dialect.name == "postgresql":
            _check_postgres_baseline(connection)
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
