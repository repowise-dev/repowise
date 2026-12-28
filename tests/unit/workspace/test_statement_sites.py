"""The statement-site index: every place a repo issues a database statement, stored with each index."""

from __future__ import annotations

import ast
import asyncio
import os
import sqlite3
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from alembic import command

from repowise.core.evidence.statement_join import (
    Clauses,
    Columns,
    SiteRelationship,
    StatementSite,
    match_statement,
    statement_shape,
)
from repowise.core.ingestion.models import Symbol
from repowise.core.persistence.crud import (
    list_statement_sites,
    stamp_sites_fingerprint,
    stored_sites_fingerprint,
)
from repowise.core.workspace.statement_sites import (
    _parse,
    _site_order,
    attach_functions,
    read_python_sites,
    read_schedule_sites,
    refresh_statement_sites,
    sites_fingerprint,
)

from ._repo_index import make_repo_index


def _by_name(
    sites: list[StatementSite],
) -> dict[tuple[str | None, str | None], list[StatementSite]]:
    out: dict[tuple[str | None, str | None], list[StatementSite]] = {}
    for s in sites:
        out.setdefault((s.name, s.verb), []).append(s)
    return out


_CLIENT = """\
EVENTS = "events"


async def record(client, event, user_id):
    row = {"event": event, "user_id": user_id}
    await client.table(EVENTS).insert(row).execute()


async def purge(client, snapshot_id, edge):
    q = client.table("pages").delete().eq("snapshot_id", snapshot_id)
    if edge:
        q = q.lte("path", edge)
    await q.execute()


async def lookup(client, repo_id):
    return await (
        client.table("snapshots").select("short_id").eq("repo_id", repo_id)
        .is_("reaped_at", "null").limit(1).execute()
    )


async def search(client, text, min_stars=None):
    params = {"p_search": text, "p_limit": 20}
    if min_stars is not None:
        params["p_min"] = min_stars
    return await client.rpc("search_repos", params).execute()


async def escaped(client, repo_id):
    q = client.table("snapshots").select("short_id").eq("repo_id", repo_id)
    return q  # filtered further by whoever gets it
"""


def test_client_calls_read_their_table_verb_columns_and_filters() -> None:
    sites = _by_name(read_python_sites({"app/db.py": _CLIENT}))

    (insert,) = sites[("events", "insert")]
    assert (insert.channel, insert.target, insert.via, insert.line) == (
        "postgrest",
        "table",
        "constant",
        6,
    )
    assert insert.columns == Columns(frozenset({"event", "user_id"}))

    (delete,) = sites[("pages", "delete")]
    # A builder kept in a local and run later: the later filters may apply.
    assert delete.filters == Columns(frozenset({"snapshot_id"}), frozenset({"path"}))

    lookup, escaped = sites[("snapshots", "select")]
    assert lookup.columns == Columns(frozenset({"short_id"}))
    assert lookup.filters == Columns(frozenset({"repo_id", "reaped_at"}))
    # Returned unrun: anyone may filter it more.
    assert escaped.filters == Columns(frozenset({"repo_id"}), closed=False)

    (rpc,) = sites[("search_repos", "call")]
    assert (rpc.target, rpc.columns) == (
        "rpc",
        Columns(frozenset({"p_search", "p_limit"}), frozenset({"p_min"})),
    )


def test_a_table_call_with_no_builder_verb_is_no_postgrest_call() -> None:
    # Any object may have a ``table`` method: a URL builder is no PostgREST client.
    source = (
        "def link(urls, database, table):\n"
        "    return urls.table(database, table)\n"
        "\n"
        "def rows(db, name):\n"
        "    return db.from_(name).where(1)\n"
    )
    assert read_python_sites({"app/views.py": source}) == []


def test_a_builder_handed_on_reads_as_a_call_where_the_client_is_imported() -> None:
    # ``events()`` returns the builder for its callers to finish: no verb here,
    # but the file imports the client.
    source = (
        "from supabase import Client\n"
        "\n"
        "def events(client: Client):\n"
        '    return client.table("events")\n'
    )
    (site,) = read_python_sites({"app/db.py": source})
    assert (site.channel, site.name, site.verb) == ("postgrest", "events", None)


