"""Production statements and site-less query counts join through the stored statement sites."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from repowise.core.evidence import EVIDENCE_FORMAT, parse_evidence
from repowise.core.evidence.ingest import entry_paths, join_entries
from repowise.core.evidence.statement_join import Columns, StatementSite
from repowise.core.persistence import create_session_factory, get_session
from repowise.core.persistence.crud import replace_statement_sites, stamp_sites_fingerprint
from repowise.core.persistence.database import create_engine
from repowise.core.persistence.models import (
    EvidenceStatementStats,
    StatementSiteRow,
    StatementSitesStamp,
)
from tests.unit.cli.test_evidence_cmd import _git_repo, _index
from tests.unit.evidence.test_add import _ingest

_RPC = (
    'WITH pgrst_source AS (SELECT "pgrst_call".* FROM (SELECT $1 AS json_data) pgrst_payload, '
    'LATERAL (SELECT "p_search" FROM json_to_record(pgrst_payload.json_data) AS _("p_search" text) '
    'LIMIT $2) pgrst_body , LATERAL "public"."search_repos"("p_search" := pgrst_body."p_search") '
    "pgrst_call) SELECT $3::bigint AS total_result_set, pg_catalog.count(_postgrest_t) AS page_total"
)

SITES = [
    StatementSite(
        "src/app.py", 1, "postgrest", "rpc", "search_repos", "call", "literal",
        symbol_id="src/app.py::build", columns=Columns(frozenset({"p_search"})),
    ),
    StatementSite("src/edited.py", 1, "postgrest", "table", "events", "insert", "literal", symbol_id="src/edited.py::f"),
    StatementSite("src/app.py", 2, "postgrest", "table", "events", "insert", "literal", symbol_id="src/app.py::build"),
    StatementSite("db/cron.sql", 3, "sql", "rpc", "refresh_summary", "call", "schedule"),
]  # fmt: skip


def _statements() -> str:
    return json.dumps(
        {
            "format": EVIDENCE_FORMAT,
            "kind": "statement_stats",
            "statements": [
                {"statement_fp": "1" * 16, "query": _RPC, "calls": 50, "total_ms": 900.0},
                {"statement_fp": "2" * 16, "query": "select public.refresh_summary()", "calls": 2},
                {
                    "statement_fp": "3" * 16,
                    "query": 'INSERT INTO "public"."events"("a") VALUES ($1)',
                    "calls": 9,
                },
                {"statement_fp": "4" * 16, "query": "select 1", "calls": 1},
            ],
        }
    )


def test_each_statement_names_its_function_or_says_why_not(monkeypatch) -> None:
    from repowise.core.evidence import format_v1

    # A cap shorter than the statement: the join still reads the whole text.
    monkeypatch.setattr(format_v1, "STATEMENT_TEXT_MAX", 200)
    doc = parse_evidence(_statements())
    joined = join_entries(doc, {}, {}, frozenset(), SITES)
    by_fp = {r["statement_fp"]: r for r in joined.rows}
    # The function name sits past the 200 characters stored; the join reads it all.
    assert (
        len(by_fp["1" * 16]["query_text"]) == 200
        and "search_repos" not in by_fp["1" * 16]["query_text"]
    )
    assert (by_fp["1" * 16]["symbol_id"], by_fp["1" * 16]["issuer"]) == (
        "src/app.py::build",
        "function",
    )
    assert (by_fp["2" * 16]["symbol_id"], by_fp["2" * 16]["issuer"]) == (None, "database_schedule")
    # Plain SQL text: neither client call issued it.
    assert (by_fp["3" * 16]["symbol_id"], by_fp["3" * 16]["issuer"]) == (None, None)
    # The one site that sends it, and whether a call can carry many items.
    assert (by_fp["1" * 16]["site_line"], by_fp["1" * 16]["batched"]) == (1, False)
    assert (by_fp["2" * 16]["site_line"], by_fp["2" * 16]["batched"]) == (None, False)
    # Two sites of one function could send it: which line is unknown.
    twice = [*SITES, StatementSite(
        "src/app.py", 5, "postgrest", "rpc", "search_repos", "call", "literal",
        symbol_id="src/app.py::build",
    )]  # fmt: skip
    again = {r["statement_fp"]: r for r in join_entries(doc, {}, {}, frozenset(), twice).rows}
    assert (again["1" * 16]["issuer"], again["1" * 16]["site_line"]) == ("function", None)
    assert joined.matched == 4 and not joined.skipped
    assert joined.unlinked == {"database_schedule": 1, "no_statement_site": 2}
    assert "shape_text" not in by_fp["1" * 16]


def _queries(*entries: dict) -> str:
    return json.dumps(
        {
            "format": EVIDENCE_FORMAT,
            "kind": "query_count",
            "commit_sha": "a" * 40,
            "queries": list(entries),
        }
    )


def test_a_query_count_with_no_call_site_takes_the_one_function_that_issues_it() -> None:
    doc = parse_evidence(
        _queries(
            {
                "scope": {"kind": "test", "id": "t1", "items": 10},
                "query": _RPC,
                "statement_fp": "0123456789abcdef",
                "count": 11,
            },
            {
                "scope": {"kind": "test", "id": "t2"},
                "statement_fp": "0123456789abcdef",
                "count": 3,
                "query": 'WITH pgrst_source AS (INSERT INTO "public"."events"("a") SELECT 1) SELECT $1',
            },
            {"scope": {"kind": "test", "id": "t3"}, "statement_fp": "0123456789abcdef", "count": 3},
        )
    )
    # No site and no text: nothing to join, as before.
    assert doc.skipped == {"no_path": 1}
    assert entry_paths(doc) == set()
    joined = join_entries(doc, {}, {}, frozenset(), SITES)
    assert [(r["scope_id"], r["site_symbol_id"], r["site_line"]) for r in joined.rows] == [
        ("t1", "src/app.py::build", 1)
    ]
    # Two functions insert into events: never one picked.
    assert joined.skipped == {"ambiguous_statement": 1}
    # A file that changed since the measured commit is not trusted.
    dirty = join_entries(doc, {}, {}, frozenset({"src/app.py"}), SITES)
    assert dirty.skipped == {"ambiguous_statement": 1, "dirty_file": 1}


@pytest.fixture
def indexed(tmp_path: Path) -> Path:
    _git_repo(tmp_path)
    _index(tmp_path)

    async def store_sites() -> None:
        engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                await replace_statement_sites(session, "r1", SITES, "fp")
        finally:
            await engine.dispose()

    asyncio.run(store_sites())
    return tmp_path


@pytest.mark.parametrize("stamp", ["never read", "last read failed"])
def test_a_statement_is_not_said_to_have_no_site_when_the_sites_were_not_read(
    indexed: Path, stamp: str
) -> None:
    async def unread() -> None:
        engine = create_engine(f"sqlite+aiosqlite:///{indexed / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                if stamp == "never read":
                    await session.execute(delete(StatementSiteRow))
                    await session.execute(delete(StatementSitesStamp))
                else:  # the rows of the read before are kept
                    await stamp_sites_fingerprint(session, "r1", None)
        finally:
            await engine.dispose()

    read = _ingest(indexed, _statements().encode(), workload="prod db", workload_class=None)
    assert read["unlinked"] == {"database_schedule": 1, "no_statement_site": 2}
    assert "statement_sites_not_read" not in [w["code"] for w in read["warnings"]]

    asyncio.run(unread())
    payload = _ingest(indexed, _statements().encode(), workload="prod db", workload_class=None)
    assert payload["stored"] and not payload["restamped"]
    assert payload["unlinked"] == (
        {"sites_not_read": 4}
        if stamp == "never read"
        else {"database_schedule": 1, "sites_not_read": 2}
    )
    (warning,) = [w for w in payload["warnings"] if w["code"] == "statement_sites_not_read"]
    assert "repowise update" in warning["remedy"]

    query = {
        "scope": {"kind": "test", "id": "t1"},
        "query": "select 1",
        "statement_fp": "0123456789abcdef",
        "count": 1,
    }
    refused = _ingest(indexed, _queries(query).encode(), workload="ci", workload_class="unit_test")
    assert refused["stored"] is False
    assert refused["skipped"] == {"sites_not_read": 1}
    assert "statement_sites_not_read" in [w["code"] for w in refused["warnings"]]


def test_evidence_add_stores_the_issuing_function_and_what_the_join_found(indexed) -> None:
    payload = _ingest(indexed, _statements().encode(), workload="prod db", workload_class=None)
    assert payload["stored"] is True

    async def rows() -> list:
        engine = create_engine(f"sqlite+aiosqlite:///{indexed / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                result = await session.execute(select(EvidenceStatementStats))
                return list(result.scalars())
        finally:
            await engine.dispose()

    stored = {
        r.statement_fp: (r.symbol_id, r.issuer, r.site_line, r.batched) for r in asyncio.run(rows())
    }
    assert stored == {
        "1" * 16: ("src/app.py::build", "function", 1, False),
        "2" * 16: (None, "database_schedule", None, False),
        "3" * 16: (None, None, None, False),
        "4" * 16: (None, None, None, False),
    }


def test_statements_added_again_after_the_sites_are_read_again_join_afresh(indexed) -> None:
    first = _ingest(indexed, _statements().encode(), workload="prod db", workload_class=None)
    assert first["restamped"] is False
    again = _ingest(indexed, _statements().encode(), workload="prod db", workload_class=None)
    assert again["restamped"] is True

    async def reread_sites() -> None:
        engine = create_engine(f"sqlite+aiosqlite:///{indexed / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                await replace_statement_sites(session, "r1", SITES, "fp2")
        finally:
            await engine.dispose()

    # Same commit, sites read by another version (``repowise update``): new rows, not a restamp.
    asyncio.run(reread_sites())
    third = _ingest(indexed, _statements().encode(), workload="prod db", workload_class=None)
    assert third["restamped"] is False


def test_a_statement_a_relationships_load_alone_sends_is_kept_for_the_relationship() -> None:
    from repowise.core.evidence.statement_join import SiteRelationship

    key = "src/models.py::Project::versions"
    load = StatementSite(
        "src/models.py", 9, "sql", "table", "versions", "select", "lazy",
        columns=Columns(frozenset({"id", "project_id"}), frozenset(), False),
        relationship=SiteRelationship(
            key, key_filter=Columns(frozenset({"project_id"})), loads=frozenset({"id", "project_id"})
        ),
    )  # fmt: skip
    doc = parse_evidence(
        json.dumps(
            {
                "format": EVIDENCE_FORMAT,
                "kind": "statement_stats",
                "statements": [
                    {
                        "statement_fp": "5" * 16,
                        "query": "SELECT versions.id, versions.project_id FROM versions "
                        "WHERE $1::INTEGER = versions.project_id",
                        "calls": 900,
                    }
                ],
            }
        )
    )
    joined = join_entries(doc, {}, {}, frozenset(), [*SITES, load])
    (row,) = joined.rows
    assert (row["symbol_id"], row["issuer"], row["site_line"]) == (key, "relationship", None)
    assert joined.unlinked == {"relationship": 1}
