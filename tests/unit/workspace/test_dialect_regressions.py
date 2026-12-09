"""Per-dialect regression locks for contracts that were fabricated or lost.

The dialects under ``workspace/extractors/`` had no direct tests: coverage was
indirect, through ``test_contracts.py`` and ``test_extractor_traversal.py``
exercising the top-level extractors. Four defects reached the live workspace
artifact through that gap, and each one gets a test here that fails against the
pre-fix code:

1. ``@router.post("")`` on a prefixed router was invisible — the decorator
   regex required at least one path character. It cost 2 of the 3 real SSE
   endpoints in the hosted backend.
2. The extractors' own sources were scanned, so the example syntax in their
   docstrings became 14 live contracts (``topic::orders``, ``http::GET::/path``,
   ``grpc::AuthService/*``).
3. ``WITH ranked AS (...)`` reported a table named ``ranked`` — sqlglot models a
   CTE reference as a table.
4. A docstring reading "...update path..." / "...update would..." satisfied the
   SQL verb gate and became the tables ``path`` and ``would``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.workspace.extractors.base import (
    ScanContext,
    make_exclude_predicate,
)
from repowise.core.workspace.extractors.data import DataExtractor
from repowise.core.workspace.extractors.data.sql_strings import SqlStringsDialect
from repowise.core.workspace.extractors.http.fastapi import FastApiDialect
from repowise.core.workspace.extractors.http.jaxrs import JaxRsDialect


def _ctx(content: str, rel_path: str = "app/routers/chat.py") -> ScanContext:
    return ScanContext(
        repo_alias="backend", rel_path=rel_path, suffix=".py", content=content
    )


def _ids(contracts) -> set[str]:
    return {c.contract_id for c in contracts}


class TestFastApiEmptyPath:
    """Regression 1: ``@router.post("")`` mounted at a router prefix."""

    # Mirrors backend/app/routers/workspace_chat.py:34,162 and chat.py:49,352.
    SOURCE = '''
router = APIRouter(prefix="/snapshots/{snapshot_id}/chat", tags=["chat"])


@router.post("")
async def chat_message(request: Request) -> None:
    ...


@router.get("/conversations")
async def list_conversations() -> None:
    ...
'''

    def test_empty_path_route_is_extracted_at_the_router_prefix(self) -> None:
        ids = _ids(FastApiDialect().extract(_ctx(self.SOURCE)))
        assert "http::POST::/snapshots/{param}/chat" in ids

    def test_sibling_routes_still_extracted(self) -> None:
        ids = _ids(FastApiDialect().extract(_ctx(self.SOURCE)))
        assert "http::GET::/snapshots/{param}/chat/conversations" in ids

    def test_empty_path_without_a_prefix_contributes_nothing(self) -> None:
        # No prefix to stitch onto, so there is no path to record. Dropped by
        # build_provider_contract rather than silently becoming bare "/".
        src = '''
app = FastAPI()


@app.post("")
async def nothing() -> None:
    ...
'''
        assert FastApiDialect().extract(_ctx(src)) == []

    def test_non_router_decorator_is_not_a_route(self) -> None:
        # The empty-path relaxation must not turn every @x.get() into a route.
        src = '''
router = APIRouter(prefix="/api")


@cache.get("/not-a-route")
def cached() -> None:
    ...
'''
        assert FastApiDialect().extract(_ctx(src)) == []


class TestExtractorSelfExclusion:
    """Regression 2: the extractors' own example syntax became live contracts."""

    SELF_PATHS = (
        "packages/core/src/repowise/core/workspace/extractors/http/fastapi.py",
        "packages/core/src/repowise/core/workspace/extractors/http/mounts.py",
        "packages/core/src/repowise/core/workspace/extractors/topic/rabbitmq.py",
        "packages/core/src/repowise/core/workspace/extractors/grpc/python.py",
        "packages/core/src/repowise/core/workspace/extractors/data/sql_strings.py",
    )

    def test_extractor_sources_are_skipped(self) -> None:
        skip = make_exclude_predicate()
        for path in self.SELF_PATHS:
            assert skip(path), path

    def test_the_rest_of_the_workspace_package_is_still_scanned(self) -> None:
        # The exclusion is the extractors tree only, not workspace/ at large.
        skip = make_exclude_predicate()
        assert not skip("packages/core/src/repowise/core/workspace/contracts.py")

    def test_ordinary_source_is_unaffected(self) -> None:
        skip = make_exclude_predicate()
        assert not skip("app/routers/chat.py")
        assert not skip("src/lib/api/client.ts")

    def test_user_supplied_globs_still_apply(self) -> None:
        skip = make_exclude_predicate(("vendor/*",))
        assert skip("vendor/thing.py")
        assert not skip("app/thing.py")

    def test_dotnet_test_projects_are_skipped(self) -> None:
        # A .NET test project is a sibling directory named after the project
        # it tests, not a `tests/` tree. Its HTTP calls and published messages
        # became producers and consumers linked across repos (#2808).
        skip = make_exclude_predicate()
        assert skip("Foo.Worker.Tests/OrderPlacedTests.cs")
        assert skip("src/Billing.Tests/Consumers/InvoiceConsumerTests.vb")

    @pytest.mark.parametrize(
        "path",
        [
            "src/gateway/test-helpers.e2e.ts",
            "src/api/client.test.ts",  # colocated tests stay skipped
            "src/__mocks__/api.ts",
            "test/scripts/probe.ts",
            "scripts/e2e/lib/client.mjs",
            "tests/contracts/openapi.yaml",  # a named test tree takes any file
            "apps/android/app/src/testThirdParty/java/x/SmsManagerTest.kt",
            "conftest.py",
        ],
    )
    def test_test_material_is_skipped(self, path: str) -> None:
        assert make_exclude_predicate()(path)

    @pytest.mark.parametrize(
        "path",
        [
            # Contract files outside a named test tree can be the real thing.
            "spec/openapi.yaml",
            "spec/support/openapi.yaml",
            "Foo.Specs/openapi.yaml",
            "testdata/openapi.yaml",
            "api/users.spec.yaml",
            # A PascalCase suite folder or a shipped `.Testing` library is not
            # enough for a source file without a test name.
            "LoadTests/Runner.cs",
            "src/Foo.Testing/Clients/OrdersClient.cs",
            # A Python test-shaped name under `src` is a module named for what
            # it does unless pytest collects it.
            "src/api/test_routes.py",
        ],
    )
    def test_real_contracts_are_still_scanned(self, path: str) -> None:
        assert not make_exclude_predicate()(path)

    def test_dotnet_test_projects_are_scanned_when_tests_are_included(self) -> None:
        skip = make_exclude_predicate(exclude_tests=False)
        assert not skip("Foo.Worker.Tests/OrderPlacedTests.cs")


