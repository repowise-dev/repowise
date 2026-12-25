"""Moving an existing store to the page key ``(repository_id, id)``.

The old stores here come from the Alembic chain at 0167, so nothing in them
depends on the current models.
"""

from __future__ import annotations

import asyncio
import shutil
import sqlite3
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from repowise.core.persistence import database
from repowise.core.persistence.database import create_engine, init_db
from repowise.core.persistence.page_key import PageKeyError, rekey_pages
from tests.unit.persistence.test_wiki_pages_content_hash_migration import _alembic_config

BEFORE, REVISION = "0167", "0168"
NEW_KEY, OLD_KEY = ["repository_id", "id"], ["id"]
TABLES = ("repositories", "wiki_pages", "wiki_page_versions")


def _add_repository(db: sqlite3.Connection, repo: str) -> None:
    db.execute(
        "INSERT INTO repositories (id, name, local_path) VALUES (?, ?, ?)", (repo, repo, f"/{repo}")
    )


def _add_page(db: sqlite3.Connection, repo: str, page_id: str, **columns: object) -> None:
    page_type, _, target = page_id.partition(":")
    row = {
        "id": page_id,
        "repository_id": repo,
        "page_type": page_type,
        "title": target,
        "content": f"{repo} text of {target}",
        "target_path": target,
        "source_hash": "hash",
        "model_name": "m",
        "provider_name": "p",
        "created_at": "2026-01-01",
        "updated_at": "2026-01-01",
        **columns,
    }
    marks = ", ".join("?" * len(row))
    db.execute(f"INSERT INTO wiki_pages ({', '.join(row)}) VALUES ({marks})", [*row.values()])


def _add_version(db: sqlite3.Connection, version_id: str, repo: str, page_id: str) -> None:
    db.execute(
        "INSERT INTO wiki_page_versions (id, page_id, repository_id, version, page_type, title, "
        "content, source_hash, model_name, provider_name) "
        "VALUES (?, ?, ?, 1, 'file_page', 't', 'earlier text', 'h', 'm', 'p')",
        (version_id, page_id, repo),
    )


@pytest.fixture(scope="module")
def templates(tmp_path_factory: pytest.TempPathFactory) -> SimpleNamespace:
    """One store with a single repository, and one that two repositories share."""
    single = tmp_path_factory.mktemp("page_key") / "single.db"
    command.upgrade(_alembic_config(single), BEFORE)
    with sqlite3.connect(single) as db:
        # What a migration can add and the models do not know.
        db.execute("ALTER TABLE wiki_pages ADD COLUMN embedding VECTOR(3)")
        db.execute("CREATE INDEX idx_only_a_migration_knows ON wiki_pages (title) WHERE pinned")
        _add_repository(db, "a")
        _add_page(
            db, "a", "file_page:x.py", human_notes="keep me", pinned=1, version=2, embedding="[1]"
        )
        _add_page(db, "a", "document_section:README.md#usage", parent_page_id="file_page:x.py")
        _add_version(db, "v1", "a", "file_page:x.py")
    db.close()
    shared = single.with_name("shared.db")
    shutil.copy(single, shared)
    with sqlite3.connect(shared) as db:
        _add_repository(db, "b")
        _add_page(db, "b", "file_page:y.py")
        _add_version(db, "v2", "b", "file_page:y.py")
        _add_version(db, "stray", "b", "file_page:x.py")
    db.close()
    return SimpleNamespace(single=single, shared=shared)


@pytest.fixture
def store(templates: SimpleNamespace, tmp_path: Path) -> Path:
    return Path(shutil.copy(templates.shared, tmp_path / "wiki.db"))


def _rows(path: Path) -> dict[str, list[dict]]:
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        return {t: [dict(r) for r in db.execute(f"SELECT * FROM {t} ORDER BY id")] for t in TABLES}
    finally:
        db.close()


def _shape(path: Path) -> dict[str, object]:
    """The keys, foreign keys and model indexes of the page tables."""
    db = sqlite3.connect(path)
    try:
        shape: dict[str, object] = {}
        for table in TABLES[1:]:
            info = db.execute(f"PRAGMA table_info({table})").fetchall()
            shape[f"{table} key"] = [r[1] for r in sorted(info, key=lambda r: r[5]) if r[5]]
            shape[f"{table} references"] = sorted(
                r[2:7] for r in db.execute(f"PRAGMA foreign_key_list({table})")
            )
            shape[f"{table} indexes"] = {
                r[1]: [c[2] for c in db.execute(f"PRAGMA index_info({r[1]})")]
                for r in db.execute(f"PRAGMA index_list({table})")
                if r[1].startswith("ix_")
            }
        return shape
    finally:
        db.close()


