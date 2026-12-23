"""Two repositories in one store keep their full-text rows apart .

A page id is ``<type>:<path>``, so every repository with a README holds the
same one.
"""

from __future__ import annotations

import logging

import pytest
from sqlalchemy import text

from repowise.core.persistence import database, search
from repowise.core.persistence.crud.page_rekey import rekey_repo_level_pages
from repowise.core.persistence.database import (
    create_engine,
    create_session_factory,
    get_session,
    init_db,
)
from repowise.core.persistence.search import PAGE_FTS_COLUMNS, FullTextSearch
from tests.shared_pages import add_page, key_pages_by_repository

_README = "file_page:README.md"
_BODY = {
    "a": "The alpha service reconciles invoices against the ledger every night.",
    "b": "The beta gateway routes invoices to regional printers on demand.",
}
_DDL_065 = (
    "CREATE VIRTUAL TABLE page_fts USING fts5("
    "page_id UNINDEXED, title, content, summary, target_path, vocabulary, digest)"
)


async def _execute(engine, sql: str, **params) -> None:
    async with engine.begin() as conn:
        await conn.execute(text(sql), params)


async def _rows(engine) -> list[tuple[str, str, str]]:
    async with engine.connect() as conn:
        found = await conn.execute(
            text("SELECT repository_id, page_id, content FROM page_fts ORDER BY repository_id")
        )
        return [tuple(r) for r in found]


async def _write(engine, repository_id: str, content: str) -> None:
    await FullTextSearch(engine, repository_id=repository_id).index_many(
        [(_README, "README", content, "", "README.md", "")]
    )


@pytest.fixture
async def store(tmp_path):
    """Repositories ``a`` and ``b``, each with its own README page and index row."""
    engine = create_engine(f"sqlite+aiosqlite:///{(tmp_path / 'shared.db').as_posix()}")
    await init_db(engine)
    await key_pages_by_repository(engine)
    for repo_id, body in _BODY.items():
        await _execute(
            engine,
            "INSERT INTO repositories (id, name, url, local_path, default_branch, settings_json, "
            "created_at, updated_at) VALUES (:id, :id, '', :id, 'main', '{}', '2026-01-01', "
            "'2026-01-01')",
            id=repo_id,
        )
        await add_page(engine, repo_id, "README.md", content=body)
        await _write(engine, repo_id, body)
    yield engine
    await engine.dispose()


async def test_each_repository_finds_only_its_own_text(store):
    for repo_id, word, other in (("a", "ledger", "printers"), ("b", "printers", "ledger")):
        fts = FullTextSearch(store, repository_id=repo_id)
        (hit,) = await fts.search(word)
        assert (hit.page_id, hit.repository_id) == (_README, repo_id)
        assert await fts.search(other) == []
        assert await fts.list_indexed_ids() == {_README}


async def test_a_search_across_the_store_gives_each_hit_its_own_snippet(store):
    hits = await FullTextSearch(store).search("invoices")

    assert {h.repository_id: h.snippet for h in hits} == _BODY
    assert [h.page_id for h in hits] == [_README, _README]


async def test_updating_a_page_leaves_the_other_repositorys_row(store):
    fresh = "The alpha service now archives receipts instead of reconciling anything."
    await _write(store, "a", fresh)

    assert await _rows(store) == [("a", _README, fresh), ("b", _README, _BODY["b"])]


async def test_the_stored_vocabulary_comes_from_the_same_repository(store):
    await _execute(
        store,
        "UPDATE wiki_pages SET metadata_json = :meta WHERE repository_id = 'b'",
        meta='{"file_vocabulary": "zephyrine"}',
    )
    for repo_id, body in _BODY.items():
        await _write(store, repo_id, body)

    assert [h.repository_id for h in await FullTextSearch(store).search("zephyrine")] == ["b"]


async def test_deleting_a_page_leaves_the_other_repositorys_row(store):
    await FullTextSearch(store, repository_id="a").delete_many([_README])

    assert await _rows(store) == [("b", _README, _BODY["b"])]


async def test_an_orphan_is_judged_within_its_repository(store):
    await _execute(store, "DELETE FROM wiki_pages WHERE repository_id = 'a'")

    assert await FullTextSearch(store).prune_orphans() == 1
    assert await _rows(store) == [("b", _README, _BODY["b"])]


