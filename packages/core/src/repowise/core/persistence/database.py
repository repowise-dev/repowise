"""Async database engine and session factory for repowise.

Supports two backends:
- SQLite (default): sqlite+aiosqlite:///path/to/file.db
- PostgreSQL:       postgresql+asyncpg://user:pass@host/dbname

Call get_db_url() to normalise raw URLs (adds the async driver prefix).
Call create_engine() to create an AsyncEngine.
Call init_db() once at startup to create all tables and the FTS index.
"""

from __future__ import annotations

import functools
import hashlib
import os
import sqlite3
import warnings
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import structlog
from sqlalchemy import String, event, inspect, literal
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool, StaticPool
from sqlalchemy.schema import CreateIndex, CreateTable
from sqlalchemy.sql import text

from . import (
    finding_status,
    read_snapshots,  # noqa: F401  (a write to a view's input drops the stored view)
)
from .models import Base

log = structlog.get_logger(__name__)

# SQLite tuning. WAL allows concurrent readers while a writer is active and
# turns the "database is locked" failure mode into a polite block, while the
# busy_timeout gives that block a bounded retry window before giving up.
# Foreign keys are off by default in SQLite for legacy reasons; we want them on
# everywhere so our FK-driven cascades behave the same in tests and production.
# 30s gives heavy bulk writes (e.g. persisting tens of thousands of graph
# edges in one transaction) enough headroom to finish before a concurrent
# progress-callback write raises "database is locked". 5s was too tight
# for large repos. SQLite blocks (doesn't busy-loop) so this is cheap.
_SQLITE_BUSY_TIMEOUT_MS = 30000

# Page cache per connection, in KiB (negative = size, not pages). The 2 MiB
# default makes every insert into a large index miss: writing 1.8M graph edges
# (random-uuid primary key plus the unique edge key) took 77s at the default
# and 44s at 64 MiB in raw sqlite3. The cache fills only as pages are touched,
# so a small store pays nothing for the ceiling.
_SQLITE_CACHE_KIB = 65536


def _sqlite_pragmas(busy_timeout_ms: int) -> tuple[tuple[str, str], ...]:
    """Return the pragma list to apply to a SQLite connection.

    ``busy_timeout`` leads so that every pragma and statement after it on this
    connection inherits the retry window, rather than the window arriving only
    once the connection is most of the way set up.
    """
    return (
        ("busy_timeout", str(busy_timeout_ms)),
        ("journal_mode", "WAL"),
        ("synchronous", "NORMAL"),
        ("foreign_keys", "ON"),
        ("cache_size", str(-_SQLITE_CACHE_KIB)),
    )


def _make_pragma_listener(busy_timeout_ms: int):
    """Build a ``connect`` event listener that applies our SQLite pragmas.

    The listener is a closure so the ``busy_timeout`` can be tuned per engine.
    Most engines use the default 30s headroom (needed for bulk graph-edge
    writes), but short-lived best-effort writers — e.g. the cost tracker's
    secondary engine — pass a small timeout so a contended write fails fast and
    is dropped instead of stalling the primary writer for the full window
    (issue #326).
    """

    # Log the first failed switch per engine, not every connection: this engine
    # uses NullPool, so it reconnects per checkout and a store that cannot take
    # WAL would otherwise emit a warning per query. Behaviour does not depend on
    # this flag - every connection still attempts the switch.
    warned = False

    def _set_journal_mode_wal(cursor: object) -> None:
        """Re-issue the WAL switch, but never let it fail the connection.

        The re-issue is defensive: WAL persists in the file, so a store this
        repowise created is already in WAL and the pragma is a no-op that
        cannot contend. It exists only for a store written by an older
        repowise, by ``alembic``, or on a filesystem that refused the first
        switch - and there it can legitimately fail:

        * a concurrent writer holds the brief exclusive lock the transition
          needs, and SQLite does NOT route that lock through the busy handler,
          so it returns SQLITE_BUSY immediately however large ``busy_timeout``
          is;
        * the store or its directory is read-only, giving "attempt to write a
          readonly database".

        None of those stop the connection being useful. The store keeps the
        journal mode it already has and every query still runs, so the failure
        is swallowed here and left to surface on a statement that actually
        needs the write. What shipped before raised out of the ``connect``
        event and took out the whole connection at open time, including reads
        that would have succeeded.

        Deliberately not retried. The listener runs on the event-loop thread
        under SQLAlchemy's greenlet bridge, so sleeping here blocks the loop -
        and when the writer is another task in this same process, that stops it
        reaching the COMMIT the retry is waiting on. The next connection tries
        again at no cost instead.
        """
        nonlocal warned
        try:
            # journal_mode returns the new mode and must be queried, not
            # assigned, because in :memory: databases it silently
            # downgrades to MEMORY.
            cursor.execute("PRAGMA journal_mode=WAL")  # type: ignore[attr-defined]
        except sqlite3.OperationalError as exc:
            if not warned:
                warned = True
                log.warning(
                    "sqlite: could not switch the store to WAL (%s). Continuing "
                    "in its current journal mode; concurrent reads may block on "
                    "writes until a later connection switches it.",
                    exc,
                )

    def _apply_sqlite_pragmas(dbapi_connection: object, _connection_record: object) -> None:
        """Apply busy_timeout, WAL, and FK pragmas on every new SQLite connection.

        Registered as a ``connect`` event listener so it runs once per physical
        connection, including the first one opened after the engine is created and
        every reconnect afterward. WAL is a database-level setting that persists in
        the file, but we re-issue it defensively in case the file was created by an
        older repowise version, by ``alembic``, or by a third-party tool that left
        journal_mode at the default ``delete``.
        """
        cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
        try:
            for name, value in _sqlite_pragmas(busy_timeout_ms):
                if name == "journal_mode":
                    _set_journal_mode_wal(cursor)
                    continue
                cursor.execute(f"PRAGMA {name}={value}")
        finally:
            cursor.close()

    return _apply_sqlite_pragmas


__all__ = [
    "AsyncEngine",
    "AsyncSession",
    "ReadOnlyStoreError",
    "SchemaBehindError",
    "async_sessionmaker",
    "create_engine",
    "create_session_factory",
    "get_configured_db_url",
    "get_db_url",
    "get_repo_db_path",
    "get_session",
    "init_db",
    "is_read_only",
    "read_only_url",
    "refresh_planner_stats",
    "resolve_db_url",
    "schema_behind",
]

