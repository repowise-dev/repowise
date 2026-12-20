"""PostgreSQL #3066. REPOWISE_TEST_PG_URL needs CREATEDB and pgvector."""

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
from sqlalchemy import insert, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from repowise.core.persistence.database import init_db
from repowise.core.persistence.models import Repository

CORE = Path(__file__).resolve().parents[2] / "packages" / "core"


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch) -> Iterator[Config]:
    url = os.getenv("REPOWISE_TEST_PG_URL")
    if not url:
        pytest.skip("requires PostgreSQL")
    admin = make_url(url).set(drivername="postgresql+asyncpg")
    name = f"repowise_test_{uuid4().hex}"

    async def execute(sql: str) -> None:
        engine = create_async_engine(admin, isolation_level="AUTOCOMMIT")
        try:
            async with engine.connect() as conn:
                await conn.exec_driver_sql(sql)
        finally:
            await engine.dispose()

    config = Config()
    config.set_main_option("script_location", str(CORE / "alembic"))
    monkeypatch.setenv(
        "DATABASE_URL", admin.set(database=name).render_as_string(hide_password=False)
    )
    asyncio.run(execute(f"CREATE DATABASE {name}"))
    try:
        yield config
    finally:
        asyncio.run(execute(f"DROP DATABASE {name}"))


async def _bootstrap() -> None:
    engine = create_async_engine(os.environ["DATABASE_URL"])
    try:
        await init_db(engine)
        async with engine.begin() as conn:
            await conn.execute(
                insert(Repository).values(id="keep", name="legacy", local_path="/repo")
            )
    finally:
        await engine.dispose()


async def _sql(statement: str) -> object:
    engine = create_async_engine(os.environ["DATABASE_URL"])
    try:
        async with engine.begin() as conn:
            result = await conn.execute(text(statement))
            return result.scalar() if result.returns_rows else None
    finally:
        await engine.dispose()


@pytest.mark.parametrize("empty_history", [False, True])
def test_upgrade_does_not_replay_initial_revision(database: Config, empty_history: bool) -> None:
    asyncio.run(_bootstrap())
    if empty_history:
        asyncio.run(_sql("CREATE TABLE alembic_version (version_num varchar(32) PRIMARY KEY)"))
    for _ in range(2):
        with pytest.raises(RuntimeError, match=r"legacy.*0001"):
            command.upgrade(database, "head")
        assert asyncio.run(_sql("SELECT name FROM repositories WHERE id='keep'")) == "legacy"
        if empty_history:
            assert asyncio.run(_sql("SELECT count(*) FROM alembic_version")) == 0
        else:
            assert asyncio.run(_sql("SELECT to_regclass('alembic_version')")) is None


def test_fresh_and_versioned_upgrade(database: Config) -> None:
    command.upgrade(database, "0001")
    command.upgrade(database, "head")
    command.upgrade(database, "head")
    head = ScriptDirectory.from_config(database).get_current_head()
    assert asyncio.run(_sql("SELECT version_num FROM alembic_version")) == head


def test_version_in_another_schema_cannot_mask_unversioned_tables(
    database: Config,
) -> None:
    asyncio.run(_sql("CREATE SCHEMA app"))
    asyncio.run(_sql("CREATE TABLE app.repositories (id integer PRIMARY KEY)"))
    asyncio.run(_sql("CREATE TABLE public.alembic_version (version_num varchar(32) PRIMARY KEY)"))
    head = ScriptDirectory.from_config(database).get_current_head()
    asyncio.run(_sql(f"INSERT INTO public.alembic_version VALUES ('{head}')"))
    name = make_url(os.environ["DATABASE_URL"]).database
    asyncio.run(_sql(f"ALTER DATABASE {name} SET search_path TO app, public"))
    with pytest.raises(RuntimeError, match=r"public\.alembic_version.*search_path"):
        command.upgrade(database, "head")
    assert asyncio.run(_sql("SELECT to_regclass('app.alembic_version')")) is None


def test_verified_stamp_still_works(database: Config) -> None:
    # Simulate lost history for a schema we know was created at exactly 0001.
    command.upgrade(database, "0001")
    asyncio.run(_sql("DELETE FROM alembic_version"))
    command.current(database)
    command.stamp(database, "0001")
    assert asyncio.run(_sql("SELECT version_num FROM alembic_version")) == "0001"


