"""The statement-site join: a normalized statement's shape, and the one function that issues it."""

from __future__ import annotations

from dataclasses import replace

import pytest

from repowise.core.evidence.statement_join import (
    Clauses,
    Columns,
    StatementShape,
    StatementSite,
    batched_statement,
    match_statement,
    statement_shape,
)

# pg_stat_statements text as PostgREST sends it (values already $n).
_RPC = (
    'WITH pgrst_source AS (SELECT "pgrst_call".* FROM (SELECT $1 AS json_data) pgrst_payload, '
    'LATERAL (SELECT "p_search", "p_limit" FROM json_to_record(pgrst_payload.json_data) AS '
    '_("p_search" text, "p_limit" integer) LIMIT $2) pgrst_body , LATERAL '
    '"public"."search_repos"("p_search" := pgrst_body."p_search", "p_limit" := '
    'pgrst_body."p_limit") pgrst_call) SELECT $3::bigint AS total_result_set'
)
_INSERT = (
    'WITH pgrst_source AS (INSERT INTO "public"."events"("event", "user_id") SELECT '
    '"pgrst_body"."event", "pgrst_body"."user_id" FROM (SELECT $1 AS json_data) pgrst_payload, '
    'LATERAL (SELECT "event", "user_id" FROM json_to_record(pgrst_payload.json_data) AS '
    '_("event" text, "user_id" uuid) ) pgrst_body RETURNING $2) SELECT $3'
)
_DELETE = (
    'WITH pgrst_source AS (DELETE FROM "public"."pages" WHERE "public"."pages"."snapshot_id" = $1 '
    'AND "public"."pages"."path" <= $2 RETURNING $3) SELECT $4 AS total_result_set'
)
_SELECT = (
    'WITH pgrst_source AS ( SELECT "public"."snapshots"."short_id" FROM "public"."snapshots" '
    'WHERE "public"."snapshots"."repo_id" = $1 AND "public"."snapshots"."reaped_at" IS NULL '
    'ORDER BY "public"."snapshots"."completed_at" DESC LIMIT $2 OFFSET $3 ) SELECT $4'
)


@pytest.mark.parametrize(
    ("text", "shape"),
    [
        (
            _RPC,
            StatementShape(
                "postgrest", "call", "search_repos", "public", frozenset({"p_search", "p_limit"})
            ),
        ),
        (
            _INSERT,
            StatementShape(
                "postgrest", "insert", "events", "public", frozenset({"event", "user_id"})
            ),
        ),
        (
            _DELETE,
            StatementShape(
                "postgrest", "delete", "pages", "public", None, frozenset({"snapshot_id", "path"})
            ),
        ),
        (
            _SELECT,
            StatementShape(
                "postgrest",
                "select",
                "snapshots",
                "public",
                frozenset({"short_id"}),
                frozenset({"repo_id", "reaped_at"}),
            ),
        ),
        (
            'WITH pgrst_source AS (SELECT "pgrst_call".* FROM "public"."bands"() pgrst_call) SELECT $1',
            StatementShape("postgrest", "call", "bands", "public", frozenset()),
        ),
        (
            "select public.refresh_summary()",
            StatementShape("sql", "call", "refresh_summary", "public"),
        ),
        (
            "SELECT users.id, users.name FROM users WHERE users.id = $1",
            StatementShape(
                "sql",
                "select",
                "users",
                None,
                frozenset({"id", "name"}),
                frozenset({"id"}),
                column_key="id",
            ),
        ),
        (
            "update accounts set plan = $1, seats = $2 where id = $3",
            StatementShape(
                "sql", "update", "accounts", None, frozenset({"plan", "seats"}), frozenset({"id"})
            ),
        ),
        (
            "INSERT INTO t (a, b) VALUES ($1, $2) ON CONFLICT DO NOTHING",
            StatementShape("sql", "insert", "t", None, frozenset({"a", "b"})),
        ),
    ],
)
def test_a_statement_reads_as_its_verb_table_columns_and_filters(text, shape) -> None:
    # Clauses have their own test below.
    assert replace(statement_shape(text), clauses=Clauses()) == shape


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        "SET statement_timeout = ?",
        "WITH x AS (SELECT 1) SELECT * FROM x",  # a CTE that is not PostgREST's
        "SELECT count(*) FROM (SET x) s",  # a subquery that is no select
        # Cut short before the function's name: nothing to join, never a guess.
        'WITH pgrst_source AS (SELECT "pgrst_call".* FROM (SELECT $1 AS json_data) pgrst_payload, LA',
    ],
)
def test_a_statement_this_cannot_read_has_no_shape(text) -> None:
    assert statement_shape(text) is None