_HELPERS = """\
from app.names import SIGHTINGS

TABLES = (("pages", "path", 100), ("chunks", "id", 500))


async def cached_rpc(client, fn, params, *, ttl=60):
    async def run():
        return await client.rpc(fn, params).execute()

    return await run()


def drain(client, table, key, snapshot_id):
    return client.table(table).delete().eq("snapshot_id", snapshot_id).execute()


def drain_all(client, snapshot_id):
    return {table: drain(client, table, key, snapshot_id) for table, key, _ in TABLES}


async def explore(client, text):
    params = {"p_search": text}
    return await cached_rpc(client, "explore_repos", params)


async def sighting(client, anon):
    return await cached_rpc(client, SIGHTINGS, {"p_anon": anon})


def get_cached(client, snapshot_id, *, table="overview_cache"):
    return client.table(table).select("payload").eq("snapshot_id", snapshot_id).execute()


def overview(client, snapshot_id):
    return get_cached(client, snapshot_id)


def stats(client, snapshot_id):
    return get_cached(client, snapshot_id, table="stats_cache")


def save_any(client, table, rows):
    return client.table(table).insert(rows).execute()


def save_from_request(client, request):
    return save_any(client, request.table, request.rows)
"""


def test_names_passed_through_helpers_and_constants_bind_where_they_are_written() -> None:
    texts = {"app/helpers.py": _HELPERS, "app/names.py": 'SIGHTINGS = "record_sighting"\n'}
    sites = _by_name(read_python_sites(texts))

    # A helper's caller passing the name holds the site, with the arguments it sends.
    (explore,) = sites[("explore_repos", "call")]
    assert (explore.line, explore.via, explore.columns) == (
        23,
        "wrapper",
        Columns(frozenset({"p_search"})),
    )
    (sighting,) = sites[("record_sighting", "call")]
    assert (sighting.line, sighting.columns) == (27, Columns(frozenset({"p_anon"})))
    # A loop over a constant table: the helper issues each name.
    assert [(s.line, s.via) for s in sites[("pages", "delete")]] == [(14, "data")]
    assert [(s.line, s.via) for s in sites[("chunks", "delete")]] == [(14, "data")]
    # A parameter's default names the table when a caller passes none.
    assert [(s.line, s.via) for s in sites[("overview_cache", "select")]] == [(31, "constant")]
    assert [(s.line, s.via) for s in sites[("stats_cache", "select")]] == [(39, "wrapper")]
    # A name only known at run time stays a site with no name.
    assert [(s.line, s.via) for s in sites[(None, "insert")]] == [(43, "runtime")]
    # Nothing is left of the helpers whose every caller named the table.
    assert not [s for s in sites.get((None, "call"), [])]


_MODELS = """\
from sqlalchemy import Table, delete, select


class User(Base):
    __tablename__ = "users"


audit = Table("audit_log", metadata)


async def get_user(session, user_id):
    return await session.execute(select(User).where(User.id == user_id))


async def add_user(session, name):
    session.add(User(name=name))


def write_audit(conn):
    conn.execute(audit.insert())


def remove(session, user_id):
    session.execute(delete(User).where(User.id == user_id))


def count_active(cursor):
    cursor.execute("SELECT count(*) FROM users WHERE active = %s", (True,))


def by_column(cursor, column):
    cursor.execute(f"SELECT id FROM users WHERE {column} = %s")


def legacy(session):
    return User.query.filter_by(active=True).all()
"""


def test_orm_models_and_literal_sql_are_sites_too() -> None:
    read = read_python_sites({"app/models.py": _MODELS})
    # The model's own refresh, from no function, sits at its class.
    assert [(s.line, s.name) for s in read if s.via == "lazy"] == [(4, "users")]
    sites = _by_name([s for s in read if s.via != "lazy"])
    assert [(s.line, s.via) for s in sites[("users", "select")]] == [
        (12, "model"),
        (28, "sql"),
        (32, "sql"),
        (36, "model"),
    ]
    assert [s.line for s in sites[("users", "insert")]] == [16]
    assert [s.line for s in sites[("audit_log", "insert")]] == [20]
    assert [s.line for s in sites[("users", "delete")]] == [24]
    literal = sites[("users", "select")][1]
    # A literal sent where it is written is the whole statement: all it tests.
    assert (literal.channel, literal.filters) == (
        "sql",
        Columns(frozenset({"active"}), closed=True),
    )
    # Part of an f-string says nothing of what the rest adds.
    assert sites[("users", "select")][2].filters == Columns(frozenset(), closed=False)


