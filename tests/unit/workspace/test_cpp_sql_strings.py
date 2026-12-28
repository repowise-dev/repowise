"""C and C++ SQL string consumer extraction."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.workspace.contracts import Contract
from repowise.core.workspace.extractors.base import ScanContext
from repowise.core.workspace.extractors.data import DataExtractor
from repowise.core.workspace.extractors.data.sql_strings import SqlStringsDialect, _cpp_literals


def _contracts(source: str, suffix: str = ".cpp") -> list[Contract]:
    ctx = ScanContext("service", "src/query" + suffix, suffix, source)
    return SqlStringsDialect().extract(ctx)


@pytest.mark.parametrize(
    "suffix",
    [".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".inc", ".inl", ".ipp", ".tpp"],
)
def test_queries_in_all_cpp_extensions(suffix: str) -> None:
    source = r"""
    snprintf(q, sizeof(q), "DELETE FROM item%s WHERE id=%u", postfix(), id);
    query("SELECT id FROM members%s, player%s WHERE id = %u");
    query("REPLACE INTO %s SELECT * FROM %splayer%s WHERE id=%u");
    query("SELECT id " /* adjacent */ "FROM groups%s WHERE id=%u");
    auto q = std::string("INSERT INTO blocks") + postfix() + " (lo) VALUES ";
    query("SELECT word FROM words");
    query("INSERT INTO pairs(a, b) VALUES (%u, %u)");
    query(R"sql(SELECT * FROM raw_table WHERE text = 'quoted " value')sql");
    query("SELECT * FROM escaped WHERE note=\"quoted\"");
    // "INSERT INTO ignored%s VALUES (1)"
    /* "SELECT * FROM disabled" */
    """
    assert suffix in SqlStringsDialect.extensions
    assert {c.contract_id for c in _contracts(source, suffix)} == {
        "data::item",
        "data::members",
        "data::player",
        "data::groups",
        "data::blocks",
        "data::words",
        "data::pairs",
        "data::raw_table",
        "data::escaped",
    }


@pytest.mark.parametrize(
    "table", ["%s", "`%s`", "%s.%s", "%s.player", "sales.%s", "%s_%s", "log_%s", "%s_log"]
)
def test_dynamic_names_are_not_fabricated(table: str) -> None:
    for query in (f"SELECT * FROM {table}", f"UPDATE {table} SET value=1"):
        assert _contracts(f'query("{query}");') == []


def test_static_printf_fragments() -> None:
    contracts = _contracts('query("SELECT * FROM item%s, shard%02d, %splayer%s");')
    assert {c.contract_id for c in contracts} == {"data::item", "data::shard", "data::player"}


def test_comments_and_other_tokens_never_join_strings() -> None:
    assert [s for s, _ in _cpp_literals('"x" /* c1 */ + foo + /* c2 */ "y"')] == ["x", "y"]
    assert [s for s, _ in _cpp_literals('"x" /* c1 */ /* c2 */ "y"')] == ["xy"]
    source = '#include "x.h"\n' + ("/* banner */ int n;\n" * 2000)
    source += 'query("SELECT * FROM accounts");'
    assert {c.contract_id for c in _contracts(source)} == {"data::accounts"}


def test_prefixes_escapes_digit_separators_and_macro_continuation() -> None:
    source = r"""
    int n = 1'000;
    auto ch = 'x';
    query(L"SELECT * FROM one");
    query(u8"SELECT * FROM two");
    query(u"SELECT * FROM three");
    query(U"SELECT * FROM four");
    query("SELECT * FROM five WHERE s = \"x\"");
    #define QUERY "SELECT id " \
        "FROM six"
    """
    assert {c.contract_id for c in _contracts(source)} == {
        "data::one",
        "data::two",
        "data::three",
        "data::four",
        "data::five",
        "data::six",
    }


def test_split_verb_survives_dispatcher(tmp_path: Path) -> None:
    (tmp_path / "query.cpp").write_text('query("SE" "LECT * FROM accounts");', encoding="utf-8")
    assert any(c.contract_id == "data::accounts" for c in DataExtractor().extract(tmp_path, "svc"))


def test_replace_is_cpp_only_and_uppercase() -> None:
    contracts = _contracts('query("REPLACE INTO records VALUES (1)");')
    assert [(c.contract_id, c.meta["verb"]) for c in contracts] == [("data::records", "insert")]
    assert not _contracts('query("Replace into place (1)");')
    assert not _contracts('query("REPLACE INTO records VALUES (1)");', ".py")
    assert not _contracts('value.replace("foo", "bar")', ".cpp")


def test_nonraw_literals_do_not_span_lines() -> None:
    source = 'const char *broken = \'x\nquery("SELECT * FROM accounts");'
    assert {c.contract_id for c in _contracts(source)} == {"data::accounts"}


def _extract_file(tmp_path: Path, source: str, suffix: str = ".cpp") -> list[Contract]:
    (tmp_path / ("query" + suffix)).write_text(source, encoding="utf-8")
    return DataExtractor().extract(tmp_path, "service")


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('query("select id, name " "from player%s ");', "data::player"),
        ('query("SELECT id FROM" " accounts");', "data::accounts"),
        ('query("  REPLACE INTO records VALUES (1)");', "data::records"),
        # Comments the lexer skips between adjacent literals must not stop the file gate.
        ('query("SELECT" // columns\n        " * FROM accounts");', "data::accounts"),
        ('query("SEL" // split verb\n        "ECT * FROM accounts");', "data::accounts"),
    ],
)
def test_dispatcher_recognizes_split_sql(tmp_path: Path, source: str, expected: str) -> None:
    assert {c.contract_id for c in _extract_file(tmp_path, source)} == {expected}


def test_dispatcher_keeps_other_languages_gating(tmp_path: Path) -> None:
    assert _extract_file(tmp_path, 'q = "sElEcT * FROM records"', ".py") == []


def test_dispatcher_splices_line_comments(tmp_path: Path) -> None:
    source = '// ignored \\\nquery("SELECT * FROM hidden");\nquery("SELECT * FROM visible");'
    contracts = _extract_file(tmp_path, source)
    assert [(c.contract_id, c.line) for c in contracts] == [("data::visible", 3)]


@pytest.mark.parametrize(
    "table",
    [
        "shard%s.players",
        "shard%s /* schema */ . players",
        "shard%s -- schema\\n. players",
        "%splayer_",
        "a%sb",
        "`shard%s`.players",
    ],
)
def test_dispatcher_rejects_dynamic_components(tmp_path: Path, table: str) -> None:
    assert _extract_file(tmp_path, f'query("SELECT * FROM {table}");') == []


def test_dispatcher_accepts_boundary_fragments(tmp_path: Path) -> None:
    contracts = _extract_file(tmp_path, 'query("SELECT * FROM %splayer%s");')
    assert {c.contract_id for c in contracts} == {"data::player"}


def test_dispatcher_raw_prefix_requires_boundary(tmp_path: Path) -> None:
    source = 'auto x = wrongR"(SELECT * FROM hidden)"; query(R"(SELECT * FROM visible)");'
    assert {c.contract_id for c in _extract_file(tmp_path, source)} == {"data::visible"}


@pytest.mark.parametrize("prefix", ["u8", "u", "U", "L"])
def test_dispatcher_reads_prefixed_raw_literals(tmp_path: Path, prefix: str) -> None:
    # A delimited raw literal fails the plain-string checks, so only the raw-literal gate lets it in;
    # the `r"` closing "bar" has no `(` within a delimiter's reach and opens nothing.
    source = (
        f'auto name = "bar";\nint unused = 0;\nquery({prefix}R"sql(SELECT id FROM accounts)sql");'
    )
    assert {c.contract_id for c in _extract_file(tmp_path, source)} == {"data::accounts"}


def test_dispatcher_rejects_raw_prefix_glued_to_identifier(tmp_path: Path) -> None:
    assert _extract_file(tmp_path, 'auto x = idu8R"sql(SELECT id FROM hidden)sql";') == []


def test_character_literal_ends_a_run_of_adjacent_literals() -> None:
    assert list(_cpp_literals('"SELECT id FROM " \'x\' "accounts"')) == [
        ("SELECT id FROM ", 0),
        ("accounts", 22),
    ]


@pytest.mark.parametrize("comment", ["/* note", "-- note"])
def test_unterminated_comment_after_fragment_is_no_qualifier(tmp_path: Path, comment: str) -> None:
    source = f'query("SELECT * FROM player%s {comment}");'
    assert {c.contract_id for c in _extract_file(tmp_path, source)} == {"data::player"}


def test_dispatcher_handles_raw_newlines_and_disabled_preprocessor(tmp_path: Path) -> None:
    source = '#if 0\nquery(R"sql(SELECT id\nFROM accounts)sql");\n#endif'
    assert {c.contract_id for c in _extract_file(tmp_path, source)} == {"data::accounts"}


@pytest.mark.timeout(5)
def test_dispatcher_handles_repeated_unterminated_constructs(tmp_path: Path) -> None:
    source = "select (" * 20000 + ' query("SELECT * FROM accounts");'
    assert {c.contract_id for c in _extract_file(tmp_path, source)} == {"data::accounts"}
    source = "/* " * 20000 + ' query("SELECT * FROM hidden");'
    assert _extract_file(tmp_path, source) == []


@pytest.mark.parametrize(
    "source",
    [
        'query("SELECT" /* columns */ " * FROM accounts");',
        'query("SELEC" "T * FROM accounts");',
        'query(R"sql(SELECT "id"\nFROM accounts)sql");',
    ],
)
def test_dispatcher_adjacent_comments_and_quoted_raw_sql(tmp_path: Path, source: str) -> None:
    assert {c.contract_id for c in _extract_file(tmp_path, source)} == {"data::accounts"}


def test_whitespace_before_dynamic_schema_qualifier(tmp_path: Path) -> None:
    assert _extract_file(tmp_path, 'query("SELECT * FROM shard%s . players");') == []


def test_like_pattern_is_not_a_printf_specifier(tmp_path: Path) -> None:
    source = """query("SELECT n LIKE 'a%' FROM users");"""
    assert {c.contract_id for c in _extract_file(tmp_path, source)} == {"data::users"}


def test_non_cpp_table_can_match_internal_marker(tmp_path: Path) -> None:
    source = 'q = "SELECT * FROM __repowise_dynamic_table__"'
    assert {c.contract_id for c in _extract_file(tmp_path, source, ".py")} == {
        "data::__repowise_dynamic_table__"
    }


@pytest.mark.parametrize(
    "source",
    [
        r'query("SELECT id\nFROM users");',
        r'query("SELECT id\tFROM users");',
        'query("SELECT id \\\nFROM users");',
    ],
    ids=["newline-escape", "tab-escape", "line-continuation"],
)
def test_escapes_before_clause_words_pass_the_file_gate(tmp_path: Path, source: str) -> None:
    assert {c.contract_id for c in _extract_file(tmp_path, source)} == {"data::users"}


def test_lowercase_printf_log_is_not_sql(tmp_path: Path) -> None:
    source = r'printf("delete from cache failed: %s\n", e);'
    assert _extract_file(tmp_path, source) == []


@pytest.mark.timeout(5)
def test_long_printf_width_does_not_backtrack(tmp_path: Path) -> None:
    source = 'query("SELECT * FROM users WHERE x = %' + "0" * 8000 + '");'
    assert {c.contract_id for c in _extract_file(tmp_path, source)} == {"data::users"}


@pytest.mark.timeout(5)
def test_long_comment_lines_are_scanned_once(tmp_path: Path) -> None:
    # Many candidate literals inside one long C++ line comment, then a literal that is not SQL.
    source = "// " + '"SELECT" // ' * 20000 + '\nconst char* fragment = " FROM accounts";'
    assert _extract_file(tmp_path, source) == []
    # Many short comment lines, each holding a verb-prefix literal.
    source = '// "s"\n' * 20000 + 'int x;\nconst char* z = " from accounts";\n'
    assert _extract_file(tmp_path, source) == []
    # Many placeholders inside one long SQL comment of a query.
    source = 'query("SELECT * FROM accounts -- ' + "%s -- " * 20000 + '");'
    assert {c.contract_id for c in _extract_file(tmp_path, source)} == {"data::accounts"}