DB_FILENAME = "wiki.db"
REPOWISE_DIRNAME = ".repowise"
#: Index summary beside the DB: last synced commit, config fingerprint, versions.
STATE_FILENAME = "state.json"
#: Repo-local vector store directory (see ``vector_store.numpy_store``).
VECTORS_DIRNAME = "vectors"
#: Where an earlier version kept its LanceDB store. Read once, to convert it;
#: lancedb leaves the dependencies in 0.64.
LANCEDB_DIRNAME = "lancedb"
#: Sealed copies of the MCP server's per-index caches, one file per repo and cache.
MCP_CACHE_DIRNAME = "mcp_cache"
DB_ENV_VARS = ("REPOWISE_DB_URL", "REPOWISE_DATABASE_URL")


def get_repo_db_path(repo_path: str | Path) -> Path:
    """Return the repo-local database path ``<repo>/.repowise/wiki.db``."""
    return Path(repo_path).resolve() / REPOWISE_DIRNAME / DB_FILENAME


def _default_db_url(repo_path: str | Path | None = None) -> str:
    """Return the default SQLite URL for a repo-local or global wiki database.

    Always creates the parent directory to prevent sqlite crashes.
    """
    if repo_path is not None:
        db_path = get_repo_db_path(repo_path)
    else:
        db_path = Path.home() / REPOWISE_DIRNAME / DB_FILENAME
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite+aiosqlite:///{db_path.as_posix()}"


def get_db_url(raw_url: str | None = None) -> str:
    """Normalise a database URL to include the async driver prefix.

    - ``sqlite:///...``      → ``sqlite+aiosqlite:///...``
    - ``postgresql://...``   → ``postgresql+asyncpg://...``
    - ``postgresql+psycopg://...`` → unchanged (explicit driver wins)
    - Already async-prefixed URLs are returned as-is.
    - ``None`` → global default: ``~/.repowise/wiki.db``
    """
    if raw_url is None:
        return _default_db_url()

    url = raw_url.strip()

    if url.startswith("sqlite://") and "aiosqlite" not in url:
        return url.replace("sqlite://", "sqlite+aiosqlite://", 1)

    if url.startswith("postgresql://") or url.startswith("postgres://"):
        return url.replace("://", "+asyncpg://", 1)

    return url


def get_configured_db_url() -> str | None:
    """Return the configured DB URL from supported env vars, if present."""
    for env_name in DB_ENV_VARS:
        env_url = os.environ.get(env_name)
        if env_url:
            return get_db_url(env_url)
    return None


def resolve_db_url(repo_path: str | Path | None = None) -> str:
    """Resolve the active DB URL from env vars or the default filesystem path.

    Resolution order:
    1. ``REPOWISE_DB_URL``
    2. ``REPOWISE_DATABASE_URL`` (legacy compatibility)
    3. ``<repo>/.repowise/wiki.db`` when *repo_path* is provided
    4. ``~/.repowise/wiki.db`` otherwise
    """
    configured = get_configured_db_url()
    if configured is not None:
        return configured
    return _default_db_url(repo_path)


def has_db_store(repo_path: str | Path | None = None) -> bool:
    """Whether :func:`resolve_db_url` has a store that already exists.

    A configured database counts as existing. It is shared, it is migrated on
    its own schedule, and the repo-local file it replaces is absent by design,
    so a caller that gates on the file alone skips every write under one.

    The filesystem defaults count only when the file is really there, which is
    what keeps a caller from conjuring an empty database where none existed.
    """
    if get_configured_db_url() is not None:
        return True
    if repo_path is None:
        return False
    return (Path(repo_path) / ".repowise" / "wiki.db").is_file()


class SchemaBehindError(RuntimeError):
    """A store an older repowise wrote, opened where it cannot be reconciled.

    :func:`init_db` back-fills such a store in place; a read-only open cannot,
    and every answer read from it would be missing what it lacks.
    """

    code = "schema_behind"


class ReadOnlyStoreError(RuntimeError):
    """``FullTextSearch.ensure_index`` was called on a store opened read-only.

    ``init_db`` keeps its own contract there: a store already on the current
    schema opens without a write, anything else fails on the write itself.
    """

    code = "read_only_store"


def read_only_url(db_path: str | Path) -> str:
    """The URL that opens the SQLite store at *db_path* read-only and immutable.

    ``mode=ro`` makes every write raise "attempt to write a readonly
    database". ``immutable=1`` tells SQLite the file cannot change while it is
    open, so it takes no locks and never reads a ``-wal`` file: a store in WAL
    mode must be checkpointed before it is served this way (see
    :func:`repowise.core.workspace.registry.publishable`).
    """
    return f"sqlite+aiosqlite:///{Path(db_path).resolve().as_uri()}?mode=ro&immutable=1&uri=true"


def is_read_only(engine: AsyncEngine) -> bool:
    """Whether *engine* was opened read-only (``mode=ro``), as by :func:`read_only_url`."""
    return engine.dialect.name == "sqlite" and engine.url.query.get("mode") == "ro"


def _postgres_positive_int(env_name: str, default: int) -> int:
    """Reject invalid opt-in settings before opening a database connection."""
    raw = os.environ.get(env_name, str(default))
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"{env_name} must be a positive integer") from None
    if value <= 0:
        raise ValueError(f"{env_name} must be a positive integer")
    return value


def _postgres_connect_args() -> dict[str, Any]:
    """Opt in to asyncpg timeouts and server-side TCP keepalive probes.

    Poolers may reject these startup parameters, so send none by default.
    This does not configure keepalive on the client's socket.
    """
    if os.environ.get("REPOWISE_POSTGRES_KEEPALIVE", "").strip().lower() not in {
        "1", "true", "yes", "on",
    }:
        return {}
    return {
        "server_settings": {
            "tcp_keepalives_idle": str(_postgres_positive_int("REPOWISE_POSTGRES_KEEPALIVES_IDLE", 60)),
            "tcp_keepalives_interval": str(
                _postgres_positive_int("REPOWISE_POSTGRES_KEEPALIVES_INTERVAL", 15)
            ),
            "tcp_keepalives_count": str(_postgres_positive_int("REPOWISE_POSTGRES_KEEPALIVES_COUNT", 4)),
        },
        "command_timeout": _postgres_positive_int("REPOWISE_POSTGRES_COMMAND_TIMEOUT", 300),
    }


