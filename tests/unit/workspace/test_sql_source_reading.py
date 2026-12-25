"""A comment of a SQL literal is the one the tokenizer reads."""

from __future__ import annotations

import pytest

from repowise.core.workspace.extractors.base import ScanContext
from repowise.core.workspace.extractors.data.sql_strings import (
    SqlStringsDialect,
    _cte_scopes,
    _without_comments,
)


def names_bound(literal: str) -> set[str]:
    return {name for scope in _cte_scopes(literal) for name in scope.names}


def _verbs(source: str, suffix: str = ".py") -> dict[str, str]:
    ctx = ScanContext("svc", f"store{suffix}", suffix, source, {}, None)
    return {
        c.contract_id.removeprefix("data::"): c.meta["verb"]
        for c in SqlStringsDialect().extract(ctx)
    }


class TestSqlStrings:
    """The comments of a SQL literal and the names it binds with WITH."""

    def test_a_comment_inside_a_comment_ends_where_the_tokenizer_ends_it(self) -> None:
        literal = (
            "WITH a AS (SELECT 1), /* outer /* inner */ b AS (SELECT 2) */ c AS (SELECT 3) "
            "SELECT * FROM a, c"
        )
        assert names_bound(literal) == {"a", "c"}

    def test_a_line_comment_and_a_quoted_marker_between_names(self) -> None:
        """A guard: the tokenizer reads a double-quoted name and a quoted string whole."""
        literal = (
            'WITH a AS (SELECT \'x -- y\'), -- note, b AS (\n"c" AS (SELECT 3) SELECT * FROM a, "c"'
        )
        assert names_bound(literal) == {"a", "c"}

    def test_a_name_quoted_with_backticks_or_brackets_may_hold_two_dashes(self) -> None:
        for quoted in ("`a--b`", "[a--b]"):
            literal = f"WITH {quoted} AS (SELECT 1), c AS (SELECT 2) SELECT * FROM {quoted}, c"
            assert names_bound(literal) == {"a--b", "c"}

    def test_the_comments_of_a_literal_the_tokenizer_cannot_read_are_still_comments(self) -> None:
        literal = "WITH a AS (SELECT 1), /* note */ b AS (SELECT 2) SELECT 'open FROM a, b"
        assert names_bound(literal) == {"a", "b"}

    def test_a_comment_inside_a_comment_ends_at_its_own_end_in_a_literal_the_tokenizer_cannot_read(
        self,
    ) -> None:
        literal = (
            "WITH a AS (SELECT 1), /* outer /* inner */ b AS (SELECT 2) */ c AS (SELECT 3) "
            "SELECT 'open FROM a, c"
        )
        assert names_bound(literal) == {"a", "c"}

    def test_a_body_or_a_parenthesis_longer_than_the_scan_limit_is_read_to_its_end(self) -> None:
        values = "1, " * 20_000
        literal = (
            f"SELECT * FROM (WITH a AS (SELECT 1 FROM t WHERE x IN ({values}1)), b AS (SELECT 2) "
            f"SELECT * FROM a, b WHERE y IN ({values}1)) q JOIN b ON 1 = 1"
        )
        assert [(s.names, s.end) for s in _cte_scopes(literal)] == [
            (["a", "b"], literal.index(") q"))
        ]

    def test_a_comment_is_blanked_where_it_stands(self) -> None:
        literal = "WITH a AS (SELECT 1), -- note\n b AS (SELECT 2) SELECT * FROM a, b"
        blanked = _without_comments(literal)
        assert len(blanked) == len(literal)
        assert blanked.index("\n") == literal.index("\n")
        assert "note" not in blanked


