"""``_bulk_insert``: a None does not split a batch, and a column with a default keeps it."""

from __future__ import annotations

from sqlalchemy import event, select

from repowise.core.evidence.statement_join import Columns, StatementSite
from repowise.core.persistence.crud._shared import _BATCH_SIZE, _bulk_insert
from repowise.core.persistence.crud.statement_sites import (
    list_statement_sites,
    replace_statement_sites,
)
from repowise.core.persistence.models import ExternalCallSiteRow, IssueLink, PackageAdvisory
from tests.unit.persistence.helpers import insert_repo


async def test_rows_with_changing_nulls_go_out_as_one_statement(async_session):
    repo = await insert_repo(async_session)
    sites = [
        StatementSite(
            "a.py",
            line,
            "sql",
            "table",
            "users" if line % 2 else None,
            "select",
            "chain",
            columns=Columns(frozenset({"id"})) if line % 3 else None,
        )
        for line in range(1, _BATCH_SIZE + 1)
    ]
    sent: list[str] = []

    def note(_conn, _cursor, statement, *_rest):
        if statement.startswith("INSERT INTO statement_sites "):
            sent.append(statement)

    engine = async_session.bind.sync_engine
    event.listen(engine, "before_cursor_execute", note)
    try:
        await replace_statement_sites(async_session, repo.id, sites, "fp")
    finally:
        event.remove(engine, "before_cursor_execute", note)

    assert len(sent) == 1
    assert await list_statement_sites(async_session, repo.id) == sites


async def test_none_in_a_column_with_a_default_takes_the_default(async_session):
    repo = await insert_repo(async_session)
    link = {
        "repository_id": repo.id,
        "commit_sha": "c1",
        "source": "tracker",
        "issue_type": "bug",
        "fetched_at": None,  # default in Python
    }
    await _bulk_insert(
        async_session,
        IssueLink,
        [
            {**link, "issue_key": "A-1", "title": None, "url": "u"},  # default in the database
            {**link, "issue_key": "A-2", "title": "Crash", "url": None},
        ],
    )
    links = (await async_session.execute(select(IssueLink))).scalars().all()
    assert {x.issue_key: (x.title, x.url, x.basis) for x in links} == {
        "A-1": ("", "u", ""),
        "A-2": ("Crash", "", ""),
    }
    assert all(x.fetched_at is not None for x in links)


async def test_none_in_a_nullable_column_is_null_beside_a_default(async_session):
    repo = await insert_repo(async_session)
    advisory = {"repository_id": repo.id, "ecosystem": "npm", "source_format": "osv"}
    await _bulk_insert(
        async_session,
        PackageAdvisory,
        [
            {**advisory, "name": "a", "advisory_id": "1", "direct": None, "aliases_json": None},
            {**advisory, "name": "b", "advisory_id": "2", "direct": False, "aliases_json": "[1]"},
        ],
    )
    rows = (await async_session.execute(select(PackageAdvisory))).scalars().all()
    assert {r.name: (r.direct, r.aliases_json) for r in rows} == {
        "a": (None, "[]"),
        "b": (False, "[1]"),
    }


async def test_a_default_on_both_sides_is_filled(async_session):
    repo = await insert_repo(async_session)
    row = dict.fromkeys(
        (
            "file_path", "caller_symbol_id", "local_name", "symbol_path",
            "ecosystem", "module", "package", "external_node", "binding",
        ),
        "x",
    )  # fmt: skip
    await _bulk_insert(
        async_session,
        ExternalCallSiteRow,
        [{**row, "repository_id": repo.id, "line": 1, "kind": None}],
    )
    assert (await async_session.execute(select(ExternalCallSiteRow.kind))).scalar_one() == "call"