def test_a_cut_statement_says_nothing_of_its_filters() -> None:
    cut = statement_shape(
        'WITH pgrst_source AS (DELETE FROM "public"."pages" WHERE "public"."pages"."a" = $1 AND'
    )
    assert cut is not None and (cut.verb, cut.name, cut.filters) == ("delete", "pages", None)
    # A column list the cut leaves open is unknown, not short.
    insert = statement_shape('INSERT INTO "public"."events"("event", "user_')
    assert insert is not None and insert.columns is None


def _site(
    symbol: str | None,
    *,
    name: str | None = "events",
    verb: str | None = "insert",
    channel: str = "postgrest",
    target: str = "table",
    via: str = "literal",
    columns: Columns | None = None,
    filters: Columns | None = None,
    clauses: Clauses | None = None,
) -> StatementSite:
    return StatementSite(
        file_path="app/x.py",
        line=1,
        channel=channel,
        target=target,
        name=name,
        verb=verb,
        via=via,
        symbol_id=symbol,
        columns=columns,
        filters=filters,
        clauses=clauses,
    )


def test_one_function_issuing_the_statement_is_named() -> None:
    shape = statement_shape(_INSERT)
    sites = [
        _site("app/x.py::record", columns=Columns(frozenset({"event", "user_id"}))),
        _site("app/x.py::record"),  # the same function again: still one
        _site("app/y.py::read", verb="select"),
        _site("app/z.py::other", name="other_table"),
    ]
    match = match_statement(shape, sites)
    assert (match.issuer, match.symbol_id) == ("function", "app/x.py::record")


def test_two_functions_that_could_issue_it_name_none() -> None:
    shape = statement_shape(_INSERT)
    match = match_statement(shape, [_site("a.py::one"), _site("b.py::two")])
    assert (match.issuer, match.symbol_id, match.reason) == (
        "ambiguous",
        None,
        "ambiguous_statement",
    )


def test_columns_and_filters_that_contradict_the_statement_rule_a_site_out() -> None:
    shape = statement_shape(_INSERT)
    sites = [
        _site("a.py::write_events", columns=Columns(frozenset({"event", "user_id"}))),
        # Always sends a column the statement lacks.
        _site("b.py::write_audit", columns=Columns(frozenset({"event", "actor"}), closed=False)),
        # Sends only these, and the statement has one more.
        _site("c.py::write_bare", columns=Columns(frozenset({"event"}))),
    ]
    assert match_statement(shape, sites).symbol_id == "a.py::write_events"

    delete = statement_shape(_DELETE)
    drains = [
        _site(
            "a.py::drain",
            name="pages",
            verb="delete",
            filters=Columns(frozenset({"snapshot_id"}), closed=False),
        ),
        _site(
            "b.py::purge", name="pages", verb="delete", filters=Columns(frozenset({"snapshot_id"}))
        ),
    ]
    assert match_statement(delete, drains).symbol_id == "a.py::drain"


