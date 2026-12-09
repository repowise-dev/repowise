"""Regression tests for GitHub issue #6748: repository-scoped page identity.

Two repositories sharing a database (``REPOWISE_DB_URL``) must never collide on
``wiki_pages``, ``wiki_page_versions``, ``page_fts``, schema upgrades, or
``repowise doctor`` checks when both hold files at identical relative paths.
"""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import MultipleResultsFound
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from repowise.core.persistence.crud import (
    get_page,
    get_page_versions,
    list_page_summaries,
    rekey_repo_level_pages,
    set_page_pinned,
    upsert_page,
    upsert_pages_from_generated,
)
from repowise.core.persistence.crud.pages import PageListing
from repowise.core.persistence.database import init_db
from repowise.core.persistence.models import Page
from repowise.core.persistence.search import PAGE_FTS_COLUMNS, FullTextSearch
from repowise.core.persistence.vector_store import PgVectorStore
from repowise.core.providers.embedding.base import MockEmbedder
from tests.unit.persistence.helpers import insert_repo

_REPO_ROOT = Path(__file__).resolve().parents[3]
_ALEMBIC_DIR = _REPO_ROOT / "packages" / "core" / "alembic"


def _alembic_config(db_path: Path) -> Config:
    # Construct without alembic.ini so env.py does not invoke fileConfig() and
    # disable existing loggers for subsequent caplog tests on the same worker.
    cfg = Config()
    cfg.set_main_option("script_location", str(_ALEMBIC_DIR))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")
    return cfg


def _generated(page_id: str, target_path: str, prose: str) -> SimpleNamespace:
    return SimpleNamespace(
        page_id=page_id,
        page_type="file_page",
        title=f"File: {target_path}",
        content=f"## Overview\n\n{prose} Reconciles release metadata across packages.\n",
        summary=f"Summary for {prose}",
        digest="",
        target_path=target_path,
        source_hash=f"src-{prose}",
        content_hash=f"cnt-{prose}",
        model_name="mock",
        provider_name="mock",
        input_tokens=1,
        output_tokens=1,
        cached_tokens=0,
        generation_level=2,
        confidence=0.9,
        freshness_status="fresh",
        metadata={"file_vocabulary": prose},
        parent_page_id=None,
        display_order=0,
        section_number=None,
        structural_key=None,
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
    )


async def test_colliding_page_ids_and_versions_stay_isolated_per_repository(
    async_engine, async_session
):
    repo_a = await insert_repo(async_session, name="repo-a", local_path="/tmp/repo-a")
    repo_b = await insert_repo(async_session, name="repo-b", local_path="/tmp/repo-b")
    await async_session.commit()

    page_id = "file_page:scripts/check-eol.mjs"
    await upsert_page(
        async_session,
        page_id=page_id,
        repository_id=repo_a.id,
        page_type="file_page",
        title="File: scripts/check-eol.mjs",
        content="Alpha v1 EOL checker",
        summary="Alpha v1 summary",
        target_path="scripts/check-eol.mjs",
        source_hash="a1",
        model_name="mock",
        provider_name="mock",
    )
    await upsert_page(
        async_session,
        page_id=page_id,
        repository_id=repo_a.id,
        page_type="file_page",
        title="File: scripts/check-eol.mjs",
        content="Alpha v2 EOL checker",
        summary="Alpha v2 summary",
        target_path="scripts/check-eol.mjs",
        source_hash="a2",
        model_name="mock",
        provider_name="mock",
    )
    await upsert_page(
        async_session,
        page_id=page_id,
        repository_id=repo_b.id,
        page_type="file_page",
        title="File: scripts/check-eol.mjs",
        content="Beta v1 EOL checker",
        summary="Beta v1 summary",
        target_path="scripts/check-eol.mjs",
        source_hash="b1",
        model_name="mock",
        provider_name="mock",
    )
    await async_session.commit()

    got_a = await get_page(async_session, page_id, repository_id=repo_a.id)
    got_b = await get_page(async_session, page_id, repository_id=repo_b.id)
    assert got_a is not None and got_a.content == "Alpha v2 EOL checker"
    assert got_a.version == 2
    assert got_b is not None and got_b.content == "Beta v1 EOL checker"
    assert got_b.version == 1

    versions_a = await get_page_versions(async_session, page_id, repository_id=repo_a.id)
    versions_b = await get_page_versions(async_session, page_id, repository_id=repo_b.id)
    assert [v.content for v in versions_a] == ["Alpha v1 EOL checker"]
    assert versions_b == []

    # Unqualified lookup when colliding rows exist refuses to pick one silently.
    with pytest.raises(MultipleResultsFound):
        await get_page(async_session, page_id)

    await set_page_pinned(async_session, page_id, True, repository_id=repo_b.id)
    await async_session.commit()
    got_a_after = await get_page(async_session, page_id, repository_id=repo_a.id)
    got_b_after = await get_page(async_session, page_id, repository_id=repo_b.id)
    assert got_a_after is not None and got_a_after.pinned is False
    assert got_b_after is not None and got_b_after.pinned is True


