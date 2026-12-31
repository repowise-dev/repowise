"""Statement sites are stored whole; with as many as before, only rows that moved are written."""

from __future__ import annotations

from dataclasses import replace

import pytest
from sqlalchemy import event, select, update

from repowise.core.evidence.statement_join import Columns, StatementSite
from repowise.core.persistence.crud import (
    list_statement_sites,
    replace_statement_sites,
    stored_sites_fingerprint,
    stored_sites_stamp,
)
from repowise.core.persistence.models import StatementSiteRow
from repowise.core.workspace.statement_sites import (
    refresh_statement_sites,
    without_statement_sites,
)
from tests.unit.persistence.helpers import insert_repo

SITES = [
    StatementSite(
        "a.py",
        line,
        "sql",
        "table",
        "users" if line % 3 else None,
        "select",
        "chain",
        columns=Columns(frozenset({"id", f"c{line % 4}"})) if line % 2 else None,
    )
    for line in range(1, 41)
]
NEW = StatementSite("b.py", 1, "sql", "table", "posts", "insert", "sql", symbol_id="b.py::f")

CHANGES = {
    "nothing": (SITES, 0),
    "one row": ([*SITES[:7], replace(SITES[7], symbol_id="a.py::g"), *SITES[8:]], 1),
    "columns": ([replace(SITES[0], columns=None), *SITES[1:]], 1),
    "one more at the end": ([*SITES, NEW], 41),
    "one more at the start": ([NEW, *SITES], 41),
    "some gone at the end": (SITES[:30], 30),
    "one gone": ([*SITES[:35], *SITES[36:]], 39),
    "one for another": ([*SITES[:35], *SITES[36:], NEW], 5),
    "all gone": ([], 0),
    "all new": ([replace(s, file_path="c.py") for s in SITES], 40),
}


@pytest.mark.parametrize(("after", "written"), CHANGES.values(), ids=CHANGES.keys())
async def test_a_second_write_leaves_what_a_first_one_would(async_session, after, written) -> None:
    repo = await insert_repo(async_session)
    other = await insert_repo(async_session, name="other", local_path="/tmp/other")
    await replace_statement_sites(async_session, other.id, SITES, "fp")
    await replace_statement_sites(async_session, repo.id, SITES, "fp")
    rows = []

    def note(_conn, _cursor, statement, parameters, _context, many):
        if statement.startswith("INSERT INTO statement_sites "):
            rows.extend(parameters if many else [parameters])

    engine = async_session.get_bind()
    event.listen(engine, "before_cursor_execute", note)
    try:
        assert await replace_statement_sites(async_session, repo.id, after, "fp2") == len(after)
    finally:
        event.remove(engine, "before_cursor_execute", note)
    assert len(rows) == written
    assert await list_statement_sites(async_session, repo.id) == after
    assert await _ordinals(async_session, repo.id) == list(range(len(after)))
    assert await list_statement_sites(async_session, other.id) == SITES
    assert await _ordinals(async_session, other.id) == list(range(len(SITES)))


async def _ordinals(session, repository_id: str) -> list[int]:
    ordinals = select(StatementSiteRow.ordinal).where(
        StatementSiteRow.repository_id == repository_id
    )
    return sorted((await session.execute(ordinals)).scalars())


async def test_stored_rows_with_a_gap_are_replaced(async_session) -> None:
    repo = await insert_repo(async_session)
    await replace_statement_sites(async_session, repo.id, SITES, "fp")
    gap = update(StatementSiteRow).where(StatementSiteRow.ordinal == len(SITES) - 1)
    await async_session.execute(gap.values(ordinal=len(SITES) + 3))
    await replace_statement_sites(async_session, repo.id, SITES, "fp")
    assert await list_statement_sites(async_session, repo.id) == SITES
    assert await _ordinals(async_session, repo.id) == list(range(len(SITES)))


async def test_leaving_the_table_out_deletes_this_repositorys_rows_and_stamp_once(
    async_session, tmp_path
) -> None:
    repo = await insert_repo(async_session)
    other = await insert_repo(async_session, name="other", local_path="/tmp/other")
    for each in (repo, other):
        await replace_statement_sites(async_session, each.id, SITES, "fp")
    writes = []

    def note(_conn, _cursor, statement, *_rest):
        if statement.startswith(("INSERT", "UPDATE", "DELETE")):
            writes.append(statement)

    engine = async_session.get_bind()
    event.listen(engine, "before_cursor_execute", note)
    try:
        with without_statement_sites():
            assert await refresh_statement_sites(async_session, repo.id, tmp_path) is None
            assert len(writes) == 2
            # Any write drops a finished run's stored views, so a second run makes none.
            assert await refresh_statement_sites(async_session, repo.id, tmp_path) is None
            assert len(writes) == 2
    finally:
        event.remove(engine, "before_cursor_execute", note)
    assert await list_statement_sites(async_session, repo.id) == []
    assert await stored_sites_stamp(async_session, repo.id) == (None, None)
    assert await list_statement_sites(async_session, other.id) == SITES
    assert await stored_sites_fingerprint(async_session, other.id) == "fp"

    # Outside again: a read, also when no changed path holds a site.
    assert await refresh_statement_sites(async_session, repo.id, tmp_path, changed_paths=[]) == 0
    assert await stored_sites_fingerprint(async_session, repo.id)
