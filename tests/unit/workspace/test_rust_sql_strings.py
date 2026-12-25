"""Rust SQL text: which literals are read, and the lines that use them."""

from __future__ import annotations

import pytest

from repowise.core.workspace.extractors.base import ScanContext
from repowise.core.workspace.extractors.data.rust_literals import rust_literals
from repowise.core.workspace.extractors.data.sql_strings import SqlStringsDialect


def _uses(source: str) -> set[tuple[str, str, int]]:
    """``(table, verb, line)`` of every use, the first of a table and the later ones."""
    out = set()
    for c in SqlStringsDialect().extract(ScanContext("svc", "src/db.rs", ".rs", source)):
        table = c.contract_id.removeprefix("data::")
        out.add((table, c.meta["verb"], c.line))
        out |= {(table, p["verb"], p["line"]) for p in c.meta.get("places", [])}
    return out


@pytest.mark.parametrize(
    "literal",
    [
        '"SELECT id FROM users WHERE id = $1"',
        'r#"SELECT id AS "id!" FROM users"#',
        "r\"SELECT id FROM users WHERE a LIKE '\\%'\"",
        '"SELECT id \\\n         FROM users"',
        '"\n    SELECT id\n    FROM users\n    "',
        '"SELECT \\"id\\" FROM users"',
    ],
)
@pytest.mark.parametrize("call", ["sqlx::query!({})", "conn.prepare({})?", "client.query({}, &[])"])
def test_each_literal_form_in_macros_and_calls(call: str, literal: str) -> None:
    source = f"fn load<'a>(x: &'a str) {{\n    {call.format(literal)};\n}}\n"
    assert _uses(source) == {("users", "select", 2)}


def test_literals_are_split_from_lifetimes_characters_and_comments() -> None:
    source = r"""
    // "line comment"
    /* "outer /* "inner" */ still outer" */
    fn f<'a>(q: char) -> &'static str { if q == '"' || q == '\'' { "a" } else { r##"b"#c"## } }
    """
    assert [text for text, _ in rust_literals(source)] == ["a", 'b"#c']


def test_a_name_put_in_at_run_time_is_no_table() -> None:
    source = """fn f() {
    let a = format!("SELECT id FROM {table} WHERE id = 1");
    let b = format!("SELECT id FROM level_{n} WHERE id = 1");
    let c = format!("SELECT a.id FROM files a LEFT JOIN albums b ON a.x = b.id {joins}{filter}");
}
"""
    assert _uses(source) == {("files", "select", 4), ("albums", "select", 4)}


def test_numbered_parameters_leave_the_verb_right() -> None:
    source = 'fn f() { tx.execute("DELETE FROM users WHERE id = ?1 AND a = ?2", p); }\n'
    assert _uses(source) == {("users", "delete", 1)}


def test_a_constant_is_used_where_it_is_read() -> None:
    source = """const FIND: &str = "SELECT id FROM users WHERE id = $1";
pub static REMOVE: &'static str =
    r#"DELETE FROM orders WHERE id = $1"#;
const UNREAD: &str = "SELECT id FROM audit WHERE id = $1";

fn find() { sqlx::query(FIND); }
fn again() { sqlx::query(self::FIND); }
fn remove() { sqlx::query(REMOVE); } // FIND
"""
    assert _uses(source) == {
        ("users", "select", 6),
        ("users", "select", 7),
        ("orders", "delete", 8),
        ("audit", "select", 4),
    }


def test_a_constant_read_in_a_format_text_or_after_a_comment() -> None:
    source = """const ALL: &str = // every user
    "SELECT id FROM users";
fn one() { query(&format!("{ALL} WHERE id = 1")); }
const IN_MACRO: &str = indoc::indoc! {"
    SELECT id FROM orders"};
fn two() { query(IN_MACRO); }
fn none() { log!("{{ALL}} {other}"); }
"""
    assert _uses(source) == {("users", "select", 3), ("orders", "select", 6)}


@pytest.mark.parametrize("odd", ['r#"["\']"#', 'r"C:\\"', 'r#"x " /* "#', "x.r#type", 'r#"x"#'])
def test_an_odd_raw_string_hides_nothing_after_it(odd: str) -> None:
    source = f"""fn a() {{ let x = {odd}; }}
fn b() {{ header("Accept", "*/*"); }}
fn c() {{
    query("SELECT id FROM users");
}}
"""
    assert _uses(source) == {("users", "select", 4)}


def test_a_constant_name_declared_twice_stays_with_its_own_function() -> None:
    source = """fn a() {
    const SQL: &str = "DELETE FROM scans WHERE id = ?";
    query(SQL);
}
fn b() {
    const SQL: &str = "DELETE FROM images WHERE id = ?";
    query(SQL);
}
"""
    assert _uses(source) == {("scans", "delete", 2), ("images", "delete", 6)}


def test_a_const_generic_is_no_constant() -> None:
    source = """fn f<const N: usize>(x: [u8; N]) { let q = "SELECT id FROM users WHERE id = 1"; }
fn g<const M: usize>() { f::<M>() }
"""
    assert _uses(source) == {("users", "select", 1)}


def test_a_public_constant_only_tests_read_here_is_used_where_it_is_written() -> None:
    source = """pub const FIND: &str = "SELECT id FROM users WHERE id = $1";

#[cfg(test)]
mod tests {
    #[test]
    fn finds() { query(super::FIND); }
}
"""
    assert _uses(source) == {("users", "select", 1)}


def test_test_code_uses_no_table() -> None:
    source = """const FIND: &str = "SELECT id FROM users WHERE id = $1";
fn find() { query(FIND); }

#[cfg(test)]
mod tests {
    const SEED: &str = "INSERT INTO seeds (id) VALUES (1)";
    #[test]
    fn finds() {
        query("INSERT INTO users (id) VALUES (1)");
        query(FIND);
        query(SEED);
    }
}
"""
    assert _uses(source) == {("users", "select", 2)}
