"""``doctor --repair`` leaves another repository's entries alone in a shared store.

Page ids carry no repository, so in one store holding several repositories a
file at the same path in two of them is one row, owned by whichever wrote it,
and the full-text index holds every repository's pages. Doctor reported both
as this repository's orphans and ``--repair`` deleted them (#6748). A real
orphan, an entry with no row in any repository, is still deleted.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from repowise.cli.commands.doctor_cmd import repo_checks

BODY = (
    "## Overview\n\n"
    "Resolves each import against the package manifest before descending, so "
    "a symlinked workspace member is visited once rather than once per alias "
    "that reaches it. Cycles break on the real path, never the alias.\n"
)
OWN = "file_page:own.py"  # this repository's page
OTHER = "file_page:other.py"  # the other repository's page, in the shared FTS
SHARED = "file_page:scripts/smoke.mjs"  # both have the file; the other owns the row
GONE = "file_page:gone.py"  # no row in any repository: a real orphan


async def _build_store(tmp_path: Path) -> Path:
    import git as gitpython

    from repowise.core.persistence import (
        FullTextSearch,
        create_engine,
        create_session_factory,
        get_session,
    )
    from repowise.core.persistence.crud import upsert_page, upsert_repository
    from repowise.core.persistence.database import init_db
    from repowise.core.persistence.vector_store import NumpyVectorStore
    from repowise.core.providers.embedding.base import MockEmbedder

    repo_path = (tmp_path / "alpha").resolve()
    repo_path.mkdir()
    gitpython.Repo.init(repo_path)
    repowise_dir = repo_path / ".repowise"
    repowise_dir.mkdir()

    engine = create_engine(f"sqlite+aiosqlite:///{repowise_dir / 'wiki.db'}")
    await init_db(engine)
    sf = create_session_factory(engine)
    async with get_session(sf) as session:
        alpha = await upsert_repository(
            session, name="alpha", local_path=str(repo_path), url="https://example.test/alpha"
        )
        beta = await upsert_repository(
            session,
            name="beta",
            local_path=str((tmp_path / "beta").resolve()),
            url="https://example.test/beta",
        )
        for page_id, owner in ((OWN, alpha.id), (OTHER, beta.id), (SHARED, beta.id)):
            path = page_id.split(":", 1)[1]
            await upsert_page(
                session,
                page_id=page_id,
                repository_id=owner,
                page_type="file_page",
                title=f"File: {path}",
                content=BODY,
                summary="",
                target_path=path,
                source_hash="",
                model_name="mock",
                provider_name="mock",
            )
        await session.commit()

    fts = FullTextSearch(engine)
    await fts.ensure_index()
    for page_id, owner in ((OWN, alpha), (GONE, alpha), (OTHER, beta), (SHARED, beta)):
        path = page_id.split(":", 1)[1]
        await fts.for_repository(owner.id).index(
            page_id, f"File: {path}", BODY, summary="", target_path=path
        )
    # alpha's own vector store: its own page, its version of the shared file,
    # and a leftover with no row anywhere.
    store = NumpyVectorStore(repowise_dir / "vectors", embedder=MockEmbedder())
    for page_id in (OWN, SHARED, GONE):
        await store.embed_and_upsert(page_id, BODY, {"title": page_id})
    await store.close()
    await engine.dispose()
    return repo_path


async def _entries(repo_path: Path) -> tuple[set[str], set[str]]:
    from sqlalchemy import text

    from repowise.core.persistence import create_engine
    from repowise.core.persistence.vector_store import NumpyVectorStore
    from repowise.core.providers.embedding.base import MockEmbedder

    repowise_dir = repo_path / ".repowise"
    engine = create_engine(f"sqlite+aiosqlite:///{repowise_dir / 'wiki.db'}")
    async with engine.connect() as conn:
        fts_ids = set((await conn.execute(text("SELECT page_id FROM page_fts"))).scalars())
    await engine.dispose()
    store = NumpyVectorStore(repowise_dir / "vectors", embedder=MockEmbedder())
    await store.open()
    vector_ids = await store.list_page_ids()
    await store.close()
    return fts_ids, vector_ids


def _rows(repo_path: Path, repair: bool = False) -> dict[str, tuple[bool, str]]:
    _all_ok, checks = repo_checks._run_repo_checks(repo_path, repair=repair)
    return {c.name: (c.ok, c.detail) for c in checks}


def test_repair_keeps_entries_another_repository_owns(tmp_path: Path) -> None:
    repo_path = asyncio.run(_build_store(tmp_path))
    shared_note = "1 page id(s) shared with another repository in this store, left in place"

    rows = _rows(repo_path)
    assert rows["SQL ↔ FTS Index"] == (False, "0 missing, 1 orphaned")
    assert rows["SQL ↔ Vector Store"] == (False, f"0 missing, 1 orphaned · {shared_note}")

    _rows(repo_path, repair=True)
    fts_ids, vector_ids = asyncio.run(_entries(repo_path))
    assert fts_ids == {OWN, OTHER, SHARED}
    assert vector_ids == {OWN, SHARED}

    rows = _rows(repo_path)
    assert rows["SQL ↔ FTS Index"] == (True, "in sync")
    assert rows["SQL ↔ Vector Store"] == (True, f"in sync · {shared_note}")