class TestSqlCteAlias:
    """Regression 3: ``WITH ranked AS (...)`` emitted a table named ``ranked``."""

    # Reduced from packages/core/src/repowise/core/persistence/crud/git.py:258.
    LITERAL = """
WITH ranked AS (
  SELECT id, PERCENT_RANK() OVER (ORDER BY commit_count_90d) AS prank
  FROM git_metadata
  WHERE repository_id = :repo_id
)
UPDATE git_metadata
SET churn_percentile = (SELECT prank FROM ranked WHERE ranked.id = git_metadata.id)
"""

    def test_cte_alias_is_not_a_table(self) -> None:
        tables = {t for t, _verb in SqlStringsDialect()._tables_in(self.LITERAL)}
        assert "ranked" not in tables

    def test_the_real_table_is_still_found(self) -> None:
        tables = {t for t, _verb in SqlStringsDialect()._tables_in(self.LITERAL)}
        assert "git_metadata" in tables

    @pytest.mark.parametrize(
        ("literal", "tables"),
        [
            # a name of a later CTE, read in the body of an earlier one, is a table
            (
                "WITH a AS (SELECT * FROM b), b AS (SELECT * FROM t) "
                "SELECT * FROM a JOIN b ON 1 = 1",
                {"b", "t"},
            ),
            # a CTE that reads its own name reads a table, unless it is recursive
            ("WITH x AS (SELECT id FROM x) SELECT * FROM x", {"x"}),
            (
                "WITH RECURSIVE x AS (SELECT id FROM seed UNION ALL SELECT id + 1 FROM x) "
                "SELECT * FROM x",
                {"seed"},
            ),
            # under WITH RECURSIVE a body reads the later names too
            (
                "WITH RECURSIVE a AS (SELECT * FROM b), b AS (SELECT n FROM t) SELECT * FROM a",
                {"t"},
            ),
            ("WITH a AS (SELECT id FROM t), b AS (SELECT id FROM a) SELECT * FROM b", {"t"}),
            # the name is bound in the query the WITH serves, not outside it
            (
                "SELECT * FROM (WITH c AS (SELECT 1 FROM t1) SELECT * FROM c) q JOIN c ON 1 = 1",
                {"c", "t1"},
            ),
        ],
        ids=[
            "later-cte",
            "own-name",
            "recursive",
            "recursive-later",
            "earlier-cte",
            "outside-the-query",
        ],
    )
    def test_a_name_is_bound_after_its_cte_and_not_in_the_body_of_it(
        self, literal: str, tables: set[str]
    ) -> None:
        assert {t for t, _verb in SqlStringsDialect()._parse_tables(literal)} == tables

    def test_a_real_table_sharing_a_cte_name_elsewhere_is_unaffected(self) -> None:
        # Shadowing is per-statement: no CTE here, so ``ranked`` is a table.
        tables = {
            t for t, _verb in SqlStringsDialect()._tables_in("SELECT id FROM ranked")
        }
        assert "ranked" in tables