def test_a_literal_held_in_a_name_may_grow_one_sent_where_written_may_not() -> None:
    text = (
        "import sqlalchemy as sa\n\n\n"
        "def held(conn, since):\n"
        '    sql = "SELECT id FROM users WHERE active = :a"\n'
        "    if since:\n"
        '        sql += " AND created_at > :since"\n'
        "    return conn.execute(sa.text(sql))\n\n\n"
        "def sent(conn):\n"
        '    return conn.execute(sa.text("SELECT id FROM users WHERE active = :a"))\n\n\n'
        "def keys(conn, table, column):\n"
        '    return conn.execute(sa.text(f"SELECT {column} FROM {table}"))\n\n\n'
        "def more(conn, table, cond):\n"
        '    return conn.execute(sa.text(f"SELECT id FROM {table} WHERE a = 1 {cond}"))\n'
    )
    by_line = {s.line: s for s in read_python_sites({"app/q.py": text})}
    assert by_line[5].filters == Columns(frozenset({"active"}), closed=False)
    assert by_line[12].filters == Columns(frozenset({"active"}), closed=True)
    # A table only known at run time may hold a WHERE of its own: nothing is said.
    assert (by_line[16].name, by_line[16].filters) == (None, None)
    assert (by_line[20].name, by_line[20].filters) == (None, None)
    # A hole after the table may add conditions: a floor only.
    tail = (
        'def f(conn, cond):\n    return conn.execute(f"SELECT id FROM users WHERE a = 1 {cond}")\n'
    )
    (site,) = read_python_sites({"app/t.py": tail})
    assert site.filters == Columns(frozenset({"a"}), closed=False)
    # A hole written against the table (``FROM users{where}``) may hold the ``WHERE``.
    glued = 'def f(conn, where):\n    return conn.execute(f"SELECT id FROM users{where}")\n'
    (site,) = read_python_sites({"app/g.py": glued})
    assert site.filters is None or not site.filters.closed
    # A ``text(...)`` held in a name may be changed before it is sent.
    held = (
        "from sqlalchemy import text\n\n\n"
        "def f(conn):\n"
        '    stmt = text("SELECT id FROM users")\n'
        "    return conn.execute(stmt)\n\n\n"
        "def g(conn):\n"
        '    return conn.execute(text("SELECT id FROM users"))\n'
    )
    by_line = {s.line: s for s in read_python_sites({"app/h.py": held})}
    assert not by_line[5].filters.closed
    assert by_line[10].filters == Columns(frozenset(), closed=True)


def test_a_literal_handed_to_a_repo_wrapper_of_a_send_name_stays_a_floor() -> None:
    text = (
        "class Db:\n"
        "    def execute(self, sql, *params):\n"
        '        return self.cur.execute(sql + " AND org_id = %s", (*params, self.org))\n\n\n'
        "def active(db):\n"
        '    return db.execute("SELECT id FROM users WHERE active = %s", (True,))\n'
    )
    site = next(s for s in read_python_sites({"app/q.py": text}) if s.line == 7)
    assert site.filters == Columns(frozenset({"active"}), closed=False)


def test_an_import_two_packages_share_resolves_to_the_one_rooted_above_the_importer() -> None:
    models = (
        "from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column\n\n\n"
        "class Base(DeclarativeBase):\n    pass\n\n\n"
        "class App(Base):\n"
        '    __tablename__ = "apps"\n'
        "    id: Mapped[int] = mapped_column(primary_key=True)\n"
        "    name: Mapped[str] = mapped_column()\n"
    )
    view = (
        "from sqlalchemy import select\nfrom models import App\n\n\n"
        "def one(session, app_id):\n"
        "    return session.scalar(select(App.name).where(App.id == app_id))\n"
    )
    texts = {
        "api/models/__init__.py": models,
        "api/core/rag/models/__init__.py": "class Document:\n    pass\n",
        "api/services/apps.py": view,
    }
    sent = [s for s in read_python_sites(texts) if s.file_path == "api/services/apps.py"]
    assert [(s.name, s.via, s.filters) for s in sent] == [
        ("apps", "model", Columns(frozenset({"id"})))
    ]


def test_test_files_and_docstrings_issue_nothing() -> None:
    text = '"""SELECT * FROM users"""\n\ndef f(c):\n    """DELETE FROM users"""\n    return 1\n'
    assert read_python_sites({"app/doc.py": text}) == []


_CRON = """\
select cron.schedule(
  'summary-refresh',
  '15 */2 * * *',
  $job$set statement_timeout = '9min'; select public.refresh_summary();$job$
);
select cron.schedule('nightly', '0 3 * * *', 'delete from sessions where expires_at < now()');
"""


def test_a_database_schedule_runs_each_statement_of_its_job() -> None:
    sites = read_schedule_sites("migrations/159_summary.sql", _CRON)
    assert [(s.name, s.verb, s.line, s.via, s.symbol_id) for s in sites] == [
        ("refresh_summary", "call", 1, "schedule", None),
        ("sessions", "delete", 6, "schedule", None),
    ]
    match = match_statement(statement_shape("select public.refresh_summary()"), sites)
    assert match.issuer == "database_schedule"