async def test_term_counts_are_not_shared_between_repositories(store):
    unbound = FullTextSearch(store)
    a, b = unbound.for_repository("a"), unbound.for_repository("b")

    assert len(await a.search("ledger")) == 1
    async with store.connect() as conn:
        assert await b._document_frequency(conn, "ledger", "b") == 0
        assert await a._document_frequency(conn, "ledger", "a") == 1
        assert await unbound._document_frequency(conn, "") == 2


@pytest.mark.parametrize(
    "call",
    [
        lambda fts: fts.index(_README, "README", "body", summary="", target_path="README.md"),
        lambda fts: fts.index_many([]),
        lambda fts: fts.delete(_README),
        lambda fts: fts.delete_many([]),
        lambda fts: fts.list_indexed_ids(),
    ],
)
async def test_writes_deletes_and_listings_need_a_repository(store, call):
    before = await _rows(store)
    with pytest.raises(ValueError, match="needs a repository"):
        await call(FullTextSearch(store))
    assert await _rows(store) == before


async def _downgrade(engine) -> None:
    """The store 0.65 leaves behind: one row for the id both repositories hold, stamped."""
    await _execute(engine, "DROP TABLE page_fts")
    await _execute(engine, _DDL_065)
    await _execute(
        engine,
        "INSERT INTO page_fts(page_id, title, content) VALUES (:id, 'README', :body)",
        id=_README,
        body=_BODY["b"],
    )
    with pytest.MonkeyPatch.context() as old:
        old.setattr(search, "PAGE_FTS_DDL", _DDL_065)
        database._model_signature.cache_clear()
        async with engine.begin() as conn:
            _, cookie = await database._sqlite_stamp_state(conn)
            await database._write_stamp(conn, database.schema_stamp(cookie))
    database._model_signature.cache_clear()


async def test_a_065_index_is_rebuilt_once_with_every_repositorys_pages(store, caplog):
    await _downgrade(store)

    with caplog.at_level(logging.INFO, logger=search.__name__):
        await init_db(store)
        assert await search.page_fts_state(store) is search.PageFtsState.PRESENT
        await init_db(store)
        await FullTextSearch(store).ensure_index()

    assert await _rows(store) == [("a", _README, _BODY["a"]), ("b", _README, _BODY["b"])]
    assert sum("Rebuilding page_fts" in r.getMessage() for r in caplog.records) == 1


async def test_an_interrupted_rebuild_keeps_the_old_index_and_runs_again(store, monkeypatch):
    await _downgrade(store)

    with monkeypatch.context() as broken:
        broken.setattr(search, "_PAGE_FTS_INTO", "INSERT INTO gone ")
        await init_db(store)
    async with store.connect() as conn:
        columns = await search._page_fts_columns(conn)
        kept = await conn.scalar(text("SELECT count(*) FROM page_fts"))
    assert ("repository_id" in columns, kept) == (False, 1)

    await init_db(store)
    async with store.connect() as conn:
        assert await search._page_fts_columns(conn) == list(PAGE_FTS_COLUMNS)
    assert len(await _rows(store)) == 2


@pytest.mark.parametrize("old_shape", [False, True])
async def test_renaming_a_repository_moves_only_its_own_overview(store, old_shape):
    for repo_id in _BODY:
        await add_page(
            store,
            repo_id,
            "same",
            id="repo_overview:same",
            page_type="repo_overview",
            content=_BODY[repo_id],
        )
        await FullTextSearch(store, repository_id=repo_id).index(
            "repo_overview:same", "Overview", _BODY[repo_id], summary="", target_path="same"
        )
    if old_shape:
        await _downgrade(store)

    async with get_session(create_session_factory(store)) as session:
        await rekey_repo_level_pages(session, repository_id="a", old_name="same", new_name="new")
    await init_db(store)

    assert await FullTextSearch(store, repository_id="a").list_indexed_ids() == {
        _README,
        "repo_overview:new",
    }
    assert await FullTextSearch(store, repository_id="b").list_indexed_ids() == {
        _README,
        "repo_overview:same",
    }