def test_a_site_whose_table_is_only_known_at_run_time_keeps_the_join_open() -> None:
    shape = statement_shape(_INSERT)
    runtime = _site("h.py::save_any", name=None, via="runtime")
    match = match_statement(shape, [_site("a.py::write"), runtime])
    assert match.issuer == "ambiguous"
    # Alone too: it may be the issuer, never a guess.
    assert match_statement(shape, [runtime]).issuer == "ambiguous"


_PLATFORM_STATEMENTS = [
    ("SELECT objects.name FROM storage.objects WHERE bucket_id = $1 AND name = $2", "objects"),
    ('select "id", "public" from "storage"."buckets" where "id" = $1', "buckets"),
]


@pytest.mark.parametrize(("text", "table"), _PLATFORM_STATEMENTS)
def test_a_platform_schema_statement_is_never_ambiguous_for_a_runtime_site(text, table) -> None:
    shape = statement_shape(text)
    runtime = _site("app/db.py::fetch_rows", name=None, verb="select", channel="sql", via="sql")
    match = match_statement(shape, [runtime])
    assert match.issuer is None
    assert match.sites == ()


@pytest.mark.parametrize(("text", "table"), _PLATFORM_STATEMENTS)
def test_a_named_site_still_joins_a_platform_schema_statement(text, table) -> None:
    shape = statement_shape(text)
    named = replace(
        _site("app/db.py::read_storage", name=table, verb="select", channel="sql", via="sql"),
        schema="storage",
    )
    match = match_statement(shape, [named])
    assert match.issuer == "function"
    assert match.symbol_id == "app/db.py::read_storage"


def test_a_statement_with_no_schema_still_meets_a_runtime_site() -> None:
    shape = statement_shape("SELECT id FROM events WHERE id = $1")
    runtime = _site("app/db.py::fetch_rows", name=None, verb="select", channel="sql", via="sql")
    assert match_statement(shape, [runtime]).issuer == "ambiguous"


def test_postgrest_text_never_joins_a_literal_sql_site_and_back() -> None:
    sql_site = _site("a.py::raw", channel="sql")
    assert match_statement(statement_shape(_INSERT), [sql_site]).issuer is None
    plain = statement_shape("insert into events (event, user_id) values ($1, $2)")
    assert match_statement(plain, [_site("b.py::client")]).issuer is None
    assert match_statement(plain, [sql_site]).symbol_id == "a.py::raw"


def test_a_statement_only_a_database_schedule_runs_says_so() -> None:
    shape = statement_shape("select public.refresh_summary()")
    cron = _site(
        None, name="refresh_summary", verb="call", channel="sql", target="rpc", via="schedule"
    )
    match = match_statement(shape, [cron])
    assert (match.issuer, match.symbol_id, match.reason) == (
        "database_schedule",
        None,
        "database_schedule",
    )
    # A function that runs the same SQL too: no single answer.
    code = _site(
        "a.py::refresh", name="refresh_summary", verb="call", channel="sql", target="rpc", via="sql"
    )
    assert match_statement(shape, [cron, code]).issuer == "ambiguous"
    # The client's call is PostgREST text: the schedule's plain text is not it.
    client = _site("b.py::refresh", name="refresh_summary", verb="call", target="rpc")
    assert match_statement(shape, [cron, client]).issuer == "database_schedule"


def test_an_rpc_with_optional_arguments_matches_each_call_shape() -> None:
    site = _site(
        "app/explore.py::explore",
        name="search_repos",
        verb="call",
        target="rpc",
        columns=Columns(frozenset({"p_search"}), frozenset({"p_limit", "p_min"})),
    )
    assert match_statement(statement_shape(_RPC), [site]).symbol_id == "app/explore.py::explore"
    narrow = Columns(frozenset({"p_search"}))
    assert (
        match_statement(
            statement_shape(_RPC),
            [_site("x", name="search_repos", verb="call", target="rpc", columns=narrow)],
        ).issuer
        is None
    )


def test_columns_round_trip_through_json() -> None:
    columns = Columns(frozenset({"a"}), frozenset({"b"}), closed=False)
    assert Columns.from_json(columns.as_json()) == columns
    assert Columns.from_json(None) is None


