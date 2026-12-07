"""The symbol upsert writes only the rows whose columns moved.

The analysis checkpoint hands every symbol back after health analysis set
``complexity_estimate``. A row that already holds what the symbol says is left
as stored; a changed one is rewritten with every column and a fresh
``updated_at``, the same values the ORM update wrote.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime

from sqlalchemy import select, update

from repowise.core.persistence.crud import batch_upsert_symbols
from repowise.core.persistence.models import WikiSymbol
from tests.unit.persistence.helpers import insert_repo

_OLD = datetime(2020, 1, 1)


@dataclass
class _Sym:
    name: str
    kind: str = "function"
    file_path: str = "src/a.py"
    qualified_name: str = ""
    signature: str = ""
    start_line: int = 1
    end_line: int = 5
    docstring: str | None = None
    visibility: str = "public"
    is_async: bool = False
    complexity_estimate: int = 0
    language: str = "python"
    parent_name: str | None = None

    @property
    def id(self) -> str:
        return f"{self.file_path}::{self.name}"


async def _rows(session, repo_id: str) -> dict[str, WikiSymbol]:
    rows = (
        (await session.execute(select(WikiSymbol).where(WikiSymbol.repository_id == repo_id)))
        .scalars()
        .all()
    )
    return {row.name: row for row in rows}


async def _age_every_row(session, repo_id: str) -> None:
    await session.execute(
        update(WikiSymbol).where(WikiSymbol.repository_id == repo_id).values(updated_at=_OLD)
    )
    session.expire_all()


async def test_a_changed_row_is_rewritten_and_an_unchanged_one_is_left(async_session):
    repo_id = (await insert_repo(async_session)).id
    foo, bar = _Sym("foo"), _Sym("bar")
    await batch_upsert_symbols(async_session, repo_id, [foo, bar])
    await _age_every_row(async_session, repo_id)
    ids = {name: row.id for name, row in (await _rows(async_session, repo_id)).items()}

    await batch_upsert_symbols(async_session, repo_id, [replace(foo, complexity_estimate=7), bar])
    async_session.expire_all()
    rows = await _rows(async_session, repo_id)

    assert rows["foo"].complexity_estimate == 7
    assert rows["foo"].updated_at.replace(tzinfo=None) > _OLD
    assert rows["bar"].complexity_estimate == 0
    assert rows["bar"].updated_at.replace(tzinfo=None) == _OLD
    # Rewritten in place: the stored identity is kept.
    assert {name: row.id for name, row in rows.items()} == ids


async def test_every_column_is_compared_not_only_complexity(async_session):
    repo_id = (await insert_repo(async_session)).id
    foo = _Sym("foo", docstring="old")
    await batch_upsert_symbols(async_session, repo_id, [foo])
    await _age_every_row(async_session, repo_id)

    await batch_upsert_symbols(
        async_session, repo_id, [replace(foo, docstring="new", end_line=9, is_async=True)]
    )
    async_session.expire_all()
    row = (await _rows(async_session, repo_id))["foo"]

    assert (row.docstring, row.end_line, row.is_async) == ("new", 9, True)
    assert row.updated_at.replace(tzinfo=None) > _OLD


async def test_a_row_the_session_holds_sees_the_rewritten_values(async_session):
    repo_id = (await insert_repo(async_session)).id
    foo = _Sym("foo")
    await batch_upsert_symbols(async_session, repo_id, [foo])
    held = (await _rows(async_session, repo_id))["foo"]

    await batch_upsert_symbols(async_session, repo_id, [replace(foo, complexity_estimate=4)])

    assert held.complexity_estimate == 4


async def test_new_symbols_are_still_inserted_beside_gated_ones(async_session):
    repo_id = (await insert_repo(async_session)).id
    foo = _Sym("foo")
    await batch_upsert_symbols(async_session, repo_id, [foo])

    await batch_upsert_symbols(async_session, repo_id, [foo, _Sym("baz", complexity_estimate=2)])
    rows = await _rows(async_session, repo_id)

    assert set(rows) == {"foo", "baz"}
    assert rows["baz"].complexity_estimate == 2