def _key(path: Path) -> object:
    return _shape(path)["wiki_pages key"]


async def _init(path: Path, before_statement=None, **options: object) -> None:
    engine = create_engine(f"sqlite:///{path.as_posix()}", **options)
    if before_statement is not None:

        @event.listens_for(engine.sync_engine, "before_cursor_execute")
        def _(conn, cursor, statement, *rest) -> None:
            before_statement(statement)

    try:
        await init_db(engine)
    finally:
        await engine.dispose()


def _upgrade(path: Path, route: str) -> None:
    if route == "alembic":
        command.upgrade(_alembic_config(path), REVISION)
    else:
        asyncio.run(_init(path))


@pytest.mark.parametrize("route", ["init_db", "alembic", "init_db then alembic"])
def test_upgrade_keeps_the_rows_and_what_only_a_migration_added(store: Path, route: str) -> None:
    before = _rows(store)

    for step in route.split(" then "):
        _upgrade(store, step)

    after = _rows(store)
    assert _key(store) == NEW_KEY
    # The one row the key cannot hold: b's version of a page only a has.
    kept = [v for v in before["wiki_page_versions"] if v["id"] != "stray"]
    assert after["wiki_page_versions"] == kept
    for old in before["wiki_pages"]:
        if old["page_type"] == "document_section":
            old["source_hash"] = ""  # shared store: read these documents again
    assert after["wiki_pages"] == before["wiki_pages"]
    with sqlite3.connect(store) as db:
        _add_page(db, "b", "file_page:x.py")  # defaults a migration set still apply
        index = "SELECT sql FROM sqlite_master WHERE name = 'idx_only_a_migration_knows'"
        assert "WHERE pinned" in db.execute(index).fetchone()[0]
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    db.close()


def test_an_upgraded_store_has_the_keys_of_a_new_one(store: Path, tmp_path: Path) -> None:
    fresh = tmp_path / "fresh.db"
    asyncio.run(_init(fresh))
    asyncio.run(_init(store))

    assert _shape(store) == _shape(fresh)


def test_a_store_with_one_repository_reads_nothing_again(
    templates: SimpleNamespace, tmp_path: Path
) -> None:
    path = Path(shutil.copy(templates.single, tmp_path / "wiki.db"))
    before = _rows(path)

    asyncio.run(_init(path))

    assert _key(path) == NEW_KEY
    assert [p["source_hash"] for p in _rows(path)["wiki_pages"]] == [
        p["source_hash"] for p in before["wiki_pages"]
    ]


class _Interrupted(Exception):
    pass


@pytest.mark.parametrize("foreign_keys", ["ON", "OFF"])
def test_a_failure_at_any_statement_changes_nothing(store: Path, foreign_keys: str) -> None:
    """Both states of the switch: Alembic's connection leaves it off, ``init_db`` turns it off."""
    engine = sa.create_engine(f"sqlite:///{store.as_posix()}")
    seen = stop = 0

    @event.listens_for(engine, "connect")
    def _(raw, record) -> None:
        raw.execute(f"PRAGMA foreign_keys = {foreign_keys}")

    @event.listens_for(engine, "before_cursor_execute")
    def _(conn, cursor, statement, *rest) -> None:
        nonlocal seen
        if seen or statement == "BEGIN IMMEDIATE":
            seen += 1
            if seen == stop:
                raise _Interrupted

    before = _rows(store)
    while True:
        seen, stop = 0, stop + 1
        try:
            with engine.begin() as conn:
                assert rekey_pages(conn)
            break
        except _Interrupted:
            assert _rows(store) == before, stop
            assert _key(store) == OLD_KEY, stop
    engine.dispose()

    assert stop > 15
    assert _key(store) == NEW_KEY
    assert {v["id"] for v in _rows(store)["wiki_page_versions"]} == {"v1", "v2"}


