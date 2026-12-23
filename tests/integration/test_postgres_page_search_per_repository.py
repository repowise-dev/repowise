"""PostgreSQL search keeps two repositories' pages apart, by text and by vector.

Skipped unless a PostgreSQL URL with pgvector is configured::

    REPOWISE_TEST_PG_URL=postgresql+asyncpg://user@localhost:5432/repowise_test \\
        uv run pytest tests/integration/test_postgres_page_search_per_repository.py
"""

from __future__ import annotations

import os

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from repowise.core.persistence.crud import upsert_repository
from repowise.core.persistence.database import get_session, init_db
from repowise.core.persistence.search import FullTextSearch
from repowise.core.persistence.vector_store import PgVectorStore
from repowise.core.providers.embedding.base import MockEmbedder
from tests.shared_pages import add_page, key_pages_by_repository

PG_URL = os.environ.get("REPOWISE_TEST_PG_URL")

pytestmark = pytest.mark.skipif(
    not PG_URL, reason="REPOWISE_TEST_PG_URL not set: PostgreSQL-only regression"
)

_README = "file_page:README.md"


@pytest.fixture
async def shared():
    """``(session factory, repository a, repository b)``, both holding a README page."""
    # The schema is dropped, so refuse a database not named like a scratch one.
    database = (PG_URL or "").rsplit("/", 1)[-1].split("?")[0]
    if "test" not in database and "scratch" not in database:
        pytest.skip(f"refusing to drop {database!r}: name it *test* or *scratch*")
    engine = create_async_engine(PG_URL or "")
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
        await conn.execute(text("CREATE EXTENSION vector"))
    await init_db(engine)
    await key_pages_by_repository(engine)
    async with engine.begin() as conn:
        # The Alembic migration adds this column; init_db does not.
        await conn.execute(
            text(f"ALTER TABLE wiki_pages ADD embedding vector({MockEmbedder.dimensions})")
        )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    repos = []
    for name, word in (("a", "ledger"), ("b", "printers")):
        async with get_session(sessions) as session:
            repo = await upsert_repository(session, name=name, local_path=f"/{name}")
        await add_page(
            engine,
            repo.id,
            "README.md",
            content=f"Invoices reach the {word} of repository {name}.",
            metadata_json=f'{{"exports": ["{word}"]}}',
        )
        repos.append(repo.id)
    yield sessions, *repos
    await engine.dispose()


async def test_full_text_search_reads_one_repository(shared):
    sessions, a, b = shared
    fts = FullTextSearch(sessions.kw["bind"])
    await fts.ensure_index()

    assert {h.repository_id: "ledger" in h.snippet for h in await fts.search("invoices")} == {
        a: True,
        b: False,
    }
    only_b = fts.for_repository(b)
    assert [h.repository_id for h in await only_b.search("invoices")] == [b]
    assert await only_b.search("ledger") == []
    assert await only_b.list_indexed_ids() == {_README}


async def test_vectors_belong_to_one_repository(shared):
    sessions, a, b = shared
    stores = {r: PgVectorStore(sessions, MockEmbedder(), repository_id=r) for r in (a, b)}

    await stores[a].embed_batch([(_README, "invoices", {})])
    assert await stores[a].list_page_ids() == {_README}
    assert await stores[b].existing_page_ids({_README}) == set()

    await stores[b].embed_and_upsert(_README, "invoices", {})
    (hit,) = await stores[a].search("invoices")
    assert (hit.repository_id, "ledger" in hit.snippet) == (a, True)
    assert [len(hits) for hits in await stores[b].search_many(["invoices", "printers"])] == [1, 1]

    await stores[a].delete_many([_README])
    assert await stores[b].list_page_ids() == {_README}

    summary = await stores[b].get_page_summary_by_path("README.md")
    assert summary is not None and summary["key_exports"] == ["printers"]
    assert await stores[b].get_page_summaries_by_paths(["README.md"]) == {"README.md": summary}