def test_a_site_binds_to_the_innermost_function_holding_its_line() -> None:
    site = StatementSite("a.py", 12, "postgrest", "table", "t", "select", "literal")
    spans = {"a.py": [(1, 40, "a.py::Outer.method"), (10, 15, "a.py::Outer.method.inner")]}
    (bound,) = attach_functions([site], spans)
    assert bound.symbol_id == "a.py::Outer.method.inner"
    (alone,) = attach_functions([site], {})
    assert alone.symbol_id is None


def _symbol(path: str, name: str, start: int, end: int) -> Symbol:
    return Symbol(
        id=f"{path}::{name}",
        name=name,
        qualified_name=name,
        kind="function",
        signature=f"def {name}()",
        start_line=start,
        end_line=end,
        docstring=None,
        visibility="public",
        language="python",
    )


async def test_the_index_stores_sites_and_rereads_only_when_python_or_sql_moves(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "svc"
    (repo / "app").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "app" / "db.py").write_text(_CLIENT)
    # A test's fake client issues nothing in production.
    (repo / "tests" / "test_db.py").write_text(
        'def test_x(client):\n    client.table("events").insert({"a": 1}).execute()\n'
    )
    (repo / "README.md").write_text("# svc\n")
    symbols = [
        _symbol("app/db.py", "record", 4, 6),
        _symbol("app/db.py", "purge", 9, 13),
        _symbol("app/db.py", "lookup", 16, 20),
        _symbol("app/db.py", "search", 23, 27),
        _symbol("app/db.py", "escaped", 30, 32),
    ]
    index = await make_repo_index(repo, {"app/db.py": symbols})
    session, repo_id = index.session, index.repo_id
    try:
        assert await refresh_statement_sites(session, repo_id, repo) == 5
        stored = await list_statement_sites(session, repo_id)
        assert {s.file_path for s in stored} == {"app/db.py"}
        insert = next(s for s in stored if s.verb == "insert")
        assert (insert.symbol_id, insert.columns) == (
            "app/db.py::record",
            Columns(frozenset({"event", "user_id"})),
        )
        assert insert.clauses == Clauses(upsert=False, returns=True)
        assert await stored_sites_fingerprint(session, repo_id) == sites_fingerprint(repo)

        # An update that touches no Python or SQL file reads nothing.
        (repo / "app" / "db.py").write_text(_CLIENT.replace('"pages"', '"chunks"'))
        assert (
            await refresh_statement_sites(session, repo_id, repo, changed_paths=["README.md"])
            is None
        )
        assert any(s.name == "pages" for s in await list_statement_sites(session, repo_id))
        # Nor does a Python file that names no client call, model, SQL or helper.
        (repo / "app" / "util.py").write_text("def slug(text):\n    return text.lower()\n")
        assert (
            await refresh_statement_sites(session, repo_id, repo, changed_paths=["app/util.py"])
            is None
        )
        assert (
            await refresh_statement_sites(session, repo_id, repo, changed_paths=["app/db.py"]) == 5
        )
        names = {s.name for s in await list_statement_sites(session, repo_id)}
        assert "chunks" in names and "pages" not in names
        # Read by another version: the next update reads again whatever it touched.
        await stamp_sites_fingerprint(session, repo_id, "older")
        assert await refresh_statement_sites(session, repo_id, repo, changed_paths=[]) == 5
    finally:
        await index.close()


async def test_a_failed_read_keeps_the_rows_and_retries_on_the_next_update(
    tmp_path: Path, monkeypatch
) -> None:
    from repowise.core.workspace import statement_sites

    repo = tmp_path / "svc"
    repo.mkdir()
    (repo / "db.py").write_text(_CLIENT)
    index = await make_repo_index(repo, {})
    session, repo_id = index.session, index.repo_id
    try:
        assert await refresh_statement_sites(session, repo_id, repo) == 5

        async def broken(*_args, **_kwargs):
            raise RuntimeError("read failed")

        monkeypatch.setattr(statement_sites, "read_statement_sites", broken)
        assert (
            await refresh_statement_sites(session, repo_id, repo, changed_paths=["db.py"]) is None
        )
        assert len(await list_statement_sites(session, repo_id)) == 5
        assert await stored_sites_fingerprint(session, repo_id) is None
        # A missing checkout reads nothing and keeps the rows.
        assert await refresh_statement_sites(session, repo_id, tmp_path / "gone") is None
        assert len(await list_statement_sites(session, repo_id)) == 5
    finally:
        await index.close()


