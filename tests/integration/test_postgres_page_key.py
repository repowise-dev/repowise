"""PostgreSQL: an existing database moves to the page key ``(repository_id, id)``.

Covers both ways a database gets there: Alembic from 0167, and ``init_db`` on
one that ``create_all`` made, which has no Alembic history.

Skipped unless a PostgreSQL URL with pgvector is configured::

    REPOWISE_TEST_PG_URL=postgresql+asyncpg://user@localhost:5432/repowise_test \\
        uv run pytest tests/integration/test_postgres_page_key.py
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from repowise.core.persistence import page_key
from repowise.core.persistence.database import init_db
from repowise.core.persistence.page_key import PageKeyError
from tests.integration.postgres_reset import reset_database

PG_URL = os.environ.get("REPOWISE_TEST_PG_URL")

pytestmark = pytest.mark.skipif(
    not PG_URL, reason="REPOWISE_TEST_PG_URL not set: PostgreSQL-only regression"
)

CORE_ROOT = Path(__file__).resolve().parents[2] / "packages" / "core"

#: The page tables as releases before the move created them.
OLD_KEY = (
    "ALTER TABLE wiki_page_versions DROP CONSTRAINT fk_wiki_page_versions_page",
    "ALTER TABLE wiki_pages DROP CONSTRAINT pk_wiki_pages, "
    "ADD CONSTRAINT wiki_pages_pkey PRIMARY KEY (id)",
    "ALTER TABLE wiki_page_versions ADD CONSTRAINT wiki_page_versions_page_id_fkey "
    "FOREIGN KEY (page_id) REFERENCES wiki_pages (id)",
)
PAGE = (
    "INSERT INTO wiki_pages (id, repository_id, page_type, title, content, summary, target_path, "
    "source_hash, content_hash, model_name, provider_name, input_tokens, output_tokens, "
    "cached_tokens, generation_level, version, confidence, freshness_status, metadata_json, "
    "pinned, created_at, updated_at) VALUES ('{id}', '{repo}', '{type}', 't', '{repo} text', '', "
    "'x', 'hash', '', 'm', 'p', 0, 0, 0, 0, 1, 1, 'fresh', '{{}}', false, now(), now())"
)
VERSION = (
    "INSERT INTO wiki_page_versions (id, page_id, repository_id, version, page_type, title, "
    "content, source_hash, model_name, provider_name, input_tokens, output_tokens, confidence, "
    "archived_at) VALUES ('{id}', '{page}', '{repo}', 1, 'file_page', 't', 'c', 'h', 'm', 'p', "
    "0, 0, 1, now())"
)
ROWS = (
    *(
        "INSERT INTO repositories (id, name, local_path, url, default_branch, settings_json, "
        f"created_at, updated_at) VALUES ('{r}', '{r}', '/{r}', '', 'main', '{{}}', now(), now())"
        for r in "ab"
    ),
    PAGE.format(id="file_page:x", repo="a", type="file_page"),
    PAGE.format(id="document_section:x#s", repo="a", type="document_section"),
    PAGE.format(id="file_page:y", repo="b", type="file_page"),
    VERSION.format(id="v1", page="file_page:x", repo="a"),
    VERSION.format(id="v2", page="file_page:y", repo="b"),
    VERSION.format(id="stray", page="file_page:x", repo="b"),
)


def _engine():
    return create_async_engine(PG_URL or "", poolclass=NullPool)


def _run(*statements: str) -> list:
    async def run() -> list:
        engine = _engine()
        async with engine.begin() as conn:
            for statement in statements:
                result = await conn.execute(text(statement))
            rows = [tuple(r) for r in result] if result.returns_rows else []
        await engine.dispose()
        return rows

    return asyncio.run(run())


async def _init_db() -> None:
    engine = _engine()
    try:
        await init_db(engine)
    finally:
        await engine.dispose()


def _alembic(step, revision: str) -> None:
    # env.py's fileConfig() resets stdlib logging, which breaks caplog later.
    with patch("logging.config.fileConfig"):
        step(Config("alembic.ini"), revision)


def _keys() -> list:
    return _run(
        "SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid), convalidated "
        "FROM pg_constraint WHERE contype IN ('p', 'f') "
        "AND conrelid IN ('wiki_pages'::regclass, 'wiki_page_versions'::regclass) ORDER BY 1, 2"
    )


@pytest.fixture(autouse=True)
def empty_pg(monkeypatch: pytest.MonkeyPatch) -> None:
    reset_database(PG_URL or "")
    monkeypatch.setenv("DATABASE_URL", PG_URL or "")
    monkeypatch.chdir(CORE_ROOT)


@pytest.fixture
def fresh_keys(empty_pg: None) -> list:
    """The keys of a database the current models created."""
    asyncio.run(_init_db())
    keys = _keys()
    reset_database(PG_URL or "")
    return keys


def _seed_old_database(origin: str) -> None:
    if origin == "alembic":
        _alembic(command.upgrade, "0167")
    else:
        asyncio.run(_init_db())
        _run(*OLD_KEY)
    _run(*ROWS)


@pytest.mark.parametrize(
    ("origin", "route"),
    [
        ("alembic", "alembic"),
        ("alembic", "init_db"),
        ("alembic", "init_db then alembic"),
        ("create_all", "init_db"),
    ],
)
def test_every_route_gives_the_keys_of_a_new_database(
    fresh_keys: list, origin: str, route: str
) -> None:
    _seed_old_database(origin)
    extras = (
        "SELECT (SELECT count(*) FROM information_schema.columns "
        "WHERE table_name = 'wiki_pages' AND column_name = 'embedding'), "
        "(SELECT count(*) FROM pg_indexes WHERE indexname = 'idx_wiki_pages_fts')"
    )
    before = _run(extras)
    if origin == "alembic":
        assert before == [(1, 1)]

    for step in route.split(" then "):
        if step == "alembic":
            _alembic(command.upgrade, "0168")
        else:
            asyncio.run(_init_db())
            asyncio.run(_init_db())  # nothing left to do

    assert _keys() == fresh_keys
    assert _run(extras) == before
    assert _run("SELECT id FROM wiki_page_versions ORDER BY id") == [("v1",), ("v2",)]
    assert _run("SELECT id, source_hash FROM wiki_pages ORDER BY id") == [
        ("document_section:x#s", ""),
        ("file_page:x", "hash"),
        ("file_page:y", "hash"),
    ]
    _run(PAGE.format(id="file_page:x", repo="b", type="file_page"))


def test_downgrade_restores_the_old_key_or_refuses(fresh_keys: list) -> None:
    _alembic(command.upgrade, "0167")
    old = _keys()
    _alembic(command.upgrade, "0168")
    _run(*ROWS[:-1])
    _alembic(command.downgrade, "0167")
    assert _keys() == old

    _alembic(command.upgrade, "0168")
    _run(PAGE.format(id="file_page:x", repo="b", type="file_page"))
    with pytest.raises(PageKeyError, match="more than one repository has the page 'file_page:x'"):
        _alembic(command.downgrade, "0167")
    assert _keys() == fresh_keys


def test_a_long_reader_gives_a_clear_error_and_changes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_old_database("create_all")
    before = _keys()
    monkeypatch.setattr(page_key, "_PG_LOCK_TIMEOUT", "200ms")

    async def upgrade_beside_a_reader() -> None:
        engine = _engine()
        async with engine.connect() as reader:
            await reader.execute(text("SELECT count(*) FROM wiki_pages"))
            with pytest.raises(PageKeyError, match="another session kept wiki_pages"):
                await _init_db()
        await engine.dispose()

    asyncio.run(upgrade_beside_a_reader())
    assert _keys() == before
    assert len(_run("SELECT id FROM wiki_page_versions")) == 3

    asyncio.run(_init_db())
    assert _keys() != before


def test_processes_starting_together_all_succeed(fresh_keys: list) -> None:
    _seed_old_database("create_all")

    async def start() -> None:
        await asyncio.gather(*(_init_db() for _ in range(4)))

    asyncio.run(start())
    assert _keys() == fresh_keys
    assert len(_run("SELECT id FROM wiki_page_versions")) == 2