def create_engine(
    url: str | None = None,
    *,
    echo: bool = False,
    # StaticPool is required for :memory: SQLite so all connections share the same DB.
    # Pass use_static_pool=True explicitly when creating in-memory test engines.
    use_static_pool: bool = False,
    busy_timeout_ms: int | None = None,
    short_lived: bool = True,
) -> AsyncEngine:
    """Create an AsyncEngine for the given database URL.

    For asyncpg, ``REPOWISE_POSTGRES_KEEPALIVE=1`` enables server-side TCP
    keepalive probes and a command timeout. See ``docs/reference/CONFIG.md``
    for defaults, environment overrides, and pooler compatibility.

    Args:
        url:             Raw or async-prefixed database URL.  Defaults to SQLite.
        echo:            Log all SQL statements (useful for debugging).
        use_static_pool: Force StaticPool (required for in-memory SQLite tests).
        busy_timeout_ms: Override the SQLite ``busy_timeout`` (milliseconds) for
                         connections from this engine. Defaults to 30s. Pass a
                         small value for best-effort secondary writers that must
                         never stall the primary writer (issue #326). Ignored
                         for non-SQLite backends.
        short_lived:     Whether this engine is created, used, and disposed
                         within a single call (the pattern almost every caller
                         follows: one CLI command, one workspace update, one
                         background task). Defaults to True, which uses
                         NullPool for PostgreSQL — one connection per checkout,
                         closed on dispose, so a short-lived engine can never
                         hold more than a single Postgres server slot, and an
                         engine that outlives its creating event loop can never
                         hand back a dead pooled connection to a later one
                         (issue #2062's failure class). Pass False only for an
                         engine stored for a process's lifetime and reused
                         across many requests — currently just the FastAPI app
                         and the MCP server — where SQLAlchemy's pooled
                         AsyncAdaptedQueuePool is the correct choice and
                         NullPool would open a fresh connection per request.
                         Ignored for SQLite, which already always uses
                         NullPool (or StaticPool for :memory:) regardless of
                         this flag — SQLite has no equivalent long-lived-pool
                         need since ``aiosqlite`` connections are cheap.
    """
    db_url = get_db_url(url)
    is_sqlite = db_url.startswith("sqlite")

    kwargs: dict = {"echo": echo}

    if is_sqlite:
        # SQLite requires check_same_thread=False for multi-threaded async use
        kwargs["connect_args"] = {"check_same_thread": False}
        if use_static_pool or ":memory:" in db_url:
            # StaticPool: all connect() calls return the same connection.
            # Mandatory for in-memory SQLite — without it each call gets a fresh DB.
            kwargs["poolclass"] = StaticPool
        else:
            kwargs["poolclass"] = NullPool
    else:
        # PostgreSQL. SQLAlchemy pools these connections with
        # AsyncAdaptedQueuePool by default — asyncpg does NOT provide its own
        # pool here (that only happens if something calls asyncpg.create_pool,
        # which nothing in this codebase does). Every create_engine() call in
        # this codebase except the long-lived server/MCP engines is
        # short-lived (create, use, dispose within one async function), so
        # there's no reuse to gain from pooling and every pooled-but-idle
        # connection is a Postgres server slot held for no benefit — or,
        # worse, one that survives past a closed event loop and gets handed
        # to a later, unrelated caller (#2062's failure class). NullPool caps
        # a short-lived engine's footprint at exactly one connection instead
        # of up to 15 (pool_size=5 + max_overflow=10) sitting idle.
        kwargs["pool_pre_ping"] = True
        if db_url.startswith("postgresql+asyncpg://"):
            kwargs["connect_args"] = _postgres_connect_args()
        if short_lived:
            kwargs["poolclass"] = NullPool

    engine = create_async_engine(db_url, **kwargs)
    if is_sqlite:
        # The ``connect`` event fires for the underlying DBAPI connection, so we
        # listen on the sync engine that backs the AsyncEngine.
        timeout = busy_timeout_ms if busy_timeout_ms is not None else _SQLITE_BUSY_TIMEOUT_MS
        event.listen(engine.sync_engine, "connect", _make_pragma_listener(timeout))
        # A host's finding statuses (``finding_status.status_overlay``), laid
        # over each connection checked out inside the overlay's block.
        event.listen(engine.sync_engine, "checkout", finding_status.apply_on_checkout)
    return engine


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Return an async_sessionmaker bound to *engine*.

    expire_on_commit=False: prevents SQLAlchemy from expiring attributes after
    commit, which would require a sync lazy-load (impossible in async context).
    """
    return async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


@asynccontextmanager
async def get_session(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncSession, None]:
    """Async context manager that yields a session and handles commit/rollback."""
    async with session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


def _column_default_sql(column: object, dialect: object) -> str | None:
    """Return a SQL literal/expression suitable for an ADD COLUMN DEFAULT.

    Prefers ``server_default`` (the DDL-level default that the migration
    chain writes); falls back to a static Python ``default=`` value so that
    a model that only declares a Python-side default still gets back-filled
    correctly on legacy tables. Callable Python defaults can't be rendered
    to DDL and are skipped — caller handles the no-default branch.
    """
    server_default = getattr(column, "server_default", None)
    if server_default is not None:
        arg = getattr(server_default, "arg", server_default)
        # TextClause / FetchedValue / func.now() — pass through their string
        # representation so dialect-native constructs survive.
        if isinstance(arg, str):
            escaped = arg.replace("'", "''")
            return f"'{escaped}'"
        return str(arg)

    py_default = getattr(column, "default", None)
    if py_default is not None:
        arg = getattr(py_default, "arg", None)
        if arg is not None and not callable(arg):
            if isinstance(arg, bool):
                # Boolean literals are dialect-specific: SQLite accepts 0/1,
                # while PostgreSQL requires false/true for BOOLEAN columns.
                # Compile the typed value instead of treating bool as int.
                return str(
                    literal(arg, type_=column.type).compile(  # type: ignore[attr-defined]
                        dialect=dialect,
                        compile_kwargs={"literal_binds": True},
                    )
                )
            if isinstance(arg, (int, float)):
                return str(arg)
            if isinstance(arg, str):
                escaped = arg.replace("'", "''")
                return f"'{escaped}'"
    return None


def _add_column_ddl(column: object, dialect: object) -> str:
    """Render the column-definition fragment for ``ALTER TABLE ADD COLUMN``.

    We build this by hand instead of using ``CreateColumn(column).compile()``
    because the latter doesn't emit a DEFAULT clause for Python-side
    ``default=`` values — and a NOT NULL column without a DDL default cannot
    be back-filled onto a populated table. Synthesizing the default from the
    Python default here means the reconciler works even on models whose
    server_default was forgotten (a common drift between model and migration).
    """
    parts = [
        f'"{column.name}"',  # type: ignore[attr-defined]
        column.type.compile(dialect=dialect),  # type: ignore[attr-defined]
    ]
    default_sql = _column_default_sql(column, dialect)
    if default_sql is not None:
        parts.append(f"DEFAULT {default_sql}")
    if not column.nullable:  # type: ignore[attr-defined]
        parts.append("NOT NULL")
    return " ".join(parts)


def _split_blame_line_shares(connection: object) -> int:
    from repowise.core.persistence.crud.git import split_blame_line_shares

    return split_blame_line_shares(connection)  # type: ignore[arg-type]


def _fill_static_costs(connection: object) -> int:
    from repowise.core.persistence.crud.analysis.performance import fill_static_costs

    return fill_static_costs(connection)


#: One-time data fixes that must run when the reconciler adds a column, for
#: rows the new column changes the meaning of. Alembic runs the same step in
#: the column's migration for managed Postgres. Keyed ``table.column``.
_DATA_STEPS_ON_ADD: dict[str, Callable[[object], object]] = {
    "git_metadata.primary_owner_line_pct": _split_blame_line_shares,
    "performance_opportunities.static_cost": _fill_static_costs,
}


def _link_unlinked_changes(connection: Any) -> int:
    from repowise.core.persistence.crud.changes import link_unlinked_changes

    return link_unlinked_changes(connection)


#: One-time data fills that must run when ``create_all`` creates a table on a
#: store that already existed, for rows written before the table did. Alembic
#: runs the same step in the table's migration. Keyed by table name.
_DATA_STEPS_ON_CREATE: dict[str, Callable[[object], object]] = {
    "change_commits": _link_unlinked_changes,
}


def _table_names(connection: object) -> set[str]:
    return set(inspect(connection).get_table_names())


def _fill_created_tables(connection: object, before: set[str]) -> None:
    """Run the :data:`_DATA_STEPS_ON_CREATE` of each table missing from *before*.

    A brand-new store (*before* empty) has nothing to fill. On SQLite the
    table's DDL has already autocommitted, so a step that fails here is not
    retried on the next open; each step's own caller has to repair that (a
    change refresh links any change still unlinked).
    """
    if not before:
        return
    for table, step in _DATA_STEPS_ON_CREATE.items():
        if table not in before:
            _run_data_step(step, connection)


def _run_data_step(step: Callable[[object], object], connection: object) -> None:
    """Run a data step for its effect. Its return value (a row count, often 0)
    is not a statement, so it must never reach ``connection.execute``."""
    step(connection)


#: Tables a SQLite store rebuilds when a column the model now allows NULL in is
#: still NOT NULL on disk: SQLite cannot relax a constraint in place, and the
#: additive reconciler below never does. Leaf tables only, since nothing may
#: reference a table that is copied, dropped and renamed. Each holds derived
#: rows, so an interrupted rebuild costs a recompute, never source data.
#: ``health_snapshots`` is history rather than derived, but small, and an
#: interrupted rebuild leaves its rows in the staging table.
_SQLITE_REBUILD_FOR_NULLABLE: frozenset[str] = frozenset(
    {"health_file_metrics", "health_snapshots"}
)


def _sqlite_rebuild_wiki_pages_pk(connection: object, db_tables: set[str]) -> None:
    """Rebuild ``wiki_pages`` (and ``wiki_page_versions``) on SQLite for ``(repository_id, id)`` PK.

    SQLite enforces ``PRAGMA foreign_keys = ON`` on every connection, so
    ``wiki_page_versions`` (which references ``wiki_pages``) is staged into an
    unreferenced table and dropped before ``wiki_pages`` is replaced, then
    recreated with the composite foreign key.
    """
    inspector = inspect(connection)
    dialect = connection.dialect  # type: ignore[attr-defined]
    run = connection.execute  # type: ignore[attr-defined]
    page_table = Base.metadata.tables["wiki_pages"]
    version_table = Base.metadata.tables["wiki_page_versions"]

    has_versions = "wiki_page_versions" in db_tables
    if has_versions:
        live_ver_cols = {c["name"] for c in inspector.get_columns("wiki_page_versions")}
        ver_cols = [c.name for c in version_table.columns if c.name in live_ver_cols]
        ver_shared = ", ".join(f'"{name}"' for name in ver_cols)
        run(text('DROP TABLE IF EXISTS "_stage_wiki_page_versions"'))
        run(
            text(
                f'CREATE TABLE "_stage_wiki_page_versions" AS '
                f'SELECT {ver_shared} FROM "wiki_page_versions"'
            )
        )
        run(text('DROP TABLE "wiki_page_versions"'))

    live_page_cols = {c["name"] for c in inspector.get_columns("wiki_pages")}
    page_cols = [c.name for c in page_table.columns if c.name in live_page_cols]
    page_shared = ", ".join(f'"{name}"' for name in page_cols)
    quoted_pages = dialect.identifier_preparer.quote("wiki_pages")
    page_ddl = str(CreateTable(page_table).compile(dialect=dialect)).replace(
        f"CREATE TABLE {quoted_pages} ", 'CREATE TABLE "_rebuild_wiki_pages" ', 1
    )
    run(text('DROP TABLE IF EXISTS "_rebuild_wiki_pages"'))
    run(text(page_ddl))
    run(
        text(
            f'INSERT INTO "_rebuild_wiki_pages" ({page_shared}) '
            f'SELECT {page_shared} FROM "wiki_pages"'
        )
    )
    run(text('DROP TABLE "wiki_pages"'))
    run(text('ALTER TABLE "_rebuild_wiki_pages" RENAME TO "wiki_pages"'))
    for index in page_table.indexes:
        run(CreateIndex(index))

    if has_versions:
        ver_ddl = str(CreateTable(version_table).compile(dialect=dialect))
        run(text(ver_ddl))
        run(
            text(
                f'INSERT INTO "wiki_page_versions" ({ver_shared}) '
                f'SELECT {ver_shared} FROM "_stage_wiki_page_versions" s '
                'WHERE EXISTS (SELECT 1 FROM "wiki_pages" p '
                'WHERE p."repository_id" = s."repository_id" AND p."id" = s."page_id")'
            )
        )
        run(text('DROP TABLE "_stage_wiki_page_versions"'))
        for index in version_table.indexes:
            run(CreateIndex(index))
    log.info("schema_table_rebuilt_for_composite_pk", table="wiki_pages")


def _pg_upgrade_wiki_pages_pk(
    connection: object, inspector: Any, db_tables: set[str], pk_name: str | None
) -> None:
    """Promote ``wiki_pages`` PK to ``(repository_id, id)`` on PostgreSQL stores."""
    run = connection.execute  # type: ignore[attr-defined]
    has_versions = "wiki_page_versions" in db_tables
    if has_versions:
        run(
            text(
                "DELETE FROM wiki_page_versions v "
                "WHERE NOT EXISTS ("
                "  SELECT 1 FROM wiki_pages p "
                "  WHERE p.repository_id = v.repository_id AND p.id = v.page_id"
                ")"
            )
        )
        for fk in inspector.get_foreign_keys("wiki_page_versions"):
            if fk.get("referred_table") == "wiki_pages" and fk.get("name"):
                name = _quote_identifier(fk["name"])
                run(text(f'ALTER TABLE "wiki_page_versions" DROP CONSTRAINT {name}'))
    if pk_name:
        run(text(f'ALTER TABLE "wiki_pages" DROP CONSTRAINT {_quote_identifier(pk_name)}'))
    run(text('ALTER TABLE "wiki_pages" ADD CONSTRAINT "pk_wiki_pages" PRIMARY KEY ("repository_id", "id")'))
    if has_versions:
        run(
            text(
                'ALTER TABLE "wiki_page_versions" ADD CONSTRAINT "fk_wiki_page_versions_page" '
                'FOREIGN KEY ("repository_id", "page_id") '
                'REFERENCES "wiki_pages" ("repository_id", "id")'
            )
        )
    log.info("schema_table_rebuilt_for_composite_pk", table="wiki_pages")


def _reconcile_wiki_pages_pk(
    connection: object,
    inspector: Any,
    db_tables: set[str],
    run: Callable[[str, Callable[[], object]], None],
) -> None:
    """Ensure ``wiki_pages`` uses ``(repository_id, id)`` and ``wiki_page_versions`` follows."""
    if "wiki_pages" not in db_tables or not hasattr(inspector, "get_pk_constraint"):
        return
    pk = inspector.get_pk_constraint("wiki_pages")
    pk_cols = pk.get("constrained_columns") or []
    versions_old_fk = False
    if "wiki_page_versions" in db_tables and hasattr(inspector, "get_foreign_keys"):
        versions_old_fk = any(
            fk.get("referred_table") == "wiki_pages"
            and (fk.get("constrained_columns") or []) != ["repository_id", "page_id"]
            for fk in inspector.get_foreign_keys("wiki_page_versions")
        )
    if pk_cols == ["repository_id", "id"] and not versions_old_fk:
        return
    dialect = connection.dialect  # type: ignore[attr-defined]
    if dialect.name == "sqlite":
        run(
            "wiki_pages:composite_pk",
            lambda: _sqlite_rebuild_wiki_pages_pk(connection, db_tables),
        )
    elif dialect.name == "postgresql":
        run(
            "wiki_pages:composite_pk",
            lambda: _pg_upgrade_wiki_pages_pk(connection, inspector, db_tables, pk.get("name")),
        )


def _relax_not_null(connection: object, table: object) -> None:
    """Rebuild *table* from the model if a now-nullable column is NOT NULL.

    SQLite's documented procedure: create the new shape under a staging name,
    copy the shared columns, drop the old table, rename, recreate indexes.
    """
    live = {c["name"]: c for c in inspect(connection).get_columns(table.name)}  # type: ignore[attr-defined]
    columns = [c for c in table.columns if c.name in live]  # type: ignore[attr-defined]
    if not any(c.nullable and not live[c.name]["nullable"] for c in columns):
        return
    name = table.name  # type: ignore[attr-defined]
    staging = f"_rebuild_{name}"
    dialect = connection.dialect  # type: ignore[attr-defined]
    ddl = str(CreateTable(table).compile(dialect=dialect))  # type: ignore[arg-type]
    quoted = dialect.identifier_preparer.quote(name)
    ddl = ddl.replace(f"CREATE TABLE {quoted} ", f'CREATE TABLE "{staging}" ', 1)
    shared = ", ".join(f'"{c.name}"' for c in columns)
    run = connection.execute  # type: ignore[attr-defined]
    run(text(f'DROP TABLE IF EXISTS "{staging}"'))
    run(text(ddl))
    run(text(f'INSERT INTO "{staging}" ({shared}) SELECT {shared} FROM "{name}"'))
    run(text(f'DROP TABLE "{name}"'))
    run(text(f'ALTER TABLE "{staging}" RENAME TO "{name}"'))
    # Indexes went with the old table. Not a per-row loop: one per declared index.
    for index in table.indexes:  # type: ignore[attr-defined]
        run(CreateIndex(index))
    log.info("schema_table_rebuilt_for_nullable", table=name)


def _is_widened(model_type: object, live_type: object) -> bool:
    """True when the model's string column is longer than the live one."""
    if not isinstance(model_type, String) or not isinstance(live_type, String):
        return False
    live_length = live_type.length
    if live_length is None:
        return False
    return model_type.length is None or model_type.length > live_length


