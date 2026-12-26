"""Statement sites are stored whole, and only the rows that moved are written."""

from __future__ import annotations

from dataclasses import replace

import pytest
from sqlalchemy import event, select

from repowise.core.evidence.statement_join import Columns, StatementSite
from repowise.core.persistence.crud import list_statement_sites, replace_statement_sites
from repowise.core.persistence.models import StatementSiteRow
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
    "one more at the end": ([*SITES, NEW], 1),
    "one more near the end": ([*SITES[:38], NEW, *SITES[38:]], 3),
    "one more at the start": ([NEW, *SITES], 41),
    "some gone at the end": (SITES[:30], 0),
    "one gone": ([*SITES[:35], *SITES[36:]], 4),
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
    ordinals = select(StatementSiteRow.ordinal).where(StatementSiteRow.repository_id == repo.id)
    assert sorted((await async_session.execute(ordinals)).scalars()) == list(range(len(after)))
    assert await list_statement_sites(async_session, other.id) == SITES
