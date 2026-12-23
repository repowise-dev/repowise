"""PostgreSQL: two runs that write the same page ids at once do not deadlock.

Skipped unless a PostgreSQL URL is configured::

    REPOWISE_TEST_PG_URL=postgresql+asyncpg://user@localhost:5432/repowise_test \\
        uv run pytest tests/integration/test_postgres_page_upserts_concurrent.py
"""

from __future__ import annotations

import asyncio
import os

import pytest
from sqlalchemy.exc import IntegrityError

from repowise.core.generation.models import GeneratedPage
from repowise.core.persistence import create_engine, create_session_factory, get_session, init_db
from repowise.core.persistence.crud import (
    get_pages,
    upsert_pages_from_generated,
    upsert_repository,
)
from tests.integration.postgres_reset import reset_database

PG_URL = os.environ.get("REPOWISE_TEST_PG_URL")

pytestmark = pytest.mark.skipif(
    not PG_URL, reason="REPOWISE_TEST_PG_URL not set: PostgreSQL-only regression"
)

_PAGES = 2000


@pytest.fixture
async def shared():
    """``(session factory, repository a, repository b)`` over an empty database."""
    await asyncio.to_thread(reset_database, PG_URL or "")
    engine = create_engine(PG_URL or "")
    await init_db(engine)
    sessions = create_session_factory(engine)
    async with get_session(sessions) as session:
        a, b = [
            (await upsert_repository(session, name=n, local_path=f"/{n}")).id for n in ("a", "b")
        ]
    yield sessions, a, b
    await engine.dispose()


def _pages(text: str) -> list[GeneratedPage]:
    return [
        GeneratedPage(
            page_id=f"file_page:src/{i:05d}.py",
            page_type="file_page",
            title=str(i),
            content=text,
            source_hash=text,
            model_name="m",
            provider_name="p",
            input_tokens=0,
            output_tokens=0,
            cached_tokens=0,
            generation_level=2,
            target_path=f"src/{i:05d}.py",
            created_at="2026-01-01T00:00:00+00:00",
            updated_at="2026-01-01T00:00:00+00:00",
        )
        for i in range(_PAGES)
    ]


async def _write_at_once(sessions, first: str, second: str, round_: str) -> list:
    """Both writes at once, the second in the opposite order; what each raised."""

    async def write(repo_id: str, pages: list[GeneratedPage]) -> None:
        async with get_session(sessions) as session:
            await upsert_pages_from_generated(session, pages, repo_id)

    return await asyncio.gather(
        write(first, _pages(f"{first} {round_} 1")),
        write(second, _pages(f"{second} {round_} 2")[::-1]),
        return_exceptions=True,
    )


async def test_two_repositories_write_the_same_page_ids_at_once(shared):
    sessions, a, b = shared
    for round_ in ("new", "changed"):
        assert await _write_at_once(sessions, a, b, round_) == [None, None]
    for repo_id in (a, b):
        async with get_session(sessions) as session:
            pages = await get_pages(session, repo_id, None)
        assert len(pages) == _PAGES
        assert all(p.content.startswith(f"{repo_id} changed") for p in pages)


async def test_two_runs_of_one_repository_never_deadlock(shared):
    sessions, a, _ = shared
    # Both insert the same new rows: one may lose to the key, neither may deadlock.
    raised = [e for e in await _write_at_once(sessions, a, a, "new") if e is not None]
    assert len(raised) < 2 and all(
        isinstance(e, IntegrityError) and "deadlock" not in str(e).lower() for e in raised
    ), raised
    for round_ in ("changed", "again"):
        assert await _write_at_once(sessions, a, a, round_) == [None, None]
