"""``_bulk_insert``: a None does not split a batch, and a column with a default keeps it."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from itertools import combinations
from typing import Any

import pytest
from sqlalchemy import event, insert, inspect, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from repowise.core.evidence.statement_join import Columns, StatementSite
from repowise.core.inventory.advisories import Advisory, PackageAdvisories
from repowise.core.persistence.crud._shared import _BATCH_SIZE, _bulk_insert, _column_values
from repowise.core.persistence.crud.http_routes import replace_http_routes
from repowise.core.persistence.crud.package_advisories import replace_package_advisories
from repowise.core.persistence.crud.statement_sites import (
    list_statement_sites,
    replace_statement_sites,
)
from repowise.core.persistence.models import (
    Base,
    ExternalCallSiteRow,
    HttpRoute,
    IssueLink,
    OpenCallsRow,
    PackageAdvisory,
    StatementSiteRow,
    SymbolLineageEvent,
)
from repowise.core.workspace.repo_routes import Route
from tests.unit.persistence.helpers import insert_repo


@contextmanager
def _inserts(session, table: str) -> Iterator[list[str]]:
    """The INSERT statements sent to *table* meanwhile."""
    sent: list[str] = []

    def note(_conn, _cursor, statement, *_rest):
        if statement.startswith(f"INSERT INTO {table} "):
            sent.append(statement)

    engine = session.bind.sync_engine
    event.listen(engine, "before_cursor_execute", note)
    try:
        yield sent
    finally:
        event.remove(engine, "before_cursor_execute", note)


async def test_rows_with_changing_nulls_go_out_as_one_statement_per_batch(async_session):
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
        for line in range(1, _BATCH_SIZE + 3)
    ]
    with _inserts(async_session, "statement_sites") as sent:
        await replace_statement_sites(async_session, repo.id, sites, "fp")

    assert len(sent) == 2
    assert await list_statement_sites(async_session, repo.id) == sites


async def test_routes_with_and_without_a_handler_go_out_together(async_session):
    repo = await insert_repo(async_session)
    routes = [
        Route("GET", f"/{i}", "fastapi", "a.py", i, handler="h" if i % 2 else None)
        for i in range(6)
    ]
    with _inserts(async_session, "http_routes") as sent:
        await replace_http_routes(async_session, repo.id, routes, "fp")

    assert len(sent) == 1


async def test_packages_with_and_without_advisories_go_out_together(async_session):
    repo = await insert_repo(async_session)
    packages = [
        PackageAdvisories("npm", f"p{i}", advisories=(Advisory("CVE-1", fixed=("2",)),) * (i % 2))
        for i in range(6)
    ]
    with _inserts(async_session, "package_advisories") as sent:
        await replace_package_advisories(
            async_session, repo.id, packages, format="osv", sha256=None, source=None
        )

    assert len(sent) == 1
    rows = (await async_session.execute(select(PackageAdvisory))).scalars().all()
    # A package without one holds the table's own defaults, as when they were left out.
    without = next(r for r in rows if r.advisory_id == "")
    for column in PackageAdvisory.__table__.columns:
        if column.server_default is not None:
            assert getattr(without, column.name) == column.server_default.arg, column.name
    assert {r.name: (r.advisory_id, r.fixed_json, r.aliases_json, r.summary) for r in rows} == {
        f"p{i}": ("CVE-1", '["2"]', "[]", None) if i % 2 else ("", "[]", "[]", None)
        for i in range(6)
    }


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


async def test_a_key_the_database_counts_is_not_sent(async_session):
    """PostgreSQL takes a NULL there for a value and refuses it; SQLite counts on."""
    repo = await insert_repo(async_session)
    event_row = {
        "repository_id": repo.id, "lineage_id": "l", "from_symbol_id": "a", "method": "moved",
    }  # fmt: skip
    with _inserts(async_session, "symbol_lineage_events") as sent:
        await _bulk_insert(
            async_session,
            SymbolLineageEvent,
            [{**event_row, "to_symbol_id": to, "commit_sha": None} for to in ("b", None, "c")],
        )

    assert len(sent) == 1
    columns = sent[0].partition("(")[2].partition(")")[0].split(", ")
    assert "id" not in columns
    assert "commit_sha" in columns
    rows = await async_session.execute(
        select(SymbolLineageEvent.to_symbol_id).order_by(SymbolLineageEvent.id)
    )
    assert rows.scalars().all() == ["b", None, "c"]


#: Every table written through ``_bulk_insert``.
_TABLES = (
    StatementSiteRow, HttpRoute, PackageAdvisory, ExternalCallSiteRow, OpenCallsRow, IssueLink,
    SymbolLineageEvent,
)  # fmt: skip


def _value(column: Any, n: int) -> Any:
    kind = column.type.python_type
    if kind is datetime:
        return datetime(2020, 1, 1, tzinfo=UTC)
    if kind is bytes:
        return b"%d" % n
    return n % 2 == 0 if kind is bool else kind(n)


def _mixes(columns: list[str]) -> list[set[str]]:
    """The sets of *columns* to leave empty: all of them up to nine columns, else
    every choice of at most four, empty and filled."""
    sizes = range(min(4, len(columns)) + 1)
    few = [set(c) for size in sizes for c in combinations(columns, size)]
    return few + [rest for c in few if (rest := set(columns) - c) not in few]


def _rows_of(model: Any, repository_id: str) -> tuple[list[dict[str, Any]], set[str]]:
    """Rows with every mix of empty columns, and the columns that may be empty."""
    table = model.__table__
    columns = {p.key: p.columns[0] for p in inspect(model).column_attrs}
    columns.pop(next((k for k, c in columns.items() if c is table.autoincrement_column), ""), None)
    optional = [
        key
        for key, c in columns.items()
        if not c.primary_key and (c.nullable or c.default is not None or c.server_default)
    ]
    rows = []
    for n, empty in enumerate(_mixes(optional) * (1 if optional else 3)):
        row = {key: _value(c, n) for key, c in columns.items()}
        row["repository_id"] = repository_id
        for key in empty:
            if (n + len(key)) % 2:
                row[key] = None
            else:
                del row[key]  # a caller may leave it out as well
        rows.append(row)
    return rows, set(optional)


async def _stored(model: Any, write: Any) -> list[dict[str, Any]]:
    """What *write* leaves in *model*'s table of a new database, by primary key."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with AsyncSession(engine) as session:
            await write(session)
            table = model.__table__
            found = await session.execute(select(table).order_by(*table.primary_key))
            return [dict(row) for row in found.mappings()]
    finally:
        await engine.dispose()


@pytest.mark.parametrize("model", _TABLES, ids=lambda m: m.__tablename__)
async def test_a_table_holds_what_the_plain_insert_left_there(model):
    rows, optional = _rows_of(model, "r1")

    async def plain(session: AsyncSession) -> None:
        for start in range(0, len(rows), _BATCH_SIZE):
            await session.execute(insert(model), rows[start : start + _BATCH_SIZE])

    async def bulk(session: AsyncSession) -> None:
        await _bulk_insert(session, model, rows)

    old, new = await _stored(model, plain), await _stored(model, bulk)

    clocks = {
        c.name for c in model.__table__.columns if c.default is not None and c.default.is_callable
    }
    now = datetime.now(UTC).replace(tzinfo=None)
    for row in (*old, *new):
        for name in clocks:
            if abs(now - row[name].replace(tzinfo=None)) < timedelta(minutes=10):
                row[name] = "now"
    assert len(new) == len(rows)
    assert new == old
    # PostgreSQL refuses the None SQLite would let through in a key it counts.
    required = {c.name for c in model.__table__.columns if not c.nullable}
    for row in rows:
        sent = _column_values(model, row)
        assert not {key for key, value in sent.items() if value is None} & required
    assert optional or model is OpenCallsRow