@pytest.mark.parametrize(
    ("text", "batched"),
    [
        # PostgREST: one object per call, or a row list.
        ('WITH pgrst_source AS (INSERT INTO "public"."t"("a") SELECT "pgrst_body"."a" FROM '
         "(SELECT $1 AS json_data) pgrst_payload, LATERAL (SELECT \"a\" FROM "
         'json_to_record(pgrst_payload.json_data) AS _("a" text)) pgrst_body', False),
        ('WITH pgrst_source AS (INSERT INTO "public"."t"("a") SELECT "pgrst_body"."a" FROM '
         "(SELECT $1 AS json_data) pgrst_payload, LATERAL (SELECT \"a\" FROM "
         'json_to_recordset(pgrst_payload.json_data) AS _("a" text)) pgrst_body', True),
        ('SELECT "a" FROM "public"."t" WHERE "public"."t"."id" = ANY ($1)', True),
        ("UPDATE t SET a = $1 WHERE id IN ($2, $3)", True),
        ("INSERT INTO t (a, b) VALUES ($1, $2), ($3, $4)", True),
        ("INSERT INTO t (a, b) VALUES ($1, $2)", False),
        ("INSERT INTO t (a, b) VALUES ($1, now()), ($2, now())", True),
        ("INSERT INTO t (a) SELECT * FROM unnest($1::text[])", True),
        ("INSERT INTO t (a) SELECT x->>? FROM jsonb_array_elements($1) x", True),
        ("INSERT INTO t (a) SELECT a FROM jsonb_to_recordset($1) AS _(a text)", True),
        ("INSERT INTO t (a, b) VALUES ($1, now())", False),
        # A keyset page or an inequality reads many rows per call.
        ("SELECT id FROM orders WHERE id > $1 ORDER BY id LIMIT $2", True),
        ('SELECT "a" FROM "t" WHERE "t"."repo_id" = $1 AND "t"."n" <> $2', True),
        # A JSON path operator is no comparison.
        ('SELECT "t"."p"->$1 AS "x" FROM "t" WHERE "t"."id" = $2', False),
        ("SELECT a FROM t WHERE id = $1", False),
        (None, None),
        ("", None),
    ],
)  # fmt: skip
def test_a_statement_that_can_carry_many_items_reads_as_batched(text, batched) -> None:
    assert batched_statement(text) is batched


_TAIL = " SELECT $5::bigint AS total_result_set, pg_catalog.count(_postgrest_t) AS page_total"
_LATEST = (
    'WITH pgrst_source AS ( SELECT "public"."snapshots"."short_id" FROM "public"."snapshots" '
    'WHERE "public"."snapshots"."repo_id" = $1 ORDER BY "public"."snapshots"."created_at" DESC '
    'NULLS LAST, "public"."snapshots"."id" ASC LIMIT $2 OFFSET $3 )' + _TAIL
)
_COUNTED = (
    'WITH pgrst_source AS ( SELECT "public"."snapshots"."id" FROM "public"."snapshots" '
    'WHERE "public"."snapshots"."repo_id" = $1 LIMIT $2 OFFSET $3 ) , pgrst_source_count AS '
    '(SELECT $4 FROM "public"."snapshots" WHERE "public"."snapshots"."repo_id" = $5) SELECT '
    "(SELECT pg_catalog.count(*) FROM pgrst_source_count) AS total_result_set"
)
_UPSERT = (
    'WITH pgrst_source AS (INSERT INTO "public"."events"("event") SELECT "pgrst_body"."event" '
    'FROM (SELECT $1 AS json_data) pgrst_payload, LATERAL (SELECT "event" FROM '
    'json_to_record(pgrst_payload.json_data) AS _("event" text) ) pgrst_body '
    'ON CONFLICT("event") DO UPDATE SET "event" = EXCLUDED."event" RETURNING "public"."events".*)'
    " SELECT $2"
)