def _loosen_postgres_columns(table: object, live: dict[str, dict], dialect: object) -> list:
    """``(label, ALTER)`` pairs bringing live PostgreSQL columns up to the model.

    Only ever loosens: drops a NOT NULL the model no longer declares and widens
    a VARCHAR the model made longer or unbounded. Both are catalog-only changes
    on PostgreSQL and match what migrations 0062, 0064, 0086, 0094 and 0108 do,
    so a database that never ran Alembic (the Docker image's path) still accepts
    what the current code writes. Tightening stays an explicit migration.
    """
    statements = []
    for column in table.columns:  # type: ignore[attr-defined]
        found = live.get(column.name)
        if found is None:
            continue
        what = f"{table.name}.{column.name}:loosen"  # type: ignore[attr-defined]
        target = f'ALTER TABLE "{table.name}" ALTER COLUMN "{column.name}"'  # type: ignore[attr-defined]
        if _is_widened(column.type, found["type"]):
            kind = column.type.compile(dialect=dialect)
            statements.append((what, text(f"{target} TYPE {kind}")))
        if column.nullable and not found["nullable"]:
            statements.append((what, text(f"{target} DROP NOT NULL")))
    return statements


def _reconcile_columns(
    connection: object,
    inspector: Any,
    table: Any,
    run: Callable[[str, Callable[[], object]], None],
    failures: list[tuple[str, Exception]],
) -> None:
    """Loosen and add one existing table's columns (see :func:`_reconcile_schema`)."""
    dialect = connection.dialect  # type: ignore[attr-defined]
    # Render the column DDL fragment exactly as SQLAlchemy would emit
    # it inside CREATE TABLE — preserves type, server_default, and
    # nullability. We deliberately do NOT enforce FK constraints on
    # back-filled columns: SQLite can't add an enforced FK after the
    # fact, and write-time enforcement is sufficient for our purposes.
    # The Alembic-only pgvector column triggers an unknown-type warning.
    with warnings.catch_warnings():
        if dialect.name == "postgresql":  # type: ignore[attr-defined]
            warnings.filterwarnings("ignore", message="Did not recognize type 'vector'")
        db_cols = {c["name"]: c for c in inspector.get_columns(table.name)}
    if dialect.name == "postgresql":  # type: ignore[attr-defined]
        for what, statement in _loosen_postgres_columns(table, db_cols, dialect):
            run(what, lambda statement=statement: statement)
    for column in table.columns:
        if column.name in db_cols:
            continue
        what = f"{table.name}.{column.name}"
        run(
            what,
            lambda table=table, column=column: text(
                f'ALTER TABLE "{table.name}" ADD COLUMN {_add_column_ddl(column, dialect)}'
            ),
        )
        data_step = _DATA_STEPS_ON_ADD.get(what)
        if data_step is not None and not any(name == what for name, _ in failures):
            run(f"{what}:data", lambda data_step=data_step: _run_data_step(data_step, connection))