async def test_batch_upsert_and_summaries_isolate_colliding_page_ids(async_engine, async_session):
    repo_a = await insert_repo(async_session, name="repo-a", local_path="/tmp/batch-a")
    repo_b = await insert_repo(async_session, name="repo-b", local_path="/tmp/batch-b")
    await async_session.commit()

    page_id = "file_page:scripts/smoke.mjs"
    await upsert_pages_from_generated(
        async_session, [_generated(page_id, "scripts/smoke.mjs", "alphaToken")], repo_a.id
    )
    await upsert_pages_from_generated(
        async_session, [_generated(page_id, "scripts/smoke.mjs", "betaToken")], repo_b.id
    )
    await async_session.commit()

    summaries_a = await list_page_summaries(async_session, repo_a.id, PageListing())
    summaries_b = await list_page_summaries(async_session, repo_b.id, PageListing())
    assert len(summaries_a) == 1
    assert summaries_a[0].repository_id == repo_a.id
    assert summaries_a[0].source_hash == "src-alphaToken"
    assert len(summaries_b) == 1
    assert summaries_b[0].repository_id == repo_b.id
    assert summaries_b[0].source_hash == "src-betaToken"

    page_a = await get_page(async_session, page_id, repository_id=repo_a.id)
    page_b = await get_page(async_session, page_id, repository_id=repo_b.id)
    assert page_a is not None and "alphaToken" in page_a.content
    assert page_b is not None and "betaToken" in page_b.content


