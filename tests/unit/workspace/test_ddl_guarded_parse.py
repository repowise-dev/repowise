"""DDL contracts parse through the guarded ``parse_sql``.

A psql meta-command or a statement sqlglot cannot finish must not cost the
tables declared after it.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import pytest

from repowise.core.workspace import config as config_mod
from repowise.core.workspace.extractors.base import ScanContext, iter_source_files
from repowise.core.workspace.extractors.data import DataExtractor
from repowise.core.workspace.extractors.data.ddl import DdlDialect, ddl_only, ddl_targets
from tests.unit._timing import assert_linear_growth


def _tables(content: str) -> list[str]:
    ctx = ScanContext("svc", "schema.sql", ".sql", content)
    return [c.contract_id for c in DdlDialect().extract(ctx)]


def test_a_psql_set_line_does_not_swallow_the_next_table() -> None:
    content = "\\set ON_ERROR_STOP on\nCREATE TABLE orders (id INT, total NUMERIC);\n"
    assert _tables(content) == ["data::orders"]


def test_a_table_after_an_over_budget_statement_is_still_found() -> None:
    # Both statements before ``orders`` loop forever in unguarded sqlglot.
    content = (
        "COPY staging FROM :'datafile';\n"
        "CREATE TABLE broken (id INT, flag INTEGER NOT NUL);\n"
        "CREATE TABLE orders (id INT, total NUMERIC);\n"
    )
    assert _tables(content) == ["data::orders"]


def test_a_file_copy_does_not_reach_a_later_stdin_copy() -> None:
    content = (
        "COPY a FROM '/tmp/a.csv';\n"
        "CREATE TABLE b (id int);\n"
        "COPY c FROM STDIN;\n"
        "1\n"
        "\\.\n"
        "CREATE TABLE d (id int);\n"
    )
    assert _tables(content) == ["data::b", "data::d"]


def test_dump_data_and_copy_payload_do_not_hide_later_ddl() -> None:
    content = (
        "COPY staging FROM STDIN;\n"
        "CREATE TABLE fake (id int);\n"
        "\\.\n"
        "INSERT INTO staging VALUES ('CREATE TABLE bogus (id int);');\n"
        "CREATE TABLE real (id int);\n"
    )
    assert _tables(content) == ["data::real"]


def test_repository_sql_dialect_is_used(tmp_path: Path) -> None:
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / "config.yaml").write_text("sql_dialect: tsql\n", encoding="utf-8")
    (tmp_path / "schema.sql").write_text(
        "CREATE TABLE [dbo].[customers] ([id] int);", encoding="utf-8"
    )
    assert "data::customers" in {c.contract_id for c in DataExtractor().extract(tmp_path, "svc")}


def test_sql_dialect_is_read_once_per_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    original = config_mod.sql_dialects

    def counted(paths):
        calls.append(paths)
        return original(paths)

    monkeypatch.setattr(config_mod, "sql_dialects", counted)
    for i in range(4):
        (tmp_path / f"schema{i}.sql").write_text(f"CREATE TABLE item{i} (id INT);")
    assert len(DataExtractor().extract(tmp_path, "svc")) == 4
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("SELECT data #>> '{a}' FROM t;\nCREATE TABLE after_hash (id int);", ["data::after_hash"]),
        ("SELECT * INTO #tmp FROM src;\nCREATE TABLE real_t (id int);", ["data::real_t"]),
        (
            "INSERT INTO x VALUES ('C:\\');\nCREATE TABLE a (id int);\nCREATE TABLE b (id int);",
            ["data::a", "data::b"],
        ),
        ("CREATE TABLE g1 (id int)\\g\nCREATE TABLE g2 (id int);", ["data::g1", "data::g2"]),
        ("SELECT a$b$ FROM t; CREATE TABLE later (id int);", ["data::later"]),
        ("SELECT * FROM v$session$x; CREATE TABLE later2 (id int);", ["data::later2"]),
        (
            "CREATE TABLE first (id int)\n\\gx\nCREATE TABLE second (id int);",
            ["data::first", "data::second"],
        ),
        (
            "CREATE TABLE first (id int)\n\\gset prefix\nCREATE TABLE second (id int);",
            ["data::first", "data::second"],
        ),
        (
            "CREATE TABLE first (id int)\n\\gexec\nCREATE TABLE second (id int);",
            ["data::first", "data::second"],
        ),
        ("INSERT INTO `t` VALUES (1--1);\nCREATE TABLE inventory (id INT);", ["data::inventory"]),
        # Block comments nest outside MySQL, as sqlglot reads them.
        (
            "/* outer /* inner */ still */\nCREATE TABLE a (id int);\nCREATE TABLE b (id int);",
            ["data::a", "data::b"],
        ),
        ("/*\n * Schema v2\n * /* see docs */\n */\nCREATE TABLE a (id int);", ["data::a"]),
        (
            "CREATE TABLE a (id int);\n/*\nCREATE TABLE old (id int); /* deprecated */\n*/\n"
            "CREATE TABLE b (id int);\nCREATE TABLE c (id int);",
            ["data::a", "data::b", "data::c"],
        ),
        # psql's query buffer: a command line inside a statement is removed from it...
        ("CREATE TABLE accounts (\n\\echo creating accounts\nid INT\n);", ["data::accounts"]),
        (
            "CREATE TABLE first (\n\\echo 'it\\'s fine'\nid INT\n);\nCREATE TABLE later (id INT);",
            ["data::first", "data::later"],
        ),
        # ...and \r / \reset discard what was typed so far.
        ("SELECT 1\n\\r\nCREATE TABLE accounts (id INT);", ["data::accounts"]),
        ("SELECT 1\n\\reset\nCREATE TABLE accounts (id INT);", ["data::accounts"]),
        # \crosstabview and \watch send the buffer like \g.
        ("SELECT 1\n\\crosstabview\nCREATE TABLE a (id INT);", ["data::a"]),
        ("SELECT 1\n\\watch 5\nCREATE TABLE a (id INT);", ["data::a"]),
        # sqlglot does not nest a "/*" that directly follows the opener.
        (
            "/*/* legacy */\nCREATE TABLE a (id int);\nCREATE TABLE b (id int);",
            ["data::a", "data::b"],
        ),
    ],
)
def test_sql_dialect_scanning_keeps_following_tables(source: str, expected: list[str]) -> None:
    assert _tables(source) == expected


@pytest.mark.parametrize(
    "source",
    [
        lambda n: "/* " * n,
        lambda n: "".join(f"$tag{i}$" for i in range(n)),
        lambda n: "/* " * n + "*/ " * (n - 1),
    ],
    ids=["comments", "dollar-quotes", "nested-comments"],
)
def test_unterminated_openers_are_read_in_linear_time(source: Callable[[int], str]) -> None:
    assert ddl_only(source(20_000)) == ""
    assert_linear_growth(ddl_only, source(5000), source(20_000))


def test_many_backslash_tokens_on_one_line_are_read_in_linear_time() -> None:
    def source(count: int) -> str:
        return "SELECT " + ("\\n" + " " * 40) * count + "; CREATE TABLE later (id INT);"

    assert _tables(source(20_000)) == ["data::later"]
    assert_linear_growth(_tables, source(5000), source(20_000))


def test_comment_nesting_follows_the_dialect() -> None:
    # sqlglot does not nest block comments for SQLite (nor MySQL); it does by default.
    source = "/* docs showing /* syntax */\nCREATE TABLE accounts (id INT);"
    assert ddl_targets(source, dialect="sqlite") == [("accounts", "create")]
    assert ddl_targets(source) == []


def test_command_lines_inside_a_statement_are_linear() -> None:
    # A statement-leading prefix of many line comments, then many command lines inside it.
    # Timed against the same input four times larger, not a fixed limit, so a slow runner
    # cannot fail it: linear grows about 4x, quadratic (each command line rescanning the
    # comments) about 16x.
    def source(n: int) -> str:
        return (
            "SELECT 0;\n"
            + "-- c\n" * n
            + "SELECT\n"
            + "\\echo x\n" * n
            + "1;\nCREATE TABLE z (id INT);"
        )

    def best_time(sql: str) -> float:
        times = []
        for _ in range(5):
            start = time.perf_counter()
            assert "CREATE TABLE z" in ddl_only(sql)
            times.append(time.perf_counter() - start)
        return min(times)

    assert best_time(source(8000)) < 8 * best_time(source(2000))


def test_dump_header_keeps_server_database_signal(tmp_path: Path) -> None:
    (tmp_path / "schema.sql").write_text(
        "-- MySQL dump\nDROP TABLE IF EXISTS users;\nCREATE TABLE users (id INT);\n",
        encoding="utf-8",
    )
    (tmp_path / "app.py").write_text("import sqlite3\n", encoding="utf-8")
    files = list(iter_source_files(tmp_path, DataExtractor.source_extensions(), sql_contracts=True))
    contracts = DataExtractor().extract(tmp_path, "svc", files=files)
    assert not next(c for c in contracts if c.contract_id == "data::users").meta.get("embedded")


def test_discarded_sql_preserves_server_database_signal(tmp_path: Path) -> None:
    (tmp_path / "schema.sql").write_text(
        "SET x=1;\n-- PostgreSQL schema\nSET x=2;\nCREATE TABLE users (id INT);\n",
        encoding="utf-8",
    )
    (tmp_path / "app.py").write_text("import sqlite3\n", encoding="utf-8")
    files = list(iter_source_files(tmp_path, DataExtractor.source_extensions(), sql_contracts=True))
    contracts = DataExtractor().extract(tmp_path, "svc", files=files)
    assert not next(c for c in contracts if c.contract_id == "data::users").meta.get("embedded")


@pytest.mark.parametrize("reverse", [False, True])
def test_fallback_and_alter_are_one_create_provider(reverse: bool) -> None:
    create = "CREATE TABLE `acc` (id INT, UNIQUE INDEX `u`(id ASC) USING BTREE);"
    alter = "ALTER TABLE acc ADD COLUMN active INT;"
    content = alter + create if reverse else create + alter
    contracts = DdlDialect().extract(ScanContext("svc", "schema.sql", ".sql", content))
    assert len(contracts) == 1
    assert contracts[0].contract_id == "data::acc"
    assert contracts[0].meta["schema"] == "create"


def test_mysql_export_with_unique_index_using_btree() -> None:
    content = """
    DROP TABLE IF EXISTS `account`;
    CREATE TABLE `account` (
      `id` int(11) NOT NULL AUTO_INCREMENT,
      `login` varchar(30) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci NOT NULL DEFAULT '',
      `password` varchar(128) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci NULL DEFAULT NULL,
      `create_time` datetime NOT NULL DEFAULT '0000-00-00 00:00:00',
      `is_admin` tinyint(1) NOT NULL DEFAULT 0,
      `status` varchar(8) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci NOT NULL DEFAULT 'OK',
      PRIMARY KEY (`id`) USING BTREE,
      UNIQUE INDEX `login`(`login` ASC) USING BTREE,
      INDEX `status`(`status` ASC) USING BTREE
    ) ENGINE = InnoDB AUTO_INCREMENT = 17 CHARACTER SET = utf8mb4
      COLLATE = utf8mb4_general_ci ROW_FORMAT = Dynamic;
    INSERT INTO `account` VALUES ('CREATE TABLE `fake` (id int);');
    CREATE TABLE `inventory` (id INT);
    """
    assert _tables(content) == ["data::account", "data::inventory"]


def test_mysql_command_fallback_requires_a_literal_table_header() -> None:
    content = """
    CREATE PROCEDURE `p`() SELECT 'CREATE TABLE `fake` (id INT)';
    CREATE TABLE ((((( ;
    CREATE TABLE IF NOT EXISTS `store`.`accounts` (
        id INT, UNIQUE INDEX `by_id`(id ASC) USING BTREE
    );
    """
    assert _tables(content) == ["data::store.accounts"]


def test_a_table_whose_options_do_not_parse_is_named_by_its_header() -> None:
    content = """
    CREATE TABLE users (`email` String, `on` Int32) ENGINE = MergeTree ORDER BY (email);
    CREATE TABLE IF NOT EXISTS logs.events ON CLUSTER '{cluster}' (`id` UInt64)
      ENGINE = ReplicatedMergeTree ORDER BY id SETTINGS index_granularity = 8192;
    CREATE TABLE [dbo].[Cipher] (
        [Id] UNIQUEIDENTIFIER NOT NULL,
        CONSTRAINT [PK] PRIMARY KEY CLUSTERED ([Id] ASC) WITH (PAD_INDEX = OFF) ON [PRIMARY]
    ) ON [PRIMARY];
    CREATE TABLE "Plan" (id NUMBER(10)) TABLESPACE x STORAGE (INITIAL 64K);
    CREATE TEMPORARY TABLE scratch (`id` Int32) ENGINE = MergeTree ORDER BY id;
    CREATE TABLE spans ?ON_CLUSTER (`id` UInt64) ENGINE = MergeTree ORDER BY id;
    """
    assert sorted(_tables(content)) == [
        "data::cipher",
        "data::logs.events",
        "data::plan",
        "data::users",
    ]


def test_go_on_its_own_line_ends_a_batch() -> None:
    content = """
SET ANSI_NULLS ON
GO
CREATE TABLE [dbo].[A]([id] [int] NOT NULL) ON [PRIMARY]
GO 1 -- next
CREATE TABLE [dbo].[B]([go] [int] NOT NULL) ON [PRIMARY]
go
"""
    assert _tables(content) == ["data::a", "data::b"]


def test_unknown_dialect_reads_block_comments_as_nesting() -> None:
    # Not at the top of the file, where leading comments are kept for engine detection. Read as
    # one nested comment, it stays in front of the statement it precedes.
    comment = "/* a /* b */ CREATE TABLE hidden (id int); */"
    sql = f"SELECT 1;\n{comment}\nCREATE TABLE shown (id int);"
    assert ddl_only(sql, dialect="no_such_dialect") == f"\n{comment}\nCREATE TABLE shown (id int);"


def test_star_slash_star_closes_one_level_and_opens_another() -> None:
    sql = "/* /* a */* CREATE TABLE hidden (id int); */ */\nCREATE TABLE shown (id int);"
    assert ddl_targets(sql, dialect="postgres") == [("shown", "create")]


def test_trailing_ddl_without_a_semicolon_is_kept() -> None:
    assert _tables("INSERT INTO t VALUES (1);\nCREATE TABLE tail (id int)") == ["data::tail"]


def test_doubled_quotes_keep_ddl_text_inside_the_string() -> None:
    content = (
        "INSERT INTO t VALUES ('it''s; CREATE TABLE fake (id int);');\nCREATE TABLE real (id int);"
    )
    assert _tables(content) == ["data::real"]


def test_unterminated_copy_payload_runs_to_the_end_of_the_file() -> None:
    # psql reads every later line as data until ``\.``, so ``b`` is a payload row.
    content = "CREATE TABLE a (id int);\nCOPY a FROM STDIN;\n1\nCREATE TABLE b (id int);\n"
    assert _tables(content) == ["data::a"]


def test_scan_without_a_dialect_reads_the_repository_setting(tmp_path: Path) -> None:
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / "config.yaml").write_text("sql_dialect: mysql\n", encoding="utf-8")
    content = "/* /* */ CREATE TABLE shown (id int);"
    ctx = ScanContext("svc", "schema.sql", ".sql", content, repo_root=tmp_path)
    assert [c.contract_id for c in DdlDialect().extract(ctx)] == ["data::shown"]
    # Without it, the default dialect nests the comment, which never closes.
    assert _tables(content) == []


def test_compacted_sql_keeps_engine_evidence_for_the_repo() -> None:
    from repowise.core.workspace.extractors.data.dialect import (
        compact_sql_source,
        repo_embedded_engine,
    )

    sqlite = compact_sql_source(
        "INSERT INTO m VALUES ('sqlite3');\nCREATE TABLE t (id INT);\n", None
    )
    assert "sqlite3" not in sqlite
    assert repo_embedded_engine([sqlite, "x = 1\n"]) == "sqlite"
    server = compact_sql_source("INSERT INTO m VALUES ('mysql');\nCREATE TABLE t (id INT);\n", None)
    assert repo_embedded_engine([sqlite, server]) is None