def _reconcile_schema(connection: object) -> None:
    """Bring an existing database up to ``Base.metadata`` (additive only).

    ``Base.metadata.create_all`` creates tables that are missing but never
    touches tables that already exist — so a user upgrading repowise across
    a release that *added a column* to an existing table will see runtime
    failures like ``no such column: decision_records.verification`` until
    the column is added by hand.

    This function closes that gap generically. It walks every table in
    ``Base.metadata`` and, for each table that already exists in the
    database, issues additive DDL for any **columns** or **indexes**
    declared on the model but missing in the live schema. The reconciler
    is driven entirely by the model definition, so any future migration
    that follows the additive-only convention is picked up automatically
    on the next ``init_db`` call — no per-migration code required here.

    Existing columns are only ever loosened: on PostgreSQL a NOT NULL the
    model dropped is dropped and a VARCHAR the model widened is widened in
    place; on SQLite the tables in ``_SQLITE_REBUILD_FOR_NULLABLE`` are rebuilt
    for nullability, and VARCHAR length is not enforced there.

    Limitations (intentional — these need explicit migrations):
      * column **removals**, **renames**, and narrowing or cross-kind **type
        changes** are NOT reconciled (SQLite can't ALTER COLUMN safely anyway);
      * **constraint changes** (UNIQUE, CHECK, FK) and new NOT NULLs on
        existing columns are NOT reconciled;
      * Postgres extensions / functions (e.g. pgvector) are NOT created
        here — those still belong in Alembic migrations.

    Uses a sync connection (via ``run_sync``) so the SQLAlchemy DDL compilers
    work directly.

    **Not atomic on SQLite, deliberately convergent instead.** ``init_db``
    opens a transactional block, but pysqlite does not begin a transaction for
    DDL, so every ``ALTER TABLE`` and ``CREATE INDEX`` here autocommits as it
    runs. A statement that fails therefore cannot be rolled back, and aborting
    the loop would strand every table ordered after the victim in
    ``Base.metadata`` on that call and on every later one: a permanently
    half-migrated store. So a failed statement is recorded and the walk
    continues, and the first failure is re-raised once the walk is done. Two
    properties follow, both wanted:

      * calling again makes progress, because the tables after the victim are
        reached on the first call rather than never;
      * the caller still sees the error, so a write path fails as loudly as it
        did before. The read paths pair this with
        ``reconcile_schema_best_effort``, which swallows it on purpose.

    On a backend with transactional DDL (PostgreSQL) the first failure poisons
    the transaction, so continuing is pointless and the error is raised at
    once, which keeps that backend's existing all-or-nothing behaviour.
    """
    inspector = inspect(connection)
    db_tables = set(inspector.get_table_names())
    dialect = connection.dialect  # type: ignore[attr-defined]
    # Only SQLite autocommits DDL, which is what makes partial progress real
    # rather than something a rollback undoes on the way out.
    continue_past_failure = dialect.name == "sqlite"  # type: ignore[attr-defined]
    failures: list[tuple[str, Exception]] = []

    def _run(what: str, build: Callable[[], object]) -> None:
        # ``build`` renders the statement as well as running it, because
        # compiling a column's type can fail on its own and that failure has
        # to strand no more than compiling it successfully and failing to
        # execute it would. A data step runs itself and returns None.
        try:
            statement = build()
            if statement is not None:
                connection.execute(statement)  # type: ignore[attr-defined]
        except Exception as exc:  # re-raised below, once the walk is done
            if not continue_past_failure:
                raise
            log.warning(
                "schema_reconcile_statement_failed",
                statement=what,
                error=str(exc),
            )
            failures.append((what, exc))

    existing_tables = [t for t in Base.metadata.tables.values() if t.name in db_tables]

    for table in existing_tables:
        _reconcile_columns(connection, inspector, table, _run, failures)

        # --- Nullability (SQLite only) -----------------------------------
        # After the columns, so the copy carries every one of them, and before
        # the indexes, which the rebuild recreates itself.
        if continue_past_failure and table.name in _SQLITE_REBUILD_FOR_NULLABLE:
            _run(
                f"{table.name}:nullable",
                lambda table=table: _relax_not_null(connection, table),
            )

    _reconcile_wiki_pages_pk(connection, inspector, db_tables, _run)

    # Re-inspect after any table rebuild so indexes already recreated there are skipped.
    if existing_tables:
        inspector = inspect(connection)
    for table in existing_tables:
        # --- Indexes ---------------------------------------------------
        # Only model-declared indexes (i.e. ``Index(...)`` on the table
        # or ``index=True`` on a column) are reconciled. Indexes created
        # by hand in Alembic migrations live on tables we own, so they
        # show up here too once the model is updated to declare them.
        db_indexes = {idx["name"] for idx in inspector.get_indexes(table.name)}
        for index in table.indexes:
            if index.name in db_indexes:
                continue
            _run(
                f"{table.name}:{index.name}",
                lambda index=index: CreateIndex(index),
            )

    if failures:
        what = ", ".join(name for name, _ in failures)
        log.warning(
            "schema_reconcile_incomplete",
            failed=len(failures),
            statements=what,
        )
        raise failures[0][1]