@pytest.mark.parametrize("history", ["missing", "empty", "reconciled"])
def test_recovers_exact_baseline(database: Config, history: str) -> None:
    command.upgrade(database, "0167")
    if history == "reconciled":
        asyncio.run(_bootstrap())
    else:
        asyncio.run(
            _sql("INSERT INTO repositories (id, name, local_path) VALUES ('keep','legacy','/repo')")
        )
    asyncio.run(
        _sql(
            "DROP TABLE alembic_version" if history == "missing" else "DELETE FROM alembic_version"
        )
    )
    for _ in range(2):
        command.upgrade(database, "0167")
        assert asyncio.run(_sql("SELECT version_num FROM alembic_version")) == "0167"
        assert asyncio.run(_sql("SELECT name FROM repositories WHERE id='keep'")) == "legacy"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("DROP INDEX idx_wiki_pages_fts", "indexes"),
        ("ALTER TABLE wiki_pages ALTER COLUMN embedding TYPE vector(768)", "columns"),
        (
            "ALTER TABLE repositories ALTER COLUMN default_branch DROP DEFAULT",
            "columns",
        ),
        (
            "ALTER TABLE wiki_pages DROP CONSTRAINT wiki_pages_repository_id_fkey",
            "constraints",
        ),
    ],
)
def test_schema_drift_refuses_stamp(database: Config, change: str, reason: str) -> None:
    command.upgrade(database, "0167")
    asyncio.run(_sql("DROP TABLE alembic_version"))
    asyncio.run(_sql(change))
    with pytest.raises(RuntimeError, match=reason):
        command.upgrade(database, "head")
    assert asyncio.run(_sql("SELECT to_regclass('alembic_version')")) is None


def test_pending_attribution_refuses_stamp(database: Config) -> None:
    command.upgrade(database, "0167")
    asyncio.run(_sql("DELETE FROM alembic_version"))
    asyncio.run(
        _sql("INSERT INTO repositories (id, name, local_path) VALUES ('keep','legacy','/repo')")
    )
    asyncio.run(
        _sql(
            "INSERT INTO git_commits (id, repository_id, sha, created_at, updated_at) VALUES ('old','keep','abc', now(), now())"
        )
    )
    with pytest.raises(RuntimeError, match="0109"):
        command.upgrade(database, "head")
    assert asyncio.run(_sql("SELECT count(*) FROM alembic_version")) == 0
    assert asyncio.run(_sql("SELECT count(*) FROM git_commits WHERE attribution IS NULL")) == 1