def _sqlite_columns(path: Path, table: str) -> dict[str, tuple[int, int]]:
    with sqlite3.connect(path) as connection:
        rows = connection.execute(f"PRAGMA table_info({table})").fetchall()
    return {row[1]: (row[3], row[5]) for row in rows}


def test_the_migration_matches_the_models_and_downgrades(tmp_path: Path) -> None:
    from tests.unit.persistence.test_evidence_store import _alembic_config, _init_db

    migrated, created = tmp_path / "migrated.db", tmp_path / "created.db"
    _init_db(created)
    config = _alembic_config(migrated)
    command.upgrade(config, "head")
    for table in ("statement_sites", "statement_sites_stamp", "evidence_statement_stats"):
        assert _sqlite_columns(migrated, table) == _sqlite_columns(created, table), table

    command.downgrade(config, "0149")
    assert _sqlite_columns(migrated, "statement_sites") == {}
    assert _sqlite_columns(migrated, "statement_sites_stamp") == {}
    assert "issuer" not in _sqlite_columns(migrated, "evidence_statement_stats")
    command.upgrade(config, "head")
    assert _sqlite_columns(migrated, "statement_sites") == _sqlite_columns(
        created, "statement_sites"
    )


def test_the_whole_read_runs_without_a_database() -> None:
    # read_python_sites is pure: a hosted indexer calls it on its own checkout.
    assert asyncio.iscoroutinefunction(refresh_statement_sites)
    assert read_python_sites({}) == []


def test_an_interpolated_table_is_a_site_known_only_at_run_time() -> None:
    text = 'def purge(cursor, table):\n    cursor.execute(f"DELETE FROM {table} WHERE id = %s")\n'
    (site,) = read_python_sites({"app/purge.py": text})
    assert (site.name, site.verb, site.via, site.channel) == (None, "delete", "runtime", "sql")


def test_a_file_that_only_names_a_model_is_read_too() -> None:
    texts = {
        "app/models.py": 'class User(Base):\n    __tablename__ = "users"\n',
        "app/service.py": (
            "from app.models import User\n\n\n"
            "def load(session, user_id):\n    return session.get(User, user_id)\n"
        ),
    }
    (site,) = [s for s in read_python_sites(texts) if s.via != "lazy"]
    assert (site.file_path, site.line, site.name, site.verb) == (
        "app/service.py",
        5,
        "users",
        "select",
    )


def test_an_update_reads_again_only_what_can_move_a_site(tmp_path: Path) -> None:
    from repowise.core.workspace.statement_sites import _touches, read_sites

    texts = {"app/helpers.py": _HELPERS, "app/names.py": 'SIGHTINGS = "record_sighting"\n'}
    inputs: dict[str, list[str]] = {}
    read_sites(texts, inputs)
    # The constant's file was read to resolve a name; the helpers are watched by name.
    assert "app/names.py" in inputs["files"]
    assert {"cached_rpc", "drain", "get_cached", "save_any"} <= set(inputs["helpers"])
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "new.py").write_text("def go(c):\n    return cached_rpc(c, 'x', {})\n")
    (tmp_path / "app" / "util.py").write_text("def slug(t):\n    return t.lower()\n")
    assert _touches(tmp_path, ["app/new.py"], inputs)
    assert _touches(tmp_path, ["app/names.py"], inputs)
    assert not _touches(tmp_path, ["app/util.py", "README.md", "app/deleted.py"], inputs)


_CLAUSES = """\
async def newest(client, repo_id):
    return await (
        client.table("snapshots").select("short_id").eq("repo_id", repo_id)
        .order("created_at", desc=True).limit(1).execute()
    )


async def every(client):
    return await client.table("snapshots").select("*", count="exact").execute()


async def maybe_sorted(client, repo_id, since):
    q = client.table("snapshots").select("id").eq("repo_id", repo_id)
    if since:
        q = q.order("created_at")
    return await q.execute()


async def two_orders(client):
    return await client.table("snapshots").select("id").order("a").order("b").execute()


async def escaped(client):
    return client.table("snapshots").select("id")


async def writes(client, row, opts):
    await client.table("events").upsert(row).execute()
    await client.table("events").insert(row, returning="minimal").execute()
    await client.table("pages").delete(returning=ReturnMethod.minimal).eq("id", 1).execute()
    await client.table("pages").update({"a": 1}, **opts).eq("id", 1).execute()
    await client.table("reads").select("a, b(*)").execute()
    await client.table("reads").select(COLUMNS, count="planned").execute()
    await client.table("pages").delete(returning=opts.minimal).eq("id", 1).execute()
"""