class TestSqlCteAliasWhereTheLiteralDoesNotParse:
    """The names a literal binds with WITH are no tables on the regex path either."""

    # ``%s`` stands for a value the code puts in: the literal is a format string, which no grammar
    # parses.
    LITERAL = """
with order_events as (
    select id, created, 'Refund' as kind from event_log
),
refund as (
    select id, created from refund_request where created > date '%s'
),
merged as (
    select id, created from order_events union all select id, created from refund
)
select * from merged where id = %d order by created desc limit 10
"""

    def tables(self, literal: str) -> set[str]:
        dialect = SqlStringsDialect()
        assert dialect._parse_tables(literal) is None  # the regex path is the one under test
        return {t for t, _verb in dialect._tables_in(literal)}

    def test_the_names_a_with_clause_binds_are_not_tables(self) -> None:
        assert self.tables(self.LITERAL) == {"event_log", "refund_request"}

    def test_a_name_with_columns_or_after_recursive_is_bound_too(self) -> None:
        literal = (
            "with recursive tree(id, parent) as (select id, parent from node where id = %d) "
            "select * from tree"
        )
        assert self.tables(literal) == {"node"}

    def test_a_table_read_by_a_literal_with_no_with_is_a_table(self) -> None:
        assert self.tables("select id from order_events where id = %d") == {"order_events"}

    @pytest.mark.parametrize(
        ("literal", "tables"),
        [
            # the body of a CTE reads its own name: a table, as on the parsed path
            (
                "with refund as (select id from refund where id = %d) select * from refund",
                {"refund"},
            ),
            # a name read before the WITH, in an earlier statement, is a table
            (
                "select * from orders where id = %d; "
                "with orders as (select 1) select * from orders",
                {"orders"},
            ),
            # a name read outside the query the WITH serves is a table
            (
                "select * from (with c as (select 1 from t1 where id = %d) select * from c) q "
                "join c on 1 = 1",
                {"c", "t1"},
            ),
            # under WITH RECURSIVE a body reads the later names too
            (
                "with recursive a as (select * from b where id = %d), b as (select 1 as n) "
                "select * from a",
                set(),
            ),
        ],
        ids=["own-name", "earlier-statement", "outside-the-query", "recursive-later"],
    )
    def test_a_name_is_bound_only_where_its_with_is_in_scope(
        self, literal: str, tables: set[str]
    ) -> None:
        assert self.tables(literal) == tables

    def test_the_target_of_a_write_is_a_table_though_a_with_binds_its_name(self) -> None:
        literal = "with t as (select id from src where x = %s) update t set v = %s where id = %s"
        assert self.tables(literal) == {"src", "t"}

    def test_a_name_that_only_follows_a_comma_is_not_bound(self) -> None:
        # The WITH list ends at the `)` that no comma follows: `b as (x)` of the select list binds
        # nothing.
        literal = (
            "with a as (select id from node) "
            "select 1 as one, b as (x) from refund_request where id = %d"
        )
        assert self.tables(literal) == {"node", "refund_request"}

    def test_a_comment_between_two_named_subqueries_does_not_end_the_with_clause(self) -> None:
        literal = (
            "with first as (select id from node where id = %d), /* the second */ "
            "second as (select id from first),\n"
            "-- the third\nthird as (select id from second) select id from third"
        )
        assert self.tables(literal) == {"node"}

    def test_a_comment_marker_in_a_string_is_no_comment(self) -> None:
        literal = (
            "with a as (select '--' as x, id from node where id = %d), "
            "b as (select id from a) select id from b"
        )
        assert self.tables(literal) == {"node"}

    def test_a_quoted_name_is_bound_in_each_way_a_dialect_quotes(self) -> None:
        for quoted in ('"Ranked"', "`Ranked`", "[Ranked]"):
            literal = (
                f"with {quoted} as (select id from node where id = %d) select id from {quoted}"
            )
            assert self.tables(literal) == {"node"}, quoted

    def test_a_qualified_name_is_a_table_though_a_cte_is_named_like_it(self) -> None:
        literal = 'with "s.t" as (select id from node where id = %d) select id from s.t'
        assert self.tables(literal) == {"node", "s.t"}