def test_stamp_rolls_back_if_upgrade_fails(
    database: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    from alembic.runtime.migration import MigrationContext

    command.upgrade(database, "0167")
    asyncio.run(_sql("DROP TABLE alembic_version"))
    with pytest.raises(RuntimeError, match="0167 or later"):
        command.upgrade(database, "0166")

    def fail_after_stamp(self: MigrationContext) -> None:
        assert self.get_current_heads() == ("0167",)
        raise RuntimeError("later upgrade failed")

    monkeypatch.setattr(MigrationContext, "run_migrations", fail_after_stamp)
    with pytest.raises(RuntimeError, match="later upgrade failed"):
        command.upgrade(database, "head")
    assert asyncio.run(_sql("SELECT to_regclass('alembic_version')")) is None


def test_supplemented_startup_schema(database: Config) -> None:
    asyncio.run(_bootstrap())
    sql = (CORE / "alembic" / "supplement_0167.sql").read_text()

    async def supplement() -> None:
        engine = create_async_engine(os.environ["DATABASE_URL"])
        try:
            async with engine.begin() as conn:
                for statement in sql.split(";"):
                    if statement.strip():
                        await conn.exec_driver_sql(statement)
        finally:
            await engine.dispose()

    asyncio.run(supplement())
    command.upgrade(database, "0167")
    assert asyncio.run(_sql("SELECT version_num FROM alembic_version")) == "0167"
    assert asyncio.run(_sql("SELECT name FROM repositories WHERE id='keep'")) == "legacy"


@pytest.mark.parametrize(
    ("statement", "reason"),
    [
        (
            "INSERT INTO security_findings (repository_id, file_path, severity, kind, snippet) "
            "VALUES ('keep','a','high','hardcoded_secret','example')",
            "0077",
        ),
        (
            "INSERT INTO graph_nodes (id, repository_id, node_id, is_entry_point) "
            "VALUES ('old','keep','node', true)",
            "0091",
        ),
        (
            "INSERT INTO health_findings (id, repository_id, file_path, severity, biomarker_type) "
            "VALUES ('old','keep','a','high','bumpy_road')",
            "0114",
        ),
    ],
)
def test_unresolved_data_refuses_stamp(database: Config, statement: str, reason: str) -> None:
    command.upgrade(database, "0167")
    asyncio.run(_sql("DELETE FROM alembic_version"))
    asyncio.run(
        _sql("INSERT INTO repositories (id, name, local_path) VALUES ('keep','legacy','/repo')")
    )
    asyncio.run(_sql(statement))
    with pytest.raises(RuntimeError, match=reason):
        command.upgrade(database, "head")
    assert asyncio.run(_sql("SELECT count(*) FROM alembic_version")) == 0


def test_history_outside_search_path_refuses_stamp(database: Config) -> None:
    command.upgrade(database, "0167")
    asyncio.run(_sql("CREATE SCHEMA other"))
    asyncio.run(_sql("ALTER TABLE public.alembic_version SET SCHEMA other"))
    with pytest.raises(RuntimeError, match="another schema"):
        command.upgrade(database, "head")
    assert asyncio.run(_sql("SELECT to_regclass('public.alembic_version')")) is None
    assert asyncio.run(_sql("SELECT version_num FROM other.alembic_version")) == "0167"


def test_empty_target_does_not_duplicate_hidden_repo(database: Config) -> None:
    asyncio.run(_sql("CREATE SCHEMA original"))
    asyncio.run(_sql("CREATE TABLE original.repositories (id integer PRIMARY KEY)"))
    asyncio.run(_sql("CREATE TABLE original.wiki_pages (id integer PRIMARY KEY)"))
    with pytest.raises(RuntimeError, match=r"original.*search_path"):
        command.upgrade(database, "0001")
    assert asyncio.run(_sql("SELECT to_regclass('public.repositories')")) is None
    assert asyncio.run(_sql("SELECT to_regclass('public.alembic_version')")) is None


def test_shadowed_table_does_not_block_versioned_upgrade(database: Config) -> None:
    command.upgrade(database, "0001")
    asyncio.run(_sql("CREATE SCHEMA other"))
    asyncio.run(_sql("CREATE TABLE other.repositories (id integer PRIMARY KEY)"))
    name = make_url(os.environ["DATABASE_URL"]).database
    asyncio.run(_sql(f"ALTER DATABASE {name} SET search_path TO public, other"))
    command.upgrade(database, "0002")
    assert asyncio.run(_sql("SELECT version_num FROM public.alembic_version")) == "0002"


def test_unlogged_history_cannot_receive_stamp(database: Config) -> None:
    command.upgrade(database, "0167")
    asyncio.run(_sql("DELETE FROM alembic_version"))
    asyncio.run(_sql("ALTER TABLE alembic_version SET UNLOGGED"))
    with pytest.raises(RuntimeError, match="alembic_version"):
        command.upgrade(database, "head")
    assert asyncio.run(_sql("SELECT count(*) FROM alembic_version")) == 0


def test_disabled_fk_enforcement_refuses_stamp(database: Config) -> None:
    command.upgrade(database, "0167")
    asyncio.run(_sql("DROP TABLE alembic_version"))
    if not asyncio.run(_sql("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")):
        pytest.skip("PostgreSQL requires a superuser to disable foreign key triggers")
    asyncio.run(_sql("ALTER TABLE wiki_pages DISABLE TRIGGER ALL"))
    with pytest.raises(RuntimeError, match="triggers"):
        command.upgrade(database, "head")
    assert asyncio.run(_sql("SELECT to_regclass('public.alembic_version')")) is None