def test_a_client_chain_reads_its_order_count_upsert_and_returning() -> None:
    by_line = {s.line: s.clauses for s in read_python_sites({"app/q.py": _CLAUSES})}
    assert by_line[3] == Clauses(star=False, order=("created_at",), counted=False)
    assert by_line[9] == Clauses(star=True, order=(), counted=True)
    # An order a branch may add, two orders, or a builder handed on: unknown.
    assert by_line[13].order is None
    assert by_line[20].order is None
    assert by_line[24] == Clauses(star=False, order=None, counted=False)
    assert by_line[28] == Clauses(upsert=True, returns=True)
    assert by_line[29] == Clauses(upsert=False, returns=False)
    assert by_line[30] == Clauses(returns=False)
    assert by_line[31] == Clauses(returns=None)  # ``**opts`` may carry returning
    # An embedded resource's ``*`` is not the table's; a count from the planner is unknown.
    assert by_line[32] == Clauses(star=False, order=(), counted=False)
    assert by_line[33] == Clauses(star=None, order=(), counted=None)
    assert by_line[34] == Clauses(returns=None)  # ``opts.minimal`` may hold anything


_SELECT_CONSTANTS = """\
from app.fields import SHARED

_SUMMARY = "id, name"
_ALL = "*"


async def summary(client, repo_id):
    return await client.table("repos").select(_SUMMARY).eq("id", repo_id).execute()


async def shared(client):
    return await client.table("repos").select(SHARED).execute()


async def whole(client):
    return await client.table("repos").select(_ALL).execute()


async def several(client):
    return await client.table("repos").select("id", "owner").execute()


async def given(client, columns):
    return await client.table("repos").select(columns).execute()
"""


def test_a_select_of_a_string_constant_reads_its_columns() -> None:
    texts = {"app/q.py": _SELECT_CONSTANTS, "app/fields.py": 'SHARED = "owner_id"\n'}
    by_line = {s.line: s for s in read_python_sites(texts)}
    assert by_line[8].columns == Columns(frozenset({"id", "name"}))
    assert by_line[8].clauses.star is False
    assert by_line[12].columns == Columns(frozenset({"owner_id"}))
    assert (by_line[16].columns, by_line[16].clauses.star) == (None, True)
    # PostgREST joins every argument.
    assert by_line[20].columns == Columns(frozenset({"id", "owner"}))
    # A caller's value: any columns.
    assert (by_line[24].columns, by_line[24].clauses.star) == (None, None)


_OUTBOX = """\
async def _one(client, table, columns, **equals):
    query = client.table(table).select(columns)
    for key, value in equals.items():
        query = query.eq(key, value)
    return await query.limit(1).execute()


async def invite(client, invite_id):
    return await _one(client, "invites", "id", id=invite_id)


async def team(client, team_id):
    return await _one(client, "teams", "id", id=team_id)
"""

_NESTED_ONE = """\
import asyncio


async def page(artifact):
    def _one():
        return artifact.pages[0]

    return await asyncio.to_thread(_one)
"""


def test_a_helper_named_like_another_modules_function_closes_on_its_callers() -> None:
    texts = {"app/outbox.py": _OUTBOX, "app/docs.py": _NESTED_ONE}
    sites = _by_name(read_python_sites(texts))
    assert {s.line for s in sites[("invites", "select")]} == {9}
    assert {s.line for s in sites[("teams", "select")]} == {13}
    # ``to_thread(_one)`` hands on docs' own ``_one``: every call of the helper is placed.
    assert (None, "select") not in sites

    # Handed on from its own module, the helper may run with any table.
    texts["app/docs.py"] = (
        "import asyncio\nfrom app.outbox import _one\n\n\n"
        "async def page(client):\n    return await asyncio.to_thread(_one, client)\n"
    )
    assert [s.line for s in _by_name(read_python_sites(texts))[(None, "select")]] == [2]

    # ``global _one`` reads the module's ``_one`` (a star import may bring the helper).
    texts["app/docs.py"] = (
        "import asyncio\nfrom app.outbox import *\n\n\n"
        "async def page(client):\n    def _one():\n        return 1\n\n"
        "    def run():\n        global _one\n        return asyncio.to_thread(_one, client)\n\n"
        "    return await run()\n"
    )
    assert [s.line for s in _by_name(read_python_sites(texts))[(None, "select")]] == [2]