@pytest.mark.parametrize(
    ("text", "clauses"),
    [
        (_LATEST, Clauses(star=False, order=("created_at", "id"), counted=False)),
        (
            'WITH pgrst_source AS ( SELECT "public"."t".* FROM "public"."t" WHERE '
            '"public"."t"."a" = $1 LIMIT $2 OFFSET $3 )' + _TAIL,
            Clauses(star=True, order=(), counted=False),
        ),
        (_COUNTED, Clauses(star=False, order=(), counted=True)),
        # A column of that name is no count.
        (
            'WITH pgrst_source AS ( SELECT "public"."t"."pgrst_source_count" FROM "public"."t" '
            "LIMIT $1 OFFSET $2 )" + _TAIL,
            Clauses(star=False, order=(), counted=False),
        ),
        # Masked from the raw text, return=minimal reads ``RETURNING ?``.
        (
            'WITH pgrst_source AS (DELETE FROM "public"."pages" WHERE "public"."pages"."a" = ? '
            "RETURNING ?) SELECT ?",
            Clauses(returns=False),
        ),
        # An order on a JSON path is no column the code names.
        (
            'WITH pgrst_source AS ( SELECT "public"."t"."a" FROM "public"."t" ORDER BY '
            '"public"."t"."data"->>$1 ASC LIMIT $2 OFFSET $3 )' + _TAIL,
            Clauses(star=False, order=None, counted=False),
        ),
        # Cut short: the list may go on, and whether it counted is unknown.
        (
            'WITH pgrst_source AS ( SELECT "public"."t"."a" FROM "public"."t" '
            'ORDER BY "public"."t"."a"',
            Clauses(star=False),
        ),
        (_INSERT, Clauses(upsert=None, returns=False)),
        # An embedded resource's ``*`` is not the table's.
        (
            'WITH pgrst_source AS ( SELECT "public"."t"."a", "t_b_1".* FROM "public"."t" '
            "LIMIT $1 OFFSET $2 )" + _TAIL,
            Clauses(star=False, order=(), counted=False),
        ),
        # Cut inside RETURNING: whether rows come back is unknown.
        (
            'WITH pgrst_source AS (DELETE FROM "public"."pages" WHERE "public"."pages"."a" = $1 '
            'RETURNING "public"."pa',
            Clauses(),
        ),
        (_UPSERT, Clauses(upsert=True, returns=True)),
        (_DELETE, Clauses(returns=False)),
        # An insert cut short before ON CONFLICT could still carry one.
        ('WITH pgrst_source AS (INSERT INTO "public"."events"("event") SELECT', Clauses()),
        # Literal SQL: only the form of its column list.
        (
            "SELECT a FROM t ORDER BY a",
            Clauses(star=False, derived=False, computed=False, width=1),
        ),
    ],
)
def test_a_postgrest_statement_reads_its_clauses(text, clauses) -> None:
    shape = statement_shape(text)
    assert shape is not None and shape.clauses == clauses


def _reader(
    symbol: str,
    *,
    order: tuple[str, ...] | None,
    columns: frozenset[str] | None = frozenset({"short_id"}),
    star: bool = False,
    name: str | None = "snapshots",
) -> StatementSite:
    return _site(
        symbol,
        name=name,
        verb="select",
        via="literal" if name else "runtime",
        columns=Columns(columns) if columns is not None else None,
        clauses=Clauses(star=star, order=order, counted=False),
    )


def test_clauses_settle_a_statement_several_functions_could_issue() -> None:
    shape = statement_shape(_LATEST)
    newest = _reader("a.py::newest", order=None)  # several .order() calls: unknown
    oldest = _reader("b.py::oldest", order=("created_at",))
    anyrow = _reader("c.py::any_row", order=())
    helper = _reader("d.py::_one", order=(), columns=None, name=None)  # table known at run time
    match = match_statement(shape, [newest, oldest, anyrow, helper])
    assert (match.issuer, match.symbol_id, match.sites) == ("function", "a.py::newest", (newest,))


