"""Moves ``wiki_pages`` to the key ``(repository_id, id)``, and back.

A page id is the page's type and path, so repositories that share a database
can hold the same one. The key names the repository, and
``wiki_page_versions`` references both columns.

``init_db`` and the Alembic migration call these functions. They read the live
schema and never the models, so columns and indexes that only a migration
created survive. Everything happens in the caller's transaction, and an
interrupted move leaves the old tables as they were.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import structlog
from sqlalchemy import Connection, inspect, text
from sqlalchemy.exc import DBAPIError

from repowise.core.persistence.sql import lock_schema

log = structlog.get_logger(__name__)

_PAGES = "wiki_pages"
_VERSIONS = "wiki_page_versions"

#: How long PostgreSQL waits for each table lock. Every query on the table
#: queues behind a waiting ALTER, so one long reader must not hold them all up.
_PG_LOCK_TIMEOUT = "10s"
_PG_LOCK_NOT_AVAILABLE = "55P03"


class PageKeyError(RuntimeError):
    """The page key could not be moved; the database is unchanged."""


@dataclass(frozen=True)
class _Key:
    """A key of ``wiki_pages`` and the ``wiki_page_versions`` columns that reference it."""

    columns: tuple[str, ...]
    reference: tuple[str, ...]
    name: str
    reference_name: str


_PER_REPOSITORY = _Key(
    ("repository_id", "id"),
    ("repository_id", "page_id"),
    "pk_wiki_pages",
    "fk_wiki_page_versions_page",
)
_ID_ONLY = _Key(("id",), ("page_id",), "wiki_pages_pkey", "wiki_page_versions_page_id_fkey")


def store_is_shared(connection: Connection) -> bool:
    """Whether this database holds more than one repository."""
    if not inspect(connection).has_table("repositories"):
        return False
    rows = connection.execute(text("SELECT id FROM repositories LIMIT 2")).all()
    return len(rows) > 1


def pages_keyed_by_repository(connection: Connection) -> bool:
    """Whether the move is done, or there is no page table to move."""
    return _has_key(connection, _PER_REPOSITORY)


def rekey_pages(connection: Connection) -> bool:
    """Key pages by repository; return False when they already are.

    In a shared database one repository's page may have replaced another's, and
    a document's sections may have been left out for the same reason. Clearing
    the section fingerprints makes the next index read those documents again;
    the store-format step rebuilds the other pages.
    """
    if _has_key(connection, _PER_REPOSITORY):
        return False
    with _schema_writer(connection):
        # Another process may have moved it while this one waited.
        if _has_key(connection, _PER_REPOSITORY):
            return False
        shared = store_is_shared(connection)
        if shared:
            connection.execute(
                text("UPDATE wiki_pages SET source_hash = '' WHERE page_type = 'document_section'")
            )
        dropped = _delete_unowned_versions(connection)
        _swap_key(connection, _PER_REPOSITORY)
    log.info("page_key_moved", shared_store=shared, versions_without_page_dropped=dropped)
    return True


def restore_id_key(connection: Connection) -> bool:
    """Undo :func:`rekey_pages`; refuses when two repositories hold one page id."""
    if _has_key(connection, _ID_ONLY):
        return False
    with _schema_writer(connection):
        repeated = connection.execute(
            text("SELECT id FROM wiki_pages GROUP BY id HAVING COUNT(*) > 1 LIMIT 1")
        ).scalar()
        if repeated is not None:
            raise PageKeyError(
                f"Cannot key wiki_pages by id alone: more than one repository has the page "
                f"{repeated!r}. Remove all but one of the repositories first."
            )
        _swap_key(connection, _ID_ONLY)
    return True


def _has_key(connection: Connection, key: _Key) -> bool:
    inspector = inspect(connection)
    if not inspector.has_table(_PAGES):
        return True
    if tuple(inspector.get_pk_constraint(_PAGES)["constrained_columns"]) != key.columns:
        return False
    return not inspector.has_table(_VERSIONS) or any(
        fk["referred_table"] == _PAGES and tuple(fk["constrained_columns"]) == key.reference
        for fk in inspector.get_foreign_keys(_VERSIONS)
    )


@contextmanager
def _schema_writer(connection: Connection) -> Iterator[None]:
    """Hold the one schema writer's place until the caller's transaction ends."""
    if connection.dialect.name == "sqlite":
        # The driver opens no transaction for DDL, so each statement would
        # commit on its own without this.
        driver: Any = connection.connection.driver_connection
        if not driver.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        yield
        return
    lock_schema(connection)
    set_timeout = text("SELECT set_config('lock_timeout', :value, true)")
    before = connection.execute(text("SELECT current_setting('lock_timeout')")).scalar()
    connection.execute(set_timeout, {"value": _PG_LOCK_TIMEOUT})
    try:
        yield
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) != _PG_LOCK_NOT_AVAILABLE:
            raise
        raise PageKeyError(
            f"Could not upgrade the page tables: another session kept wiki_pages or "
            f"wiki_page_versions locked for {_PG_LOCK_TIMEOUT}. Nothing was changed. "
            f"End the long-running queries on this database, then start repowise again."
        ) from exc
    connection.execute(set_timeout, {"value": before})


def _delete_unowned_versions(connection: Connection) -> int:
    """Delete versions whose own repository has no such page; the new key cannot hold them."""
    if not inspect(connection).has_table(_VERSIONS):
        return 0
    return connection.execute(
        text(
            "DELETE FROM wiki_page_versions WHERE NOT EXISTS (SELECT 1 FROM wiki_pages p "
            "WHERE p.id = wiki_page_versions.page_id "
            "AND p.repository_id = wiki_page_versions.repository_id)"
        )
    ).rowcount


def _swap_key(connection: Connection, key: _Key) -> None:
    swap = _swap_on_sqlite if connection.dialect.name == "sqlite" else _swap_on_postgres
    swap(connection, key)


# --- PostgreSQL ---------------------------------------------------------------


def _swap_on_postgres(connection: Connection, key: _Key) -> None:
    inspector = inspect(connection)
    versions = inspector.has_table(_VERSIONS)
    if versions:
        for fk in inspector.get_foreign_keys(_VERSIONS):
            if fk["referred_table"] == _PAGES and fk["name"]:
                name = _quote(connection, fk["name"])
                connection.execute(text(f"ALTER TABLE {_VERSIONS} DROP CONSTRAINT {name}"))
    live = inspector.get_pk_constraint(_PAGES)
    if tuple(live["constrained_columns"]) != key.columns:
        drop = f"DROP CONSTRAINT {_quote(connection, live['name'])}, " if live["name"] else ""
        connection.execute(
            text(
                f"ALTER TABLE {_PAGES} {drop}"
                f"ADD CONSTRAINT {key.name} PRIMARY KEY ({', '.join(key.columns)})"
            )
        )
    if versions:
        connection.execute(
            text(
                f"ALTER TABLE {_VERSIONS} ADD CONSTRAINT {key.reference_name} "
                f"FOREIGN KEY ({', '.join(key.reference)}) "
                f"REFERENCES {_PAGES} ({', '.join(key.columns)})"
            )
        )


# --- SQLite -------------------------------------------------------------------


def _swap_on_sqlite(connection: Connection, key: _Key) -> None:
    """Copy both tables into new ones, since SQLite cannot alter a key in place."""
    run = connection.exec_driver_sql
    tables = [t for t in (_PAGES, _VERSIONS) if inspect(connection).has_table(t)]
    # Indexes and triggers go with the old tables. An automatic index has no SQL.
    attached = [
        row[0]
        for table in tables
        for row in run(
            "SELECT sql FROM sqlite_master WHERE type IN ('index', 'trigger') "
            "AND sql IS NOT NULL AND tbl_name = ? ORDER BY type, name",
            (table,),
        )
    ]
    for table in tables:
        columns, ddl = _new_table(connection, table, key)
        run(ddl)
        run(f"INSERT INTO _new_{table} ({columns}) SELECT {columns} FROM {table}")
    # Versions first: they reference the pages.
    for table in reversed(tables):
        run(f"DROP TABLE {table}")
    for table in tables:
        run(f"ALTER TABLE _new_{table} RENAME TO {table}")
    for statement in attached:
        run(statement)
    if not _has_key(connection, key):
        raise PageKeyError("The rebuilt page tables do not have the expected key.")
    if _VERSIONS in tables and run(f"PRAGMA foreign_key_check({_VERSIONS})").first():
        raise PageKeyError("A page version references a page that does not exist.")


def _new_table(connection: Connection, table: str, key: _Key) -> tuple[str, str]:
    """The live column list, and the DDL of ``_new_<table>`` with *key* in place."""

    def names(columns: Any) -> str:
        return ", ".join(_quote(connection, c) for c in columns)

    live = connection.exec_driver_sql(f"PRAGMA table_info({table})").mappings().all()
    parts = []
    for column in live:
        part = f"{_quote(connection, column['name'])} {column['type']}"
        if column["dflt_value"] is not None:
            part += f" DEFAULT ({column['dflt_value']})"
        parts.append(part + (" NOT NULL" if column["notnull"] else ""))
    if table == _PAGES:
        parts.append(f"CONSTRAINT {key.name} PRIMARY KEY ({names(key.columns)})")
    else:
        parts.append("PRIMARY KEY (id)")
        # Renaming _new_wiki_pages rewrites this reference with it.
        parts.append(
            f"CONSTRAINT {key.reference_name} FOREIGN KEY ({names(key.reference)}) "
            f"REFERENCES _new_{_PAGES} ({names(key.columns)})"
        )
    for fk in inspect(connection).get_foreign_keys(table):
        if fk["referred_table"] == _PAGES:
            continue
        options = fk.get("options") or {}
        actions = "".join(
            f" ON {event} {options[option]}"
            for option, event in (("ondelete", "DELETE"), ("onupdate", "UPDATE"))
            if options.get(option)
        )
        parts.append(
            f"FOREIGN KEY ({names(fk['constrained_columns'])}) REFERENCES "
            f"{_quote(connection, fk['referred_table'])} ({names(fk['referred_columns'])}){actions}"
        )
    return names(c["name"] for c in live), f"CREATE TABLE _new_{table} ({', '.join(parts)})"


def _quote(connection: Connection, name: str) -> str:
    return connection.dialect.identifier_preparer.quote_identifier(name)