async def test_fts5_scopes_colliding_page_ids_and_backfills_on_schema_upgrade(
    async_engine, async_session
):
    repo_a = await insert_repo(async_session, name="repo-a", local_path="/tmp/fts-a")
    repo_b = await insert_repo(async_session, name="repo-b", local_path="/tmp/fts-b")
    await async_session.commit()

    page_id = "file_page:scripts/smoke.mjs"
    await upsert_pages_from_generated(
        async_session, [_generated(page_id, "scripts/smoke.mjs", "alphaTokenOnly")], repo_a.id
    )
    await upsert_pages_from_generated(
        async_session, [_generated(page_id, "scripts/smoke.mjs", "betaTokenOnly")], repo_b.id
    )
    await async_session.commit()

    fts_a = FullTextSearch(async_engine, repository_id=repo_a.id)
    fts_b = FullTextSearch(async_engine, repository_id=repo_b.id)
    await fts_a.ensure_index()

    body_a = "## Overview\n\nAlpha repository smoke harness checking alphaUniqueTerm endpoints."
    body_b = "## Overview\n\nBeta repository smoke harness checking betaUniqueTerm endpoints."
    await fts_a.index(
        page_id, "Alpha smoke", body_a, summary="Alpha", target_path="scripts/smoke.mjs"
    )
    await fts_b.index(
        page_id, "Beta smoke", body_b, summary="Beta", target_path="scripts/smoke.mjs"
    )

    assert await fts_a.list_indexed_ids() == {page_id}
    assert await fts_b.list_indexed_ids() == {page_id}
    assert [r.title for r in await fts_a.search("alphaUniqueTerm")] == ["Alpha smoke"]
    assert await fts_a.search("betaUniqueTerm") == []
    assert [r.page_id for r in await fts_a.search("alphaTokenOnly")] == [page_id]
    assert await fts_a.search("betaTokenOnly") == []
    assert [r.title for r in await fts_b.search("betaUniqueTerm")] == ["Beta smoke"]
    assert await fts_b.search("alphaUniqueTerm") == []

    # Deleting from repo A leaves repo B's FTS entry intact.
    await fts_a.delete_many([page_id])
    assert await fts_a.list_indexed_ids() == set()
    assert await fts_b.list_indexed_ids() == {page_id}
    assert [r.title for r in await fts_b.search("betaUniqueTerm")] == ["Beta smoke"]

    # Downgrade FTS table to pre-repository_id shape and verify ensure_index refills both.
    await fts_a.index(
        page_id, "Alpha smoke", body_a, summary="Alpha", target_path="scripts/smoke.mjs"
    )
    async with async_engine.begin() as conn:
        await conn.execute(text("DROP TABLE page_fts"))
        await conn.execute(
            text(
                "CREATE VIRTUAL TABLE page_fts "
                "USING fts5(page_id UNINDEXED, title, content, summary, target_path, vocabulary, digest)"
            )
        )
    await FullTextSearch(async_engine).ensure_index()
    async with async_engine.connect() as conn:
        cols = [r[1] for r in (await conn.execute(text("PRAGMA table_info(page_fts)"))).fetchall()]
        rows = (await conn.execute(text("SELECT repository_id, page_id FROM page_fts"))).fetchall()
    assert cols == list(PAGE_FTS_COLUMNS)
    assert {(r[0], r[1]) for r in rows} == {(repo_a.id, page_id), (repo_b.id, page_id)}


def test_alembic_0157_upgrade_and_downgrade(tmp_path: Path):
    db_path = tmp_path / "alembic_0157.db"
    cfg = _alembic_config(db_path)
    command.upgrade(cfg, "0156")

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO repositories (id, name, local_path, default_branch, settings_json, "
            "created_at, updated_at) VALUES (?, ?, ?, 'main', '{}', '2026-01-01', '2026-01-01')",
            ("r1", "repo1", "/tmp/r1"),
        )
        conn.execute(
            "INSERT INTO repositories (id, name, local_path, default_branch, settings_json, "
            "created_at, updated_at) VALUES (?, ?, ?, 'main', '{}', '2026-01-01', '2026-01-01')",
            ("r2", "repo2", "/tmp/r2"),
        )
        conn.execute(
            "INSERT INTO wiki_pages (id, repository_id, page_type, title, content, summary, "
            "digest, target_path, source_hash, content_hash, model_name, provider_name, "
            "input_tokens, output_tokens, cached_tokens, generation_level, version, confidence, "
            "freshness_status, metadata_json, display_order, created_at, updated_at, pinned) "
            "VALUES ('file_page:a.py', 'r1', 'file_page', 'a.py', 'body1', '', '', 'a.py', "
            "'s1', '', 'm', 'p', 0, 0, 0, 2, 2, 0.9, 'fresh', '{}', 0, '2026-01-01', "
            "'2026-01-01', 0)"
        )
        conn.execute(
            "INSERT INTO wiki_page_versions (id, page_id, repository_id, version, page_type, "
            "title, content, source_hash, model_name, provider_name, input_tokens, output_tokens, "
            "confidence, archived_at) VALUES ('v1', 'file_page:a.py', 'r1', 1, 'file_page', "
            "'a.py', 'body0', 's0', 'm', 'p', 0, 0, 0.9, '2026-01-01')"
        )
        conn.commit()

    command.upgrade(cfg, "0157")

    with sqlite3.connect(db_path) as conn:
        pk_cols = [
            r[1]
            for r in sorted(
                (r for r in conn.execute("PRAGMA table_info(wiki_pages)") if r[5] > 0),
                key=lambda r: r[5],
            )
        ]
        assert pk_cols == ["repository_id", "id"]
        # Now r2 can insert the exact same page_id cleanly.
        conn.execute(
            "INSERT INTO wiki_pages (id, repository_id, page_type, title, content, summary, "
            "digest, target_path, source_hash, content_hash, model_name, provider_name, "
            "input_tokens, output_tokens, cached_tokens, generation_level, version, confidence, "
            "freshness_status, metadata_json, display_order, created_at, updated_at, pinned) "
            "VALUES ('file_page:a.py', 'r2', 'file_page', 'a.py', 'body2', '', '', 'a.py', "
            "'s2', '', 'm', 'p', 0, 0, 0, 2, 1, 0.9, 'fresh', '{}', 0, '2026-01-01', "
            "'2026-01-01', 0)"
        )
        conn.commit()

    with pytest.raises(RuntimeError, match="multiple repositories share at least one page id"):
        command.downgrade(cfg, "0156")

    with sqlite3.connect(db_path) as conn:
        conn.execute("DELETE FROM wiki_pages WHERE repository_id = 'r2'")
        conn.commit()

    command.downgrade(cfg, "0156")
    with sqlite3.connect(db_path) as conn:
        pk_cols = [r[1] for r in conn.execute("PRAGMA table_info(wiki_pages)") if r[5] > 0]
        assert pk_cols == ["id"]