def test_a_clause_either_side_does_not_know_rules_nothing_out() -> None:
    shape = statement_shape(_LATEST)
    other = _site("b.py::other", name="snapshots", verb="select")
    sites = [_reader("a.py::newest", order=None), other]
    match = match_statement(shape, sites)
    assert (match.issuer, match.sites) == ("ambiguous", tuple(sites))


def test_a_site_that_agrees_only_by_saying_nothing_names_no_one() -> None:
    # The one site left reads columns the index could not read: code outside
    # the index may send this statement, so the join stays open as it was.
    shape = statement_shape(_LATEST)
    sites = [
        _reader("a.py::newest", order=None, columns=None),
        _reader("b.py::oldest", order=("created_at",)),
    ]
    match = match_statement(shape, sites)
    assert (match.issuer, match.symbol_id, match.sites) == ("ambiguous", None, tuple(sites))
    # A select("*") vouches for a ``*`` statement, and only for one.
    star_text = _LATEST.replace('"snapshots"."short_id" FROM', '"snapshots".* FROM')
    star_sites = [_reader("a.py::newest", order=None, columns=None, star=True), sites[1]]
    assert match_statement(statement_shape(star_text), star_sites).symbol_id == "a.py::newest"
    explicit = [_reader("a.py::every_column", order=None, columns=None, star=True), sites[1]]
    assert match_statement(shape, explicit).issuer == "ambiguous"


def test_a_delete_vouches_with_its_whole_filter_only() -> None:
    shape = statement_shape(_DELETE)
    whole = Columns(frozenset({"snapshot_id", "path"}))

    def drain(symbol: str, returns: bool, filters: Columns) -> StatementSite:
        return _site(
            symbol, name="pages", verb="delete", filters=filters, clauses=Clauses(returns=returns)
        )

    full = drain("b.py::purge", True, whole)
    assert match_statement(shape, [drain("a.py::drain", False, whole), full]).symbol_id == (
        "a.py::drain"
    )
    open_filter = drain("a.py::drain", False, Columns(frozenset({"snapshot_id"}), closed=False))
    assert match_statement(shape, [open_filter, full]).issuer == "ambiguous"


def test_a_statement_the_join_already_settles_is_left_as_it_was() -> None:
    # One function, even with a clause that disagrees: the join named it before
    # clauses existed, and clauses only ever narrow an ambiguous one.
    shape = statement_shape(_LATEST)
    site = _reader("a.py::oldest", order=("created_at",))
    match = match_statement(shape, [site])
    assert (match.issuer, match.symbol_id, match.sites) == ("function", "a.py::oldest", (site,))


def test_clauses_round_trip_through_json() -> None:
    for clauses in (
        Clauses(star=True, order=("a", "b"), counted=False),
        Clauses(order=(), upsert=True, returns=False),
        Clauses(),
    ):
        assert Clauses.from_json(clauses.as_json()) == clauses
    assert Clauses.from_json(None) is None


def test_a_select_through_a_subquery_is_named_only_when_every_site_says_so() -> None:
    # ``cur.execute(f"SELECT count(*) FROM ({BASE}) s")`` reads as BASE's literal;
    # ``"SELECT %s FROM users" % cols`` says nothing of its form.
    statement = statement_shape("SELECT count(*) FROM (SELECT id, name FROM users WHERE active) s")
    unsaid = StatementSite(
        "q.py", 13, "sql", "table", "users", "select", "sql", "q.py::export",
        columns=Columns(frozenset({"s"}), closed=False),
    )  # fmt: skip
    assert match_statement(statement, [unsaid]).issuer == "ambiguous"
    counted = replace(
        unsaid,
        columns=None,
        clauses=Clauses(derived=True, computed=True, width=1),
        symbol_id="q.py::count_active",
    )
    assert match_statement(statement, [counted]).symbol_id == "q.py::count_active"
    assert (
        match_statement(
            statement, [counted, replace(unsaid, symbol_id="q.py::count_active")]
        ).issuer
        == "ambiguous"
    )