class TestSqlProseRejection:
    """Regression 4: a docstring became the tables ``path`` and ``would``."""

    # Reduced from the batch_upsert_symbols docstring in
    # packages/core/src/repowise/core/persistence/crud/external_systems.py.
    DOCSTRING_SOURCE = '''
def batch_upsert_symbols(file_paths, symbols):
    """Make ``wiki_symbols`` for *file_paths* match a fresh parse (*symbols*).

    The incremental update path re-parses changed files but historically never
    persisted their symbols. Calling the repo-wide helper per update would
    SELECT the whole table. This prunes rows for symbols that vanished from a
    still-existing file.
    """
'''

    def test_docstring_prose_yields_no_tables(self) -> None:
        ctx = _ctx(self.DOCSTRING_SOURCE, rel_path="crud/external_systems.py")
        assert SqlStringsDialect().extract(ctx) == []

    def test_the_leaked_words_are_gone(self) -> None:
        ctx = _ctx(self.DOCSTRING_SOURCE, rel_path="crud/external_systems.py")
        ids = _ids(SqlStringsDialect().extract(ctx))
        assert "data::path" not in ids
        assert "data::would" not in ids

    def test_real_sql_in_the_same_file_is_still_extracted(self) -> None:
        src = self.DOCSTRING_SOURCE + '''
    rows = conn.execute("SELECT id, name FROM wiki_symbols WHERE repo_id = :r")
'''
        ids = _ids(SqlStringsDialect().extract(_ctx(src, "crud/external_systems.py")))
        assert "data::wiki_symbols" in ids

    def test_named_query_comment_still_opens_the_gate(self) -> None:
        # aiosql / yesql / sqlc / HugSQL all prefix a query with a name comment.
        src = '''
q = """
-- name: get_user
SELECT id FROM accounts WHERE id = :id
"""
'''
        ids = _ids(SqlStringsDialect().extract(_ctx(src, "q.py")))
        assert "data::accounts" in ids

    def test_block_comment_prefix_still_opens_the_gate(self) -> None:
        src = 'q = "/* cached */ SELECT id FROM accounts WHERE id = 1"\n'
        ids = _ids(SqlStringsDialect().extract(_ctx(src, "q.py")))
        assert "data::accounts" in ids

    def test_create_table_as_select_records_the_table_it_reads(self) -> None:
        src = 'q = "CREATE TABLE snapshot AS SELECT id FROM accounts WHERE x = 1"\n'
        ids = _ids(SqlStringsDialect().extract(_ctx(src, "q.py")))
        assert "data::accounts" in ids

    def test_explain_still_opens_the_gate(self) -> None:
        src = 'q = "EXPLAIN ANALYZE SELECT id FROM accounts WHERE id = 1"\n'
        ids = _ids(SqlStringsDialect().extract(_ctx(src, "q.py")))
        assert "data::accounts" in ids

    def test_prose_beginning_with_a_dash_is_still_rejected(self) -> None:
        # The comment strip must not become a way back in for prose.
        src = '''
def f():
    """- The incremental update path would SELECT rows from a file."""
'''
        assert SqlStringsDialect().extract(_ctx(src, "f.py")) == []

    def test_indented_sql_literal_still_opens_the_gate(self) -> None:
        # Multi-line SQL literals usually start with a newline and indentation.
        src = '''
q = """
    SELECT id FROM projects WHERE owner = :owner
"""
'''
        ids = _ids(SqlStringsDialect().extract(_ctx(src, "q.py")))
        assert "data::projects" in ids