#: Bump when ``_reconcile_schema`` learns a repair the model shape alone does
#: not reveal, so stores stamped by the old code reconcile again.
_RECONCILE_LOGIC_VERSION = 2


@functools.cache
def _model_signature() -> str:
    """What ``create_all`` and ``_reconcile_schema`` act on, as text.

    Tables, column names, types, lengths and nullability, primary key columns,
    and index names.
    """
    parts = [f"logic={_RECONCILE_LOGIC_VERSION}"]
    for name in sorted(Base.metadata.tables):
        table = Base.metadata.tables[name]
        columns = sorted(
            (c.name, type(c.type).__name__, str(getattr(c.type, "length", None)), str(c.nullable))
            for c in table.columns
        )
        pk = [c.name for c in table.primary_key.columns]
        indexes = sorted(str(i.name) for i in table.indexes)
        parts.append(f"{name}|{columns}|{pk}|{indexes}")
    return "\n".join(parts)


def schema_stamp(schema_cookie: int) -> int:
    """The ``PRAGMA user_version`` a store reconciled by these models carries.

    Folds in SQLite's ``schema_version`` cookie, which SQLite itself bumps on
    every DDL statement, so any schema change made after the stamp (an older
    repowise, a ``VACUUM``, a hand edit) reads as unstamped and reconciles.
    Also folds in the registered plugin storage revisions.
    A positive 31-bit int: 0 is what every unstamped store reads.
    """
    from repowise.core.registry.storage_migrations import storage_migrations

    signature = f"{_model_signature()}\ncookie={schema_cookie}"
    revisions = storage_migrations.signature()
    if revisions:
        signature += f"\nplugins={revisions}"
    digest = hashlib.sha256(signature.encode()).digest()
    return int.from_bytes(digest[:4], "big") % (2**31 - 1) + 1