@pytest.mark.parametrize(
    ("text", "filters"),
    [
        # A subquery's own ORDER BY / LIMIT does not end the statement's WHERE,
        # and its conditions are not the statement's.
        (
            "SELECT a.id FROM a WHERE a.x = $1 AND a.y IN (SELECT b.id FROM b WHERE b.z = $2 "
            "ORDER BY b.q LIMIT $3) AND a.w > $4 ORDER BY a.id",
            {"x", "y", "w"},
        ),
        # A scalar subquery in the select list holds no condition of the statement's.
        ("SELECT a.id, (SELECT count(*) FROM b WHERE b.a_id = a.id) FROM a WHERE a.k = $1", {"k"}),
        ("SELECT a.id FROM a WHERE a.n NOT BETWEEN $1 AND $2", {"n"}),
        ("SELECT a.id FROM a WHERE (a.x = $1 OR NOT a.y IS NULL)", {"x", "y"}),
        ("SELECT a.id FROM a", set()),
        # Something other than a column first: the unread marker.
        ("SELECT a.id FROM a WHERE lower(a.name) = $1 AND a.k = $2", {"?", "k"}),
        ("SELECT p.id FROM p WHERE $1::INTEGER = p.project_id", {"?"}),
        ("SELECT a.id FROM a WHERE EXISTS (SELECT 1 FROM b WHERE b.a = a.id)", {"?"}),
        ("SELECT a.id FROM a WHERE a.x = $1 UNION SELECT b.id FROM b", {"?", "x"}),
        # A count around a query with no WHERE of its own: the subquery's.
        (
            "SELECT count(*) AS count_1 FROM (SELECT a.id AS a_id FROM a WHERE a.k = $1 "
            "ORDER BY a.id) AS anon_1",
            {"k"},
        ),
    ],
)
def test_filters_are_the_statements_own_where(text: str, filters: set[str]) -> None:
    shape = statement_shape(text)
    assert shape is not None
    assert shape.filters == frozenset(filters)


def test_a_postgrest_where_carries_no_unread_marker() -> None:
    shape = statement_shape(
        'WITH pgrst_source AS (SELECT "public"."t".* FROM "public"."t" '
        'WHERE to_tsvector("public"."t"."body") @@ $1) SELECT * FROM pgrst_source'
    )
    assert shape is not None and "?" not in (shape.filters or ())


def test_a_site_testing_exact_columns_never_agrees_with_an_unread_where() -> None:
    site = StatementSite(
        "q.py", 3, "sql", "table", "a", "select", "model", "q.py::by_k",
        columns=Columns(frozenset({"id"})), filters=Columns(frozenset({"k"})),
    )  # fmt: skip
    assert match_statement(statement_shape("SELECT a.id FROM a WHERE a.k = $1"), [site]).issuer
    unread = statement_shape("SELECT a.id FROM a WHERE a.k = $1 AND lower(a.n) = $2")
    assert match_statement(unread, [site]).issuer is None
    opened = replace(site, filters=Columns(frozenset({"k"}), closed=False))
    assert match_statement(unread, [opened]).symbol_id == "q.py::by_k"