async def test_runtime_reconciler_upgrades_legacy_sqlite_wiki_pages_pk(tmp_path: Path):
    db_path = tmp_path / "legacy_runtime.db"
    cfg = _alembic_config(db_path)
    await asyncio.to_thread(command.upgrade, cfg, "0156")

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO repositories (id, name, local_path, default_branch, settings_json, "
            "created_at, updated_at) VALUES (?, ?, ?, 'main', '{}', '2026-01-01', '2026-01-01')",
            ("r1", "repo1", "/tmp/r1"),
        )
        conn.execute(
            "INSERT INTO repositories (id, name, local_path, default_branch, settings_json, "
            "created_at, updated_at) VALUES (?, ?, ?, 'main', '{}', '2026-01-01', '2026-01-01')",
            ("r2", "repo2", "/tmp/r2"),
        )
        conn.execute(
            "INSERT INTO wiki_pages (id, repository_id, page_type, title, content, summary, "
            "digest, target_path, source_hash, content_hash, model_name, provider_name, "
            "input_tokens, output_tokens, cached_tokens, generation_level, version, confidence, "
            "freshness_status, metadata_json, display_order, created_at, updated_at, pinned) "
            "VALUES ('file_page:a.py', 'r1', 'file_page', 'a.py', 'r1 body', '', '', 'a.py', "
            "'s1', '', 'm', 'p', 0, 0, 0, 2, 1, 0.9, 'fresh', '{}', 0, '2026-01-01', "
            "'2026-01-01', 0)"
        )
        conn.commit()

    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    await init_db(engine)
    sf = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with sf() as session:
        await upsert_page(
            session,
            page_id="file_page:a.py",
            repository_id="r2",
            page_type="file_page",
            title="a.py",
            content="r2 body",
            target_path="a.py",
            source_hash="s2",
            model_name="m",
            provider_name="p",
        )
        await session.commit()
        p1 = await session.get(Page, ("r1", "file_page:a.py"))
        p2 = await session.get(Page, ("r2", "file_page:a.py"))
        assert p1 is not None and p1.content == "r1 body"
        assert p2 is not None and p2.content == "r2 body"
    await engine.dispose()