async def test_an_up_to_date_update_rereads_sites_another_version_stored(tmp_path: Path) -> None:
    from repowise.cli.commands._index_outcome import refresh_stale_tables
    from repowise.core.workspace.registry import open_repo_db

    repo = tmp_path / "svc"
    repo.mkdir()
    (repo / "db.py").write_text(_CLIENT)
    index = await make_repo_index(repo, {})
    try:
        assert await refresh_statement_sites(index.session, index.repo_id, repo) == 5
        await stamp_sites_fingerprint(index.session, index.repo_id, "older")
        await index.session.commit()
    finally:
        await index.close()

    await asyncio.to_thread(refresh_stale_tables, repo)

    engine, session_factory = await open_repo_db(repo)
    try:
        async with session_factory() as session:
            assert await stored_sites_fingerprint(session, "testrepo") == sites_fingerprint(repo)
            assert len(await list_statement_sites(session, "testrepo")) == 5
    finally:
        await engine.dispose()


_HANDED_ON = """\
async def rows_in(make, col, values):
    rows = []
    for chunk in values:
        rows += (await make().in_(col, chunk).execute()).data or []
    return rows


async def owners(client, ids):
    return await rows_in(
        lambda: client.table("installs").select("id, user_id").eq("app_id", "bot"), "id", ids
    )


def later(client):
    return keep(lambda: client.table("installs").select("id, user_id").eq("app_id", "bot"))
"""


def test_a_builder_handed_to_a_helper_that_runs_it_takes_the_helpers_filters() -> None:
    by_line = {s.line: s for s in read_python_sites({"app/q.py": _HANDED_ON})}
    # The helper adds ``id IN (...)``: a statement without it is not this site's.
    assert by_line[10].filters == Columns(frozenset({"app_id", "id"}))
    # A helper the index cannot read may filter it any way.
    assert by_line[15].filters == Columns(frozenset({"app_id"}), closed=False)


_HANDED_ON_UNSURE = """import asyncio


async def rows_in(make, col, values):
    if not values:
        return await asyncio.gather((lambda: make().execute())())
    return (await make().in_(col, values).execute()).data


async def sorted_in(make, col, values):
    return (await make().in_(col, values).order(col).execute()).data


async def owners(client, ids):
    return await rows_in(lambda: client.table("a").select("id").eq("k", 1), "id", ids)


async def ordered(client, ids):
    return await sorted_in(lambda: client.table("b").select("id").eq("k", 1), "id", ids)


async def given(client, ids, rows_in):
    return await rows_in(lambda: client.table("c").select("id").eq("k", 1), "id", ids)
"""


def test_a_helper_that_may_run_the_builder_otherwise_leaves_it_open() -> None:
    by_name = {s.name: s for s in read_python_sites({"app/q.py": _HANDED_ON_UNSURE})}
    # Run once more without the filter, ordered too, or a helper the caller passes in.
    for table in ("a", "b", "c"):
        assert by_name[table].filters == Columns(frozenset({"k"}), closed=False)


_LOCAL_SELECT = """FIELDS = "id, name"


async def walrus(client, pick):
    if (cols := pick()):
        return await client.table("r").select(cols).execute()


async def unpacked(client, pick):
    cols = "id"
    cols, n = pick()
    return await client.table("s").select(cols).execute()


async def shadowed(client, FIELDS):
    return await client.table("t").select(FIELDS).execute()


async def module_named(client, fields):
    return await client.table("u").select(fields.COLS).execute()
"""


def test_a_select_of_a_local_or_parameter_reads_no_columns() -> None:
    texts = {
        "app/q.py": "from app import fields\n" + _LOCAL_SELECT,
        "app/fields.py": 'COLS = "id"\n',
    }
    for site in read_python_sites(texts):
        assert site.columns is None and site.clauses.star is None


def test_the_repos_top_level_alone_does_not_settle_a_shared_import_name() -> None:
    texts = {
        "config.py": 'SQL = "SELECT id FROM a"\n',
        "backend/config.py": 'SQL = "SELECT id FROM b"\n',
        "worker/job.py": "from config import SQL\n\n\ndef run(conn):\n    return conn.execute(SQL)\n",
    }
    assert not [s for s in read_python_sites(texts) if s.file_path == "worker/job.py"]


def test_a_shared_import_name_another_package_star_imports_stays_unresolved() -> None:
    texts = {
        "api/queries/__init__.py": 'SQL = "SELECT id FROM a"\n',
        "worker/queries/__init__.py": "from worker.shared import *\n",
        "api/job.py": "from queries import SQL\n\n\ndef run(conn):\n    return conn.execute(SQL)\n",
    }
    assert not [s for s in read_python_sites(texts) if s.file_path == "api/job.py"]