@pytest.mark.parametrize(
    ("text", "filters"),
    [
        # A constant part (an empty ``in_()``, a folded ``and_(x, false())``):
        # SQLAlchemy dropped conditions the code names, so nothing is said.
        ("SELECT o.id FROM offers o WHERE offers.id IN (NULL) AND ($1 != $2)", None),
        ("SELECT o.id FROM offers o WHERE (offers.id NOT IN (NULL) OR (1 = 1))", None),
        ("SELECT t.id FROM t WHERE false AND t.shop_id = $1", None),
        # A quoted reserved word is a column.
        ('SELECT slots.id FROM slots WHERE slots."end" > $1::INTEGER', {"end"}),
        # Casts with a type modifier on a BETWEEN's second bound.
        ("SELECT t.id FROM t WHERE t.n BETWEEN $1::NUMERIC(10, 2) AND $2::NUMERIC(10, 2)", {"n"}),
        ("SELECT t.id FROM t WHERE t.ts > $1::TIMESTAMP WITH TIME ZONE AND t.k = $2", {"ts", "k"}),
        # A CASE's own comparisons are not the statement's conditions.
        ("SELECT t.id FROM t WHERE t.p = CASE WHEN (t.s = $1) THEN $2 ELSE $3 END", {"p"}),
        ("SELECT t.id FROM t WHERE t.p = CASE WHEN t.s = $1 AND t.z = $2 THEN $3 END", {"p"}),
        ("SELECT t.id FROM t WHERE t.n BETWEEN $1 AND $2 AND t.k = $3", {"n", "k"}),
        # A WHERE folded to constants says nothing.
        ("SELECT t.id FROM t WHERE false", None),
    ],
)
def test_filters_read_what_sqlalchemy_emits(text: str, filters: set[str] | None) -> None:
    shape = statement_shape(text)
    assert shape is not None
    assert shape.filters == (frozenset(filters) if filters is not None else None)


def test_an_unnamed_site_naming_the_platform_schema_still_meets_its_statements() -> None:
    shape = statement_shape(_PLATFORM_STATEMENTS[0][0])
    storage = replace(
        _site("app/db.py::fetch_rows", name=None, verb="select", channel="sql", via="sql"),
        schema="storage",
    )
    match = match_statement(shape, [storage])
    assert match.issuer == "ambiguous"
    assert match.sites == (storage,)
    # A site naming a different platform schema still does not.
    assert match_statement(shape, [replace(storage, schema="auth")]).issuer is None
@pytest.mark.parametrize(
    "text",
    [
        "SELECT set_config($1, $2, $3)",
        "SELECT pg_advisory_lock($1)",
        "select version()",
        "SELECT * FROM pg_advisory_lock($1)",
    ],
)
def test_a_postgres_function_drivers_call_themselves_is_no_statement(text: str) -> None:
    # psycopg runs ``SELECT set_config(...)`` when it opens a connection: a
    # repo function holding the same call never proves it sent this one.
    assert statement_shape(text) is None


def test_a_repo_function_of_its_own_is_still_a_call() -> None:
    shape = statement_shape("SELECT refresh_totals($1)")
    assert shape is not None and shape.name == "refresh_totals"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "SELECT `id` , `total` FROM `orders` WHERE `customer_id` = ?",
            StatementShape(
                "sql",
                "select",
                "orders",
                None,
                frozenset({"id", "total"}),
                frozenset({"customer_id"}),
                column_key="customer_id",
            ),
        ),
        (
            "UPDATE `orders` SET `status` = ?, `updated_at` = NOW() WHERE `id` = ?",
            StatementShape(
                "sql",
                "update",
                "orders",
                None,
                frozenset({"status", "updated_at"}),
                frozenset({"id"}),
            ),
        ),
        (
            "INSERT INTO `events` (`event`, `user_id`) VALUES (?, ?)",
            StatementShape("sql", "insert", "events", None, frozenset({"event", "user_id"})),
        ),
        (
            "SELECT `id` FROM `slots` WHERE `end` > ? AND `a` IN (?, ?)",
            StatementShape("sql", "select", "slots", None, frozenset({"id"}), frozenset({"end", "a"})),
        ),
    ],
)
def test_mysql_backticks_and_question_placeholders_parse_without_schema(
    text: str, expected: StatementShape
) -> None:
    shape = statement_shape(text)
    assert shape is not None
    assert replace(shape, clauses=Clauses()) == expected