async def _sqlite_stamp_state(conn: Any) -> tuple[int, int]:
    """``(user_version, schema_version)`` of the store behind *conn*."""
    user_version = (await conn.execute(text("PRAGMA user_version"))).scalar()
    cookie = (await conn.execute(text("PRAGMA schema_version"))).scalar()
    return int(user_version or 0), int(cookie or 0)


#: PostgreSQL advisory lock key held while a transaction creates core tables or indexes.
_PG_SCHEMA_LOCK_KEY = 0x7277_7363_6865_6D61  # "rwschema"


async def hold_schema_lock(conn: Any) -> None:
    """On PostgreSQL, serialize schema DDL across processes until *conn*'s transaction ends.

    ``CREATE TABLE`` checks for the table first, so two processes opening one
    empty database at once (a server and a worker starting together) both see
    it missing and the second fails on ``pg_type_typname_nsp_index``. Holding
    this lock makes the second wait, then find the tables the first committed.
    SQLite needs nothing: its writer lock already serializes DDL.
    """
    if conn.dialect.name == "postgresql":
        await conn.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": _PG_SCHEMA_LOCK_KEY}
        )


async def init_db(engine: AsyncEngine) -> None:
    """Create all SQLAlchemy tables and the FTS index for the given engine.

    Also reconciles additive schema drift on legacy databases — a user who
    indexed a repo with an older repowise and then upgrades will have any
    missing columns/indexes back-filled in place rather than hitting a
    cryptic ``no such column`` error from the ORM.

    Then applies pending plugin storage revisions, after loading plugins so the
    stamp covers every registered revision.

    On SQLite a complete pass records :func:`schema_stamp` in
    ``PRAGMA user_version``, and a store still carrying it skips the table
    walk: two header reads in place of reflecting every table, which cost
    about 150ms per open of an unchanged store. Another repowise's models, a
    new or changed plugin revision, or any schema change since the stamp,
    reads as unstamped and reconciles as before; a pending revision leaves it
    unstamped. Other backends reconcile on every call.

    Safe to call on an already-initialised database (idempotent).
    """
    from repowise.core.registry.plugins import load_plugins
    from repowise.core.registry.storage_migrations import storage_migrations

    load_plugins()
    sqlite = engine.dialect.name == "sqlite"
    async with engine.begin() as conn:
        if sqlite:
            stamped, cookie = await _sqlite_stamp_state(conn)
            if stamped == schema_stamp(cookie):
                # The stamp covers every registered revision, so none is pending here.
                storage_migrations.settled(conn)
                return
        await hold_schema_lock(conn)
        before = await conn.run_sync(_table_names)
        await conn.run_sync(Base.metadata.create_all)
        # Raises when the walk is incomplete, so a partial reconcile is never stamped.
        await conn.run_sync(_reconcile_schema)
        await conn.run_sync(_fill_created_tables, before)

        # SQLite-only: create FTS5 virtual table for full-text search.
        # PostgreSQL uses a GIN index added by the Alembic migration.
        #
        # The statement comes from ``search.py`` rather than being written out
        # again here. A second copy of the DDL is how a widened index ends up
        # only half applied: fresh stores would be born on the old column set
        # and then be rebuilt by ``FullTextSearch.ensure_index`` on first use.
        if engine.dialect.name == "sqlite":
            from repowise.core.persistence.search import PAGE_FTS_DDL

            await conn.execute(text(PAGE_FTS_DDL))

    # After the core schema, each revision in its own transaction.
    complete = await storage_migrations.apply_pending(engine)
    if sqlite and complete:
        async with engine.begin() as conn:
            # Last, so the cookie read covers every statement above.
            _, cookie = await _sqlite_stamp_state(conn)
            await _write_stamp(conn, schema_stamp(cookie))


async def _write_stamp(conn: Any, stamp: int) -> None:
    """Record *stamp*, giving up at once on a read-only or locked store.

    A store already on the current schema was opened without any write before
    the stamp existed, so the stamp must not make such an open wait on another
    writer's lock or fail on a read-only file. Unstamped, the next open simply
    reconciles again.
    """
    timeout = (await conn.execute(text("PRAGMA busy_timeout"))).scalar()
    await conn.execute(text("PRAGMA busy_timeout = 0"))
    try:
        await conn.execute(text(f"PRAGMA user_version = {stamp}"))
    except DBAPIError as exc:
        log.debug("schema_stamp_not_written", error=str(exc))
    finally:
        await conn.execute(text(f"PRAGMA busy_timeout = {int(timeout or 0)}"))


