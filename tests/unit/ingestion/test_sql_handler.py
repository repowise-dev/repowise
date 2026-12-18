"""Unit tests for the SQL special handler (sqlglot symbol extraction).

Covers DDL symbol mapping per major dialect flavour, graceful degradation
on malformed input, dbt-model Jinja tolerance, the ``sql_dialect`` config
key, and the parse_file routing that sends .sql (and the other special
formats) to their handlers.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from repowise.core.ingestion.models import FileInfo
from repowise.core.ingestion.parser import ASTParser
from repowise.core.ingestion.special_handlers import parse_special


def _file_info(rel: str, lang: str, root: str = "/repo") -> FileInfo:
    return FileInfo(
        path=rel,
        abs_path=f"{root}/{rel}",
        language=lang,  # type: ignore[arg-type]
        size_bytes=0,
        git_hash="",
        last_modified=datetime.now(),
        is_test=False,
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )


def _symbols(source: str, rel: str = "schema.sql", root: str = "/repo"):
    parsed = parse_special(_file_info(rel, "sql", root), source.encode(), "sql")
    return parsed


class TestSqlSymbols:
    def test_create_table_with_columns(self) -> None:
        parsed = _symbols("CREATE TABLE users (\n  id INT PRIMARY KEY,\n  email VARCHAR(255)\n);")
        assert len(parsed.symbols) == 1
        sym = parsed.symbols[0]
        assert sym.name == "users"
        assert sym.kind == "class"
        assert sym.signature == "TABLE users(id, email)"
        assert sym.start_line == 1
        assert parsed.exports == ["users"]

    def test_schema_qualified_table(self) -> None:
        parsed = _symbols("CREATE TABLE public.orders (id SERIAL, total NUMERIC);")
        sym = parsed.symbols[0]
        assert sym.qualified_name == "public.orders"
        assert sym.id.endswith("::public.orders")

    def test_views_and_materialized_views(self) -> None:
        parsed = _symbols(
            "CREATE VIEW active_users AS SELECT 1;\nCREATE MATERIALIZED VIEW mv_daily AS SELECT 2;"
        )
        assert [(s.name, s.kind) for s in parsed.symbols] == [
            ("active_users", "class"),
            ("mv_daily", "class"),
        ]
        assert parsed.symbols[1].start_line == 2

    def test_tsql_procedure(self) -> None:
        parsed = _symbols("CREATE PROCEDURE dbo.GetUsers AS BEGIN SELECT 1 END;")
        sym = parsed.symbols[0]
        assert sym.name == "GetUsers"
        assert sym.qualified_name == "dbo.GetUsers"
        assert sym.kind == "function"

    def test_index_and_trigger_are_not_symbols(self) -> None:
        parsed = _symbols("CREATE TABLE t (a INT);\nCREATE INDEX idx_a ON t(a);")
        assert [s.name for s in parsed.symbols] == ["t"]

    def test_multiple_statements_keep_line_numbers(self) -> None:
        parsed = _symbols("-- schema\nCREATE TABLE a (x INT);\n\nCREATE TABLE b (y INT);\n")
        assert [(s.name, s.start_line) for s in parsed.symbols] == [("a", 2), ("b", 4)]

    def test_malformed_sql_degrades_gracefully(self) -> None:
        parsed = _symbols("CREATE TABLE (((((;;; garbage !!")
        assert parsed.symbols == []
        # No crash is the contract; error reporting is best-effort.

    def test_dml_only_file_has_no_symbols(self) -> None:
        parsed = _symbols("INSERT INTO t VALUES (1);\nUPDATE t SET x = 2;")
        assert parsed.symbols == []
        assert parsed.parse_errors == []


class TestSqlDialectConfig:
    def test_postgres_function_with_configured_dialect(self, tmp_path: Path) -> None:
        (tmp_path / ".repowise").mkdir()
        (tmp_path / ".repowise" / "config.yaml").write_text(
            "sql_dialect: postgres\n", encoding="utf-8"
        )
        source = "CREATE FUNCTION add_one(x INT) RETURNS INT AS $$ SELECT x + 1 $$ LANGUAGE sql;"
        parsed = _symbols(source, root=tmp_path.as_posix())
        assert [(s.name, s.kind) for s in parsed.symbols] == [("add_one", "function")]

    def test_unknown_dialect_falls_back_to_default(self, tmp_path: Path) -> None:
        (tmp_path / ".repowise").mkdir()
        (tmp_path / ".repowise" / "config.yaml").write_text(
            "sql_dialect: not_a_dialect\n", encoding="utf-8"
        )
        parsed = _symbols("CREATE TABLE t (a INT);", root=tmp_path.as_posix())
        assert [s.name for s in parsed.symbols] == ["t"]


def _tsql_symbols(source: str, tmp_path: Path):
    (tmp_path / ".repowise").mkdir(exist_ok=True)
    (tmp_path / ".repowise" / "config.yaml").write_text("sql_dialect: tsql\n", encoding="utf-8")
    return _symbols(source, root=tmp_path.as_posix())


class TestTsqlGoBatches:
    def test_go_separated_deployment_script(self, tmp_path: Path) -> None:
        # The issue's script: a drop guard, then the procedure, then a
        # table. Parsed whole, sqlglot reads the leading IF as one
        # Command swallowing the file and no symbol survives.
        source = (
            "DECLARE @Count int\n"  # 1
            "SELECT @Count = COUNT(*) FROM SYSOBJECTS WHERE name = 'usp_get_order'\n"  # 2
            "IF @Count > 0 DROP PROC usp_get_order\n"  # 3
            "GO\n"  # 4
            "\n"  # 5
            "CREATE PROCEDURE usp_get_order\n"  # 6
            "    @OrderId int\n"  # 7
            "AS\n"  # 8
            "BEGIN\n"  # 9
            "    SET NOCOUNT ON\n"  # 10
            "    SELECT SUM(Amount) AS Total FROM OrderLines WHERE OrderId = @OrderId\n"  # 11
            "END\n"  # 12
            "GO\n"  # 13
            "\n"  # 14
            "CREATE TABLE Orders (OrderId int, CustomerId int)\n"  # 15
            "GO\n"  # 16
            "CREATE VIEW OrderTotals AS SELECT OrderId FROM Orders\n"  # 17
            "GO\n"  # 18
        )
        parsed = _tsql_symbols(source, tmp_path)
        assert [(s.name, s.kind, s.start_line) for s in parsed.symbols] == [
            ("usp_get_order", "function", 6),
            ("Orders", "class", 15),
            ("OrderTotals", "class", 17),
        ]
        # A routine's body runs to the end of its batch.
        assert parsed.symbols[0].end_line == 12

    def test_go_line_variants(self, tmp_path: Path) -> None:
        source = (
            "CREATE TABLE a (x int)\n"
            "go\n"
            "CREATE TABLE b (y int)\n"
            "  GO 2  \n"
            "CREATE TABLE c (z int)\n"
            "GO -- next batch\n"
            "CREATE TABLE d (w int)\n"
        )
        parsed = _tsql_symbols(source, tmp_path)
        assert [s.name for s in parsed.symbols] == ["a", "b", "c", "d"]

    def test_go_inside_string_or_comment_does_not_split(self, tmp_path: Path) -> None:
        source = (
            "CREATE PROCEDURE dbo.usp_x AS\n"
            "BEGIN\n"
            "    SELECT 'first line\n"
            "GO\n"
            "last line'\n"
            "    /* a comment\n"
            "GO\n"
            "    still comment */\n"
            "    SELECT 1 -- don't split on the next line either\n"
            "END\n"
            "GO\n"
            "CREATE TABLE t (x int)\n"
        )
        parsed = _tsql_symbols(source, tmp_path)
        assert [s.name for s in parsed.symbols] == ["usp_x", "t"]
        assert parsed.symbols[0].end_line == 10

    def test_create_proc_short_form_is_a_function(self, tmp_path: Path) -> None:
        parsed = _tsql_symbols("CREATE PROC dbo.usp_x AS BEGIN SELECT 1 END\nGO\n", tmp_path)
        assert [(s.name, s.qualified_name, s.kind) for s in parsed.symbols] == [
            ("usp_x", "dbo.usp_x", "function")
        ]

    def test_routine_end_line_is_batch_last_line(self, tmp_path: Path) -> None:
        source = (
            "CREATE PROCEDURE dbo.usp_x\n"  # 1
            "AS\n"  # 2
            "BEGIN\n"  # 3
            "    SELECT 1\n"  # 4
            "END\n"  # 5
            "\n"  # 6
            "\n"  # 7
            "GO\n"  # 8
        )
        parsed = _tsql_symbols(source, tmp_path)
        assert parsed.symbols[0].start_line == 1
        assert parsed.symbols[0].end_line == 5

    def test_alter_procedure_recovered_from_command(self, tmp_path: Path) -> None:
        # sqlglot has no ALTER PROCEDURE node; it comes back a Command.
        parsed = _tsql_symbols("ALTER PROCEDURE dbo.usp_x AS BEGIN SELECT 1 END\nGO\n", tmp_path)
        assert [(s.name, s.qualified_name, s.kind) for s in parsed.symbols] == [
            ("usp_x", "dbo.usp_x", "function")
        ]

    def test_unparseable_body_recovered_from_command_head(self, tmp_path: Path) -> None:
        source = (
            "CREATE OR ALTER PROCEDURE dbo.usp_t AS\n"
            "BEGIN TRY SELECT 1 END TRY\n"
            "BEGIN CATCH SELECT 2 END CATCH\n"
            "GO\n"
            "ALTER PROC [dbo].[usp_q] AS BEGIN SELECT 1 END\n"
            "GO\n"
            "CREATE FUNCTION dbo.fn_t() RETURNS int AS\n"
            "BEGIN TRY RETURN 1 END TRY BEGIN CATCH RETURN 0 END CATCH END\n"
            "GO\n"
        )
        parsed = _tsql_symbols(source, tmp_path)
        assert [(s.name, s.qualified_name, s.kind) for s in parsed.symbols] == [
            ("usp_t", "dbo.usp_t", "function"),
            ("usp_q", "dbo.usp_q", "function"),
            ("fn_t", "dbo.fn_t", "function"),
        ]
        assert [s.start_line for s in parsed.symbols] == [1, 5, 7]
        assert [s.end_line for s in parsed.symbols] == [3, 5, 8]


    def test_unicode_line_break_does_not_drift_batch_lines(self, tmp_path: Path) -> None:
        # Form feed / U+2028 are not file lines; a CREATE after one must
        # keep its real line number.
        source = (
            "-- pasted\u2028text\n"  # 1
            "GO\n"  # 2
            "CREATE TABLE t (x int)\n"  # 3
        )
        parsed = _tsql_symbols(source, tmp_path)
        assert [(s.name, s.start_line) for s in parsed.symbols] == [("t", 3)]

    def test_bracketed_routine_name_with_space(self, tmp_path: Path) -> None:
        parsed = _tsql_symbols(
            "ALTER PROCEDURE [dbo].[Get Orders] AS BEGIN SELECT 1 END\nGO\n", tmp_path
        )
        assert [(s.name, s.qualified_name) for s in parsed.symbols] == [
            ("Get Orders", "dbo.Get Orders")
        ]


class TestDbtModelsThroughHandler:
    def test_jinja_model_keeps_imports_and_never_crashes(self) -> None:
        source = (
            "with orders as (\n"
            "    select * from {{ ref('stg_orders') }}\n"
            "),\n"
            "payments as (\n"
            "    select * from {{ source('stripe', 'payment') }}\n"
            ")\n"
            "select * from orders join payments using (order_id)\n"
        )
        parsed = _symbols(source, rel="models/orders.sql")
        assert [i.module_path for i in parsed.imports] == [
            "stg_orders",
            "source:stripe.payment",
        ]
        assert parsed.symbols == []


class TestParserRouting:
    def test_sql_reaches_special_handler(self) -> None:
        parsed = ASTParser().parse_file(
            _file_info("db/schema.sql", "sql"), b"CREATE TABLE t (a INT);"
        )
        assert [s.name for s in parsed.symbols] == ["t"]

    def test_sql_dbt_imports_flow_through_parse_file(self) -> None:
        parsed = ASTParser().parse_file(
            _file_info("models/orders.sql", "sql"),
            b"select * from {{ ref('stg_orders') }}",
        )
        assert [i.module_path for i in parsed.imports] == ["stg_orders"]

    def test_dockerfile_reaches_special_handler(self) -> None:
        # Regression: the special-handler branch used to sit below the
        # no-grammar fallback and never fired for any of its languages.
        parsed = ASTParser().parse_file(
            _file_info("Dockerfile", "dockerfile"),
            b"FROM python:3.12\nEXPOSE 8000\n",
        )
        assert [i.module_path for i in parsed.imports] == ["python:3.12"]
        assert [s.name for s in parsed.symbols] == ["EXPOSE_8000"]

    def test_makefile_reaches_special_handler(self) -> None:
        parsed = ASTParser().parse_file(
            _file_info("Makefile", "makefile"),
            b"build: deps\n\tgo build ./...\n",
        )
        assert [s.name for s in parsed.symbols] == ["build"]