@pytest.mark.parametrize(
    ("statement", "verbs"),
    [
        (
            "INSERT INTO accounts (x) SELECT x FROM bills JOIN cards ON 1 = 1",
            {"accounts": "insert", "bills": "select"},
        ),
        (
            "UPDATE accounts SET x = bills.x FROM bills WHERE accounts.id = bills.id",
            {"accounts": "update", "bills": "select"},
        ),
        (
            "UPDATE o SET o.x = 1 FROM orders o JOIN bills ON 1 = 1",
            {"orders": "update", "bills": "select"},
        ),
        (
            "DELETE FROM accounts USING bills WHERE accounts.id = bills.id",
            {"accounts": "delete", "bills": "select"},
        ),
        (
            "DELETE FROM accounts WHERE id IN (SELECT id FROM bills)",
            {"accounts": "delete", "bills": "select"},
        ),
        (
            "MERGE INTO accounts USING bills ON accounts.id = bills.id WHEN MATCHED THEN UPDATE SET x = bills.x",
            {"accounts": "merge", "bills": "select"},
        ),
        (
            "WITH n AS (SELECT x FROM bills) INSERT INTO accounts (x) SELECT x FROM n",
            {"accounts": "insert", "bills": "select"},
        ),
        ("CREATE TABLE accounts AS SELECT x FROM bills", {"accounts": "insert", "bills": "select"}),
        # An alias inside a subquery is not the target.
        (
            "UPDATE users SET x = 1 WHERE id IN (SELECT id FROM archive users)",
            {"users": "update", "archive": "select"},
        ),
        (
            "INSERT INTO orders (x) SELECT x FROM staging AS orders",
            {"orders": "insert", "staging": "select"},
        ),
        (
            "WITH t AS (SELECT * FROM orders WHERE x = 1) DELETE FROM t WHERE x = 2",
            {"orders": "delete"},
        ),
        # A placeholder the parser refuses.
        ("DELETE FROM accounts WHERE id = %s", {"accounts": "delete"}),
        # Written and read in one statement: the write says more.
        ("INSERT INTO accounts (x) SELECT x FROM accounts WHERE x > 1", {"accounts": "insert"}),
        # Read by one statement and written by a later one.
        (
            "SELECT id FROM accounts; DELETE FROM accounts WHERE id = 1",
            {"accounts": "delete"},
        ),
        (
            "SELECT id FROM accounts; DELETE FROM accounts WHERE id = %s",
            {"accounts": "delete"},
        ),
    ],
)
def test_only_the_target_of_a_write_is_written(statement: str, verbs: dict[str, str]) -> None:
    found = _verbs(f"db.execute({statement!r})")
    assert {name: found.get(name) for name in verbs} == verbs
    assert set(found) <= {*verbs, "cards"}


@pytest.mark.parametrize(
    ("literal", "suffix"),
    [
        ('f"SELECT x FROM level{n} WHERE y = 1"', ".py"),
        ('"SELECT x FROM level%s WHERE y = 1" % n', ".py"),
        ("`SELECT x FROM level${n} WHERE y = 1`", ".ts"),
        ('"SELECT x FROM level#{n} WHERE y = 1"', ".rb"),
        ('"SELECT x FROM level$n WHERE y = 1"', ".kt"),
    ],
)
def test_a_name_that_runs_into_an_interpolation_is_no_table(literal: str, suffix: str) -> None:
    assert _verbs(f"db.execute({literal})", suffix) == {}


@pytest.mark.parametrize("suffix", [".kt", ".php"])
def test_a_dollar_that_no_name_follows_is_part_of_the_table(suffix: str) -> None:
    assert _verbs('db.execute("SELECT x FROM v$ WHERE y = 1")', suffix) == {"v$": "select"}


def test_a_joined_update_writes_the_table_whose_column_it_sets() -> None:
    literal = "UPDATE accounts a JOIN bills b ON a.id = b.id SET b.paid = 1"
    assert dict(SqlStringsDialect()._tables_in(literal)) == {
        "accounts": "select",
        "bills": "update",
    }


def test_a_name_before_a_separate_interpolation_is_kept() -> None:
    assert _verbs('db.execute(f"SELECT x FROM orders {where}")') == {"orders": "select"}