async def test_pgvector_store_scopes_queries_when_repository_id_given():
    executed: list[tuple[str, object]] = []

    class _FakeResult:
        def fetchall(self):
            return []

        def fetchone(self):
            return None

    class _FakeSession:
        async def execute(self, stmt, params=None):
            executed.append((str(stmt), params))
            return _FakeResult()

        async def commit(self):
            pass

    class _FakeFactory:
        def __call__(self):
            return self

        async def __aenter__(self):
            return _FakeSession()

        async def __aexit__(self, *args):
            return False

    store = PgVectorStore(_FakeFactory(), MockEmbedder(), repository_id="repo-x")
    await store.embed_and_upsert("file_page:a.py", "text", {})
    await store.embed_batch([("file_page:a.py", "text", {})])
    await store.upsert_vectors([("file_page:a.py", [0.1] * 8, {})])
    await store.search_by_vector([0.1] * 8, limit=5)
    await store.delete("file_page:a.py")
    await store.delete_many(["file_page:a.py"])
    await store.list_page_ids()
    await store.get_page_summary_by_path("a.py")
    await store.get_page_summaries_by_paths(["a.py"])

    assert len(executed) == 9
    for sql, params in executed:
        assert "repository_id = :rid" in sql
        if isinstance(params, list):
            assert all(item["rid"] == "repo-x" for item in params)
        else:
            assert params["rid"] == "repo-x"


async def test_rekey_repo_level_pages_scopes_to_repository(async_engine, async_session):
    repo_a = await insert_repo(async_session, name="app", local_path="/tmp/work/a/app")
    repo_b = await insert_repo(async_session, name="app", local_path="/tmp/work/b/app")
    await async_session.commit()

    old_overview = "repo_overview:app"
    for repo, prose in ((repo_a, "Repo A overview"), (repo_b, "Repo B overview")):
        await upsert_page(
            async_session,
            page_id=old_overview,
            repository_id=repo.id,
            page_type="repo_overview",
            title="app",
            content=f"{prose} v1",
            target_path="app",
            source_hash=f"h-{repo.id}-1",
            model_name="m",
            provider_name="p",
        )
        await upsert_page(
            async_session,
            page_id=old_overview,
            repository_id=repo.id,
            page_type="repo_overview",
            title="app",
            content=f"{prose} v2",
            target_path="app",
            source_hash=f"h-{repo.id}-2",
            model_name="m",
            provider_name="p",
        )
        await upsert_page(
            async_session,
            page_id="file_page:index.py",
            repository_id=repo.id,
            page_type="file_page",
            title="index.py",
            content=f"child for {repo.id}",
            target_path="index.py",
            source_hash=f"hc-{repo.id}",
            model_name="m",
            provider_name="p",
            parent_page_id=old_overview,
        )
    await async_session.commit()

    fts_a = FullTextSearch(async_engine, repository_id=repo_a.id)
    fts_b = FullTextSearch(async_engine, repository_id=repo_b.id)
    await fts_a.ensure_index()
    await fts_a.index(old_overview, "app", "Repo A overview", summary="Repo A", target_path="app")
    await fts_b.index(old_overview, "app", "Repo B overview", summary="Repo B", target_path="app")

    await rekey_repo_level_pages(
        async_session,
        repository_id=repo_a.id,
        old_name="app",
        new_name="app-renamed",
    )
    await async_session.commit()

    assert await get_page(async_session, old_overview, repository_id=repo_a.id) is None
    renamed_a = await get_page(async_session, "repo_overview:app-renamed", repository_id=repo_a.id)
    assert renamed_a is not None and renamed_a.target_path == "app-renamed"
    child_a = await get_page(async_session, "file_page:index.py", repository_id=repo_a.id)
    assert child_a is not None and child_a.parent_page_id == "repo_overview:app-renamed"
    versions_a = await get_page_versions(
        async_session, "repo_overview:app-renamed", repository_id=repo_a.id
    )
    assert len(versions_a) == 1

    # Repo B keeps its original id, versions, child edge, and FTS entry untouched.
    untouched_b = await get_page(async_session, old_overview, repository_id=repo_b.id)
    assert untouched_b is not None and untouched_b.target_path == "app"
    child_b = await get_page(async_session, "file_page:index.py", repository_id=repo_b.id)
    assert child_b is not None and child_b.parent_page_id == old_overview
    versions_b = await get_page_versions(async_session, old_overview, repository_id=repo_b.id)
    assert len(versions_b) == 1
    assert await fts_a.list_indexed_ids() == {"repo_overview:app-renamed"}
    assert await fts_b.list_indexed_ids() == {old_overview}