def test_a_killed_process_leaves_the_old_store(store: Path) -> None:
    script = textwrap.dedent(
        """
        import asyncio, os, sys
        from sqlalchemy import event
        from repowise.core.persistence.database import create_engine, init_db

        engine = create_engine("sqlite:///" + sys.argv[1])

        @event.listens_for(engine.sync_engine, "before_cursor_execute")
        def die(conn, cursor, statement, *rest):
            if statement.startswith("ALTER TABLE _new_wiki_page_versions"):
                os._exit(9)

        asyncio.run(init_db(engine))
        """
    )
    died = subprocess.run([sys.executable, "-c", script, store.as_posix()], check=False)

    assert died.returncode == 9
    assert _key(store) == OLD_KEY
    assert len(_rows(store)["wiki_page_versions"]) == 3
    asyncio.run(_init(store))
    assert _key(store) == NEW_KEY


def test_openers_at_the_same_time_all_succeed(store: Path) -> None:
    moves: list[str] = []

    async def openers() -> None:
        await asyncio.gather(
            *(
                _init(
                    store, lambda s: moves.append(s) if s.startswith("DROP TABLE wiki_") else None
                )
                for _ in range(3)
            )
        )

    asyncio.run(openers())

    assert _key(store) == NEW_KEY
    assert sorted(moves) == ["DROP TABLE wiki_page_versions", "DROP TABLE wiki_pages"]


def test_a_reader_keeps_its_snapshot(store: Path) -> None:
    with sqlite3.connect(store) as db:
        db.execute("PRAGMA journal_mode=WAL")
    db.close()
    reader = sqlite3.connect(store, isolation_level=None)
    try:
        reader.execute("BEGIN")
        count = "SELECT count(*) FROM wiki_page_versions"
        assert reader.execute(count).fetchone() == (3,)

        asyncio.run(_init(store))

        assert reader.execute(count).fetchone() == (3,)
        reader.execute("COMMIT")
        assert reader.execute(count).fetchone() == (2,)
    finally:
        reader.close()


def test_a_locked_store_raises_and_stays_as_it_was(store: Path) -> None:
    writer = sqlite3.connect(store, isolation_level=None)
    try:
        writer.execute("BEGIN IMMEDIATE")
        with pytest.raises(DBAPIError, match="locked"):
            asyncio.run(_init(store, busy_timeout_ms=50))
        writer.execute("ROLLBACK")
    finally:
        writer.close()
    assert _key(store) == OLD_KEY


async def test_foreign_keys_are_enforced_after_the_move(store: Path) -> None:
    """On the pooled connection of an in-memory store too, which stays open."""
    engine = create_engine("sqlite:///:memory:")
    try:
        async with engine.connect() as conn:
            source = sqlite3.connect(store)
            raw = await conn.get_raw_connection()
            script = "\n".join(source.iterdump())
            source.close()
            await raw.driver_connection.execute("PRAGMA foreign_keys = OFF")
            await raw.driver_connection.executescript(script)
            await raw.driver_connection.execute("PRAGMA foreign_keys = ON")
        await init_db(engine)
        with pytest.raises(IntegrityError):
            async with engine.begin() as conn:
                await conn.execute(text("DELETE FROM wiki_pages WHERE id = 'file_page:x.py'"))
    finally:
        await engine.dispose()


def test_a_page_whose_repository_is_gone_does_not_stop_the_move(store: Path) -> None:
    with sqlite3.connect(store) as db:
        _add_page(db, "gone", "file_page:orphan.py")
    db.close()

    asyncio.run(_init(store))

    assert "file_page:orphan.py" in {p["id"] for p in _rows(store)["wiki_pages"]}


def test_the_store_stamp_covers_the_primary_key() -> None:
    """Without it, a store stamped by the last release is never opened for the move."""
    assert "wiki_pages|['repository_id', 'id']|" in database._model_signature()


def test_downgrade_restores_the_key(store: Path) -> None:
    config = _alembic_config(store)
    command.upgrade(config, REVISION)
    upgraded = _rows(store)

    command.downgrade(config, BEFORE)

    assert _key(store) == OLD_KEY
    assert _rows(store) == upgraded


def test_downgrade_refuses_when_two_repositories_share_a_page_id(store: Path) -> None:
    config = _alembic_config(store)
    command.upgrade(config, REVISION)
    with sqlite3.connect(store) as db:
        _add_page(db, "b", "file_page:x.py")
    db.close()

    with pytest.raises(
        PageKeyError, match=r"more than one repository has the page 'file_page:x\.py'"
    ):
        command.downgrade(config, BEFORE)

    assert _key(store) == NEW_KEY
