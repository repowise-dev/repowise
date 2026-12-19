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


class TestTsqlGoBatches:
    """GO-separated tsql scripts parse batch by batch (issue #7631).

    A leading IF ... DROP guard parses as one generic Command that used to
    swallow the whole file, so procedures and tables defined after it got no
    symbols at all.
    """

    SCRIPT = (
        "DECLARE @Count int\n"
        "SELECT @Count = COUNT(*) FROM SYSOBJECTS WHERE name = 'usp_get_order'\n"
        "IF @Count > 0 DROP PROC usp_get_order\n"
        "GO\n"
        "\n"
        "CREATE PROCEDURE usp_get_order\n"
        "    @OrderId int\n"
        "AS\n"
        "BEGIN\n"
        "    SET NOCOUNT ON\n"
        "    SELECT 1\n"
        "END\n"
        "GO\n"
        "\n"
        "CREATE TABLE Orders (OrderId int, CustomerId int)\n"
        "GO\n"
    )

    def _tsql(self, source: str, tmp_path: Path, rel: str = "deploy.sql"):
        (tmp_path / ".repowise").mkdir()
        (tmp_path / ".repowise" / "config.yaml").write_text("sql_dialect: tsql\n", encoding="utf-8")
        return _symbols(source, rel=rel, root=tmp_path.as_posix())

    def test_batches_after_a_drop_guard_yield_symbols(self, tmp_path: Path) -> None:
        parsed = self._tsql(self.SCRIPT, tmp_path)
        assert [(s.name, s.kind) for s in parsed.symbols] == [
            ("usp_get_order", "function"),
            ("Orders", "class"),
        ]

    def test_line_numbers_stay_right_across_batches(self, tmp_path: Path) -> None:
        parsed = self._tsql(self.SCRIPT, tmp_path)
        assert [(s.name, s.start_line) for s in parsed.symbols] == [
            ("usp_get_order", 6),
            ("Orders", 15),
        ]
        # A routine ends on its batch's last line, not its start line.
        assert parsed.symbols[0].end_line == 12
        assert parsed.symbols[1].end_line == 15

    def test_command_head_still_yields_the_routine_symbol(self, tmp_path: Path) -> None:
        # sqlglot cannot fully parse this body, so it degrades to a Command;
        # the CREATE OR ALTER head still names the routine.
        parsed = self._tsql(
            "CREATE OR ALTER PROCEDURE dbo.hard @x int AS\nBEGIN\n    IF @x > 0 SELECT 1\nEND\n",
            tmp_path,
        )
        assert [(s.name, s.qualified_name, s.kind) for s in parsed.symbols] == [
            ("hard", "dbo.hard", "function")
        ]
        assert parsed.symbols[0].end_line == 4

    def test_bracketed_command_head_names_are_unquoted(self, tmp_path: Path) -> None:
        # The form SSMS generates: [dbo].[usp_x] must not be dropped.
        parsed = self._tsql(
            "CREATE PROCEDURE [dbo].[usp bracketed] AS\nBEGIN\n    SELECT 1\nEND\n",
            tmp_path,
        )
        assert [(s.name, s.qualified_name) for s in parsed.symbols] == [
            ("usp bracketed", "dbo.usp bracketed")
        ]

    def test_three_part_command_head_name_uses_the_last_part(self, tmp_path: Path) -> None:
        parsed = self._tsql(
            "CREATE PROCEDURE mydb.dbo.usp_three @x int AS\nBEGIN\n    IF @x > 0 SELECT 1\nEND\n",
            tmp_path,
        )
        assert [(s.name, s.qualified_name) for s in parsed.symbols] == [
            ("usp_three", "mydb.dbo.usp_three")
        ]

    def test_alter_command_head_is_not_a_definition_symbol(self, tmp_path: Path) -> None:
        # ALTER heads must not yield a second symbol for a routine the
        # earlier CREATE already reported.
        parsed = self._tsql(
            "CREATE PROCEDURE dbo.usp_x AS BEGIN SELECT 1 END\n"
            "GO\n"
            "ALTER PROCEDURE dbo.usp_x AS BEGIN SELECT 2 END\n",
            tmp_path,
        )
        assert [s.name for s in parsed.symbols] == ["usp_x"]

    def test_proc_short_form_is_a_function(self, tmp_path: Path) -> None:
        parsed = self._tsql("CREATE PROC dbo.p2 AS BEGIN SELECT 1 END\n", tmp_path)
        assert [(s.name, s.kind) for s in parsed.symbols] == [("p2", "function")]

    def test_go_is_not_a_statement_and_blank_batches_are_skipped(self, tmp_path: Path) -> None:
        parsed = self._tsql("GO\nGO\nCREATE TABLE t (a INT)\nGO\n\nGO\n", tmp_path)
        assert [s.name for s in parsed.symbols] == ["t"]
        assert parsed.symbols[0].start_line == 3