# A table whose row count moved past this factor of the count ANALYZE recorded
# has statistics too old to plan by.
_STATS_DRIFT = 2


def _planner_stats_stale(conn: Any) -> bool:
    """Whether a table with rows has no statistics, or its count left the band."""
    # ANALYZE skips virtual tables (the full-text index), so they never count.
    names = [
        r[0]
        for r in conn.exec_driver_sql(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND sql NOT LIKE 'CREATE VIRTUAL TABLE%'"
        )
    ]
    if "sqlite_stat1" not in names:
        return True
    recorded = dict(
        conn.exec_driver_sql(
            "SELECT tbl, MAX(CAST(stat AS INTEGER)) FROM sqlite_stat1 GROUP BY tbl"
        ).all()
    )
    for name in names:
        if name.startswith("sqlite_"):
            continue
        # One statement per table on purpose: SQLite answers a bare COUNT(*)
        # from the b-tree, but scans the rows when the count sits inside a
        # subquery, which made one UNION ALL about 25x slower.
        rows = conn.exec_driver_sql(f'SELECT COUNT(*) FROM "{name}"').scalar() or 0
        before = recorded.get(name)
        if before is None:
            if rows:
                return True
        elif not before / _STATS_DRIFT <= rows <= before * _STATS_DRIFT:
            return True
    return False


def _quote_identifier(name: str) -> str:
    """Quote an SQL identifier for safe inclusion in statements."""
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


async def _refresh_sqlite_planner_stats(engine: AsyncEngine) -> None:
    try:
        async with engine.begin() as conn:
            if await conn.run_sync(_planner_stats_stale):
                await conn.execute(text("ANALYZE"))
    except DBAPIError as exc:  # a locked or read-only store
        log.warning("sqlite.analyze_failed", error=str(exc))


# Tables whose statistics no longer describe them: never analyzed yet holding
# data, a live row count that left the band ANALYZE recorded (the SQLite gate
# in ``_planner_stats_stale``, read from PostgreSQL's own counters), or a data
# file that grew past that band. The size checks matter because the live count
# trails a commit by up to a second, and a bulk load must never be missed.
# Ceiling: VACUUM also resets ``reltuples``; autoanalyze fires before it on
# growth at the default thresholds, so the band rarely recentres unanalyzed.
_PG_STALE_TABLES = f"""
SELECT s.schemaname, s.relname
FROM pg_stat_user_tables s
JOIN pg_class c ON c.oid = s.relid
WHERE s.schemaname = ANY (current_schemas(false))
  AND CASE
    WHEN s.last_analyze IS NULL AND s.last_autoanalyze IS NULL
      THEN pg_relation_size(s.relid) > 0
    ELSE s.n_live_tup NOT BETWEEN c.reltuples / {_STATS_DRIFT} AND c.reltuples * {_STATS_DRIFT}
      OR pg_relation_size(s.relid)
         > c.relpages::bigint * current_setting('block_size')::bigint * {_STATS_DRIFT}
  END
ORDER BY s.schemaname, s.relname
"""


async def _refresh_postgres_planner_stats(
    engine: AsyncEngine, tables: Sequence[str] | None
) -> None:
    try:
        async with engine.begin() as conn:
            if tables is not None:
                quoted = [_quote_identifier(t) for t in tables if t]
            else:
                stale = await conn.execute(text(_PG_STALE_TABLES))
                quoted = [
                    f"{_quote_identifier(schema)}.{_quote_identifier(name)}"
                    for schema, name in stale
                ]
            if not quoted:
                return
            log.debug("postgresql.analyze", tables=len(quoted))
            await conn.execute(text(f"ANALYZE {', '.join(quoted)}"))
    except DBAPIError as exc:
        log.warning("postgresql.analyze_failed", error=str(exc))


async def refresh_planner_stats(
    engine: AsyncEngine,
    tables: Sequence[str] | None = None,
) -> None:
    """Refresh database planner statistics at the end of a write to the index.

    Without statistics the planner guesses, and on a large store it picks
    a wide covering index over the selective one (a full edge-table scan in
    place of an index lookup).

    For SQLite: a full ``ANALYZE``, not a sampled one: every index leads with
    ``repository_id``, which a sample (``analysis_limit``, and ``PRAGMA optimize``
    since SQLite 3.46) reads as selective, so the planner keeps the wrong index.
    It runs only when the statistics are missing or a table's size has drifted,
    since a full pass reads the whole store.

    For PostgreSQL: autovacuum keeps statistics over time, but across a bulk load
    (e.g. init or update) autovacuum has not yet analyzed the newly inserted rows,
    leaving the planner with pre-load or empty statistics. ``ANALYZE`` runs on
    the tables the same gate finds stale (never analyzed, or a row count past
    the drift band), so a small update analyzes nothing and a first index
    analyzes every table it filled. A whole-store ``ANALYZE`` takes about 10 s
    on a 2 GB store. If specific tables are provided, only those are analyzed.

    Other backends keep their own statistics. A failure costs only a slower
    plan, so it never fails the write.
    """
    if engine.dialect.name == "sqlite":
        await _refresh_sqlite_planner_stats(engine)
    elif engine.dialect.name == "postgresql":
        await _refresh_postgres_planner_stats(engine, tables)


async def schema_behind(engine: AsyncEngine) -> bool:
    """Whether a table or column the models declare is missing from the store.

    One catalogue read, so a reader can skip the reconcile ``init_db`` runs and
    pay for it only on a store an older repowise wrote. The tables are checked
    on SQLite only; another backend is migrated by Alembic. On every backend an
    unapplied plugin storage revision counts, unless this process found it pending.
    """
    from repowise.core.registry.plugins import load_plugins
    from repowise.core.registry.storage_migrations import storage_migrations

    load_plugins()
    async with engine.connect() as conn:
        if await storage_migrations.behind(conn):
            return True
        if engine.dialect.name != "sqlite":
            return False
        rows = await conn.execute(
            text(
                "SELECT m.name, p.name FROM sqlite_master AS m "
                "JOIN pragma_table_info(m.name) AS p WHERE m.type = 'table'"
            )
        )
        live: dict[str, set[str]] = {}
        for table, column in rows:
            live.setdefault(table, set()).add(column)
    return any(
        not {c.name for c in table.columns} <= live.get(name, set())
        for name, table in Base.metadata.tables.items()
    )