_TWO_ON_A_LINE = """
from repowise.core.workspace.statement_sites import read_sites

SRC = '''from sqlalchemy import select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

class Base(DeclarativeBase): pass

class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]

def both(s):
    return s.scalars(select(User.id)).all(), s.scalars(select(User.name)).all()
'''
for s in read_sites({"app.py": SRC}):
    if s.via == "model":
        print("site", s.line, s.name, s.verb, sorted(s.columns.required | s.columns.optional))
"""


def _sites_under_seed(seed: str) -> list[str]:
    out = subprocess.run(
        [sys.executable, "-c", _TWO_ON_A_LINE],
        env={**os.environ, "PYTHONHASHSEED": seed},
        capture_output=True,
        text=True,
        check=True,
    )
    return [line for line in out.stdout.splitlines() if line.startswith("site ")]


def test_sites_on_one_line_do_not_depend_on_the_hash_seed() -> None:
    first = _sites_under_seed("0")
    assert len(first) == 2
    assert _sites_under_seed("4") == first


_LOAD = SiteRelationship("app.py::User::posts")


@pytest.mark.parametrize(
    ("base", "other"),
    [
        ({}, {"channel": "postgrest"}),
        ({}, {"name": ""}),
        ({}, {"verb": ""}),
        ({}, {"symbol_id": "app.py::f"}),
        ({}, {"schema": "app"}),
        ({}, {"columns": Columns(frozenset({"id"}))}),
        ({}, {"filters": Columns(frozenset({"id"}))}),
        ({}, {"clauses": Clauses(star=True)}),
        ({"relationship": _LOAD}, {"relationship": replace(_LOAD, loads=frozenset({"id"}))}),
    ],
)
def test_only_equal_sites_tie(base: dict[str, object], other: dict[str, object]) -> None:
    site = StatementSite("app.py", 1, "sql", "table", None, None, "model", **base)
    changed = replace(site, **other)
    assert sorted([site, changed], key=_site_order) == sorted([changed, site], key=_site_order)


def test_a_label_is_no_statement_and_glued_sql_still_is() -> None:
    source = """
def label(router, name):
    router.put(summary="Update an existing API")
    log("update user " + name)
    show("Select an item from the menu")


def store(conn, order):
    conn.execute("select u.id from users u " + "where u.name = %s")
    conn.execute("select id from carts c " + "where c.total > 0")
    conn.execute("SELECT id FROM items i " + order)
    conn.execute("delete from roles " + order)
"""
    sites = read_python_sites({"app/api.py": source})
    assert sorted((s.verb, s.name) for s in sites) == [
        ("delete", "roles"),
        ("select", "carts"),
        ("select", "items"),
        ("select", "users"),
    ]


def test_a_function_is_found_in_every_block_that_can_hold_one() -> None:
    source = """
if A:
    def in_if(): pass
else:
    def in_else(): pass
for _ in B:
    async def in_for(): pass
while C:
    def in_while(): pass
with D:
    def in_with(): pass
try:
    def in_try(): pass
except E:
    def in_except(): pass
finally:
    def in_finally(): pass
match F:
    case 1:
        def in_case(): pass
class K:
    if G:
        def method(self):
            def inner(): return lambda: 0
"""
    mod = _parse("app/blocks.py", source)
    assert mod is not None
    assert [(f.qualname, f.in_class) for f in mod.functions] == [
        ("in_if", False),
        ("in_else", False),
        ("in_for", False),
        ("in_while", False),
        ("in_with", False),
        ("in_try", False),
        ("in_except", False),
        ("in_finally", False),
        ("in_case", False),
        ("K.method", True),
        ("K.method.inner", False),
    ]
    # Every node but the marks without a place (``ast.Load``, an operator).
    marks = (ast.expr_context, ast.operator, ast.cmpop, ast.boolop, ast.unaryop)
    pairs = [
        (c, p)
        for p in ast.walk(mod.tree)
        for c in ast.iter_child_nodes(p)
        if not isinstance(c, marks)
    ]
    assert list(mod.parents.items()) == list(dict(pairs).items())


def test_a_file_with_a_long_module_value_keeps_its_own_sites() -> None:
    text = "TOTAL = " + " + ".join(["x"] * 1100)
    text += '\n\n\ndef purge(conn):\n    conn.execute("DELETE FROM carts")\n'
    before = sys.getrecursionlimit()
    sys.setrecursionlimit(1000)  # another test in this process may have raised it
    try:
        assert [s.name for s in read_python_sites({"app/long.py": text})] == ["carts"]
    finally:
        sys.setrecursionlimit(before)