class TestDataExtractorEndToEnd:
    """The two SQL fixes hold through the DataExtractor, not just the dialect."""

    def test_prose_and_cte_do_not_reach_contracts(self, tmp_path: Path) -> None:
        (tmp_path / "git.py").write_text(
            f'SQL = """{TestSqlCteAlias.LITERAL}"""\n', encoding="utf-8"
        )
        (tmp_path / "external_systems.py").write_text(
            TestSqlProseRejection.DOCSTRING_SOURCE, encoding="utf-8"
        )
        ids = _ids(DataExtractor().extract(tmp_path, "repowise", make_exclude_predicate()))
        assert "data::git_metadata" in ids
        for fabricated in ("data::ranked", "data::path", "data::would"):
            assert fabricated not in ids


class TestQuarkusIsJaxRs:
    """A Quarkus REST resource is a JAX-RS resource and needs no dialect of its own.

    The JAX-RS dialect gates on ``@Path`` in the file, not on the stack, so the
    ``jakarta.ws.rs`` annotations Quarkus uses yield contracts as they are.
    """

    RESOURCE = """package org.acme;

import jakarta.ws.rs.GET;
import jakarta.ws.rs.POST;
import jakarta.ws.rs.Path;
import jakarta.ws.rs.PathParam;
import io.quarkus.runtime.annotations.RegisterForReflection;

@Path("/fruits")
public class FruitResource {

    @GET
    public List<Fruit> list() { return Fruit.listAll(); }

    @GET
    @Path("/{id}")
    public Fruit get(@PathParam("id") Long id) { return Fruit.findById(id); }

    @POST
    public Response add(Fruit fruit) { fruit.persist(); return Response.ok(fruit).build(); }
}
"""

    def test_quarkus_resource_yields_jaxrs_contracts(self) -> None:
        ctx = ScanContext(
            repo_alias="api",
            rel_path="src/main/java/org/acme/FruitResource.java",
            suffix=".java",
            content=self.RESOURCE,
        )
        contracts = JaxRsDialect().extract(ctx)
        assert _ids(contracts) == {
            "http::GET::/fruits",
            "http::GET::/fruits/{param}",
            "http::POST::/fruits",
        }
        assert {c.meta["framework"] for c in contracts} == {"jaxrs"}

