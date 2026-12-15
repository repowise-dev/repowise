"""How search_codebase reads a query's shape, pinned at the tool module."""

from __future__ import annotations

import subprocess
import sys

import pytest

from repowise.server.mcp_server.tool_search import (
    _DECISION_DOWNWEIGHT,
    _MIN_RELEVANCE_SCORE,
    _canonical_symbol_query,
    _embedded_identifiers,
    _fetch_limit_for,
    _has_exact_symbol,
    _is_why_shaped,
    _looks_like_code_name,
    _mark_not_the_named_symbol,
    _names_a_path,
    _resolve_mode,
)


@pytest.mark.parametrize(
    "query, mode, expected",
    [
        ("src/app.py::Service", None, "symbol"),
        ("src\\app.py::Service", "auto", "symbol"),
        ("app.py::Service", None, "concept"),
        ("packages/core/src/x.py", None, "path"),
        ("setup.py", None, "path"),
        ("main.go", None, "path"),
        # Not a code extension, so it is not a path; it reads as an identifier.
        ("README.md", None, "symbol"),
        ("what does client/server boundary mean", None, "concept"),
        ("src/app.py?", None, "concept"),
        ("getCurrentUser", None, "symbol"),
        ("Foo.bar", None, "symbol"),
        ("how does parse_file handle errors", None, "hybrid"),
        ("where is ParserRegistry.resolve used", None, "hybrid"),
        ("how does caching work", None, "concept"),
        ("anything", "PATH", "path"),
        ("how it works", "bogus", "concept"),
        ("", None, "concept"),
        # Code punctuation is not a path, even with a "/" inside.
        ('copy_with(path="/echo_headers")', None, "hybrid"),
        ('@GetMapping("/owners/{ownerId}")', None, "hybrid"),
        ("@pytest.mark.anyio", None, "concept"),
        ("def send(", None, "concept"),
        ("Add (optional) support", None, "concept"),
        # Paths, and the explicit mode, are untouched.
        ("httpx/_client.py", None, "path"),
        ("src/a/b.ts", None, "path"),
        ("@angular/core/src/x.ts", None, "path"),
        ("app/(auth)/page.tsx", None, "path"),
        ('copy_with(path="/x")', "path", "path"),
        ("copy_with", None, "symbol"),
    ],
)
def test_resolve_mode(query: str, mode: str | None, expected: str) -> None:
    assert _resolve_mode(query, mode) == expected


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("class Article", "Article"),
        ("class Article(", "Article"),
        ("class Article.", "Article"),
        ("def get_queryset", "get_queryset"),
        ("pub fn new_client", "new_client"),
        ("export interface Props", "Props"),
        ("struct Router {", "Router"),
        ("func HandleFunc", "HandleFunc"),
        ("impl Display", "Display"),
        # Prose, or a name the index does not hold, stays a search.
        ("type checking", None),
        ("class based views", None),
        ("class Missing", None),
        ("Article", None),
    ],
)
def test_a_declaration_query_names_its_symbol(query: str, expected: str | None) -> None:
    from repowise.server.mcp_server._query_shape import declared_name

    names = {"Article", "get_queryset", "new_client", "Props", "Router", "HandleFunc", "Display"}
    assert declared_name(query, names) == expected


def test_identifier_shapes() -> None:
    assert _canonical_symbol_query(" src\\a.py::Foo ") == ("src/a.py", "Foo")
    assert _canonical_symbol_query("a.py::Foo") is None
    assert _embedded_identifiers("why does ParserRegistry.resolve call load_spec") == [
        "ParserRegistry.resolve",
        "load_spec",
    ]
    assert _embedded_identifiers("plain english words only") == []


def test_exact_symbol_and_relevance_constants() -> None:
    symbols = [{"name": "method", "qualified_name": "pkg::Class::method"}]
    assert _has_exact_symbol(["Class.method"], symbols)
    assert not _has_exact_symbol(["other"], symbols)
    assert (_MIN_RELEVANCE_SCORE, _DECISION_DOWNWEIGHT) == (0.03, 0.6)
    assert _fetch_limit_for(10, None) == 30
    assert _fetch_limit_for(10, "test") == 60
    assert _is_why_shaped("why is the cache here")
    assert not _is_why_shaped("cache eviction")


def test_the_shape_module_loads_no_registry_or_database() -> None:
    code = (
        "import sys; import repowise.server.mcp_server._query_shape; "
        "print(sorted(m for m in sys.modules if m == 'sqlalchemy' "
        "or m.startswith(('repowise.core.registry', 'repowise.core.persistence', "
        "'repowise.core.ingestion'))))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


# A made-up repo's symbol table: what `_embedded_identifiers(query, names)`
# validates tokens against. The name set also answers for each lowered name,
# which is how a caller turns on the case-insensitive leg.
_INDEXED = ["executeWithTool", "proxyExecute", "OpenAIProvider", "Session", "refresh", "load_spec"]
_NAMES = {*_INDEXED, *(n.lower() for n in _INDEXED)}


@pytest.mark.parametrize(
    "query, expected",
    [
        # lowerCamel: the shape regex alone misses both.
        ("how does executeWithTool call proxyExecute", ["executeWithTool", "proxyExecute"]),
        # Acronym inside a CamelCase name.
        ("where is OpenAIProvider defined", ["OpenAIProvider"]),
        # Dotted: the chain counts when its last part names a symbol.
        ("what does client.proxyExecute return", ["client.proxyExecute"]),
        ("when is Session.refresh called", ["Session.refresh"]),
        ("how does load_spec work", ["load_spec"]),
        # Case-insensitive after case-sensitive, for mixed-case tokens.
        ("where is openAIProvider", ["openAIProvider"]),
        # Language and product words name no symbol, so they are not identifiers.
        ("how does the TypeScript SDK differ from the Python one", []),
        ("does JavaScript support this", []),
        # A capitalised sentence word never folds onto a lowercase symbol.
        ("Refresh the token", []),
    ],
)
def test_embedded_identifiers_validated_against_the_symbol_table(query, expected) -> None:
    assert _embedded_identifiers(query, _NAMES) == expected


def test_a_language_word_is_an_identifier_only_when_a_symbol_carries_it() -> None:
    assert _embedded_identifiers("how does TypeScript work", {"TypeScript"}) == ["TypeScript"]
    # Unvalidated, the shape regex keeps its old reading.
    assert _embedded_identifiers("how does TypeScript work") == ["TypeScript"]


def test_resolve_mode_routes_on_validated_identifiers() -> None:
    assert _resolve_mode("how does executeWithTool work", None, _NAMES) == "hybrid"
    assert _resolve_mode("how does the TypeScript client work", None, _NAMES) == "concept"


# Go exports plain English words as methods and types.
_ONE_HUMP = {"Add", "Fixes", "Client", "Do", "API", "HTTPClient", "TypeScript"}


@pytest.mark.parametrize(
    "query",
    [
        "Add support for retries in the transport",
        "Fixes a panic when the pool is closed twice",
        "Client should retry when the API returns 503",
    ],
)
def test_a_one_hump_word_in_prose_is_not_an_identifier(query) -> None:
    assert _embedded_identifiers(query, _ONE_HUMP) == []
    assert _resolve_mode(query, None, _ONE_HUMP) == "concept"


@pytest.mark.parametrize(
    "query, expected",
    [
        ("support for `Add` in the transport", ["Add"]),
        ("why does `the API` reject retries", ["API"]),
        ("calling Add() twice panics", ["Add"]),
        ("retries in Client.Do are lost", ["Client.Do"]),
        ("the transport calls x.Add on close", ["x.Add"]),
        # Multi-hump names are validated as before, in prose too.
        ("HTTPClient should retry on TypeScript errors", ["HTTPClient", "TypeScript"]),
    ],
)
def test_a_one_hump_word_in_code_context_is_an_identifier(query, expected) -> None:
    assert _embedded_identifiers(query, _ONE_HUMP) == expected
    assert _resolve_mode(query, None, _ONE_HUMP) == "hybrid"


_FRAMED = {"Add", "Fixes", "Client", "Session", "Router", "Handler", "Config", "Base64"}


@pytest.mark.parametrize(
    "query, expected",
    [
        ("where is Session defined", ["Session"]),
        ("what does Client do", ["Client"]),
        ("Session class", ["Session"]),
        ("the Router struct", ["Router"]),
        ("how is Handler implemented", ["Handler"]),
        ("find Config", ["Config"]),
        ("Client::new", ["Client"]),
        ("Add::new()", ["Add"]),
        # A digit makes it more than a word, so it is validated as before.
        ("decode with Base64 fails", ["Base64"]),
    ],
)
def test_a_one_hump_word_in_a_lookup_frame_is_an_identifier(query, expected) -> None:
    assert _embedded_identifiers(query, _FRAMED) == expected
    assert _resolve_mode(query, None, _FRAMED) == "hybrid"


@pytest.mark.parametrize(
    "query",
    [
        "Add support for custom headers",
        "Fixes a panic when the pool is closed",
        "Client should retry on 503",
        "Add function to retry",
        "Add type annotations",
        "Add class for Config",
        "Find Client retry bug",
        "Show Client errors in the UI",
        "Open Config file fails",
        "The Client type is wrong",
        "Fix the Client type error",
        "Add the Client class",
        "Show Session timeout in the dashboard",
        "Add (optional) support for retries",
    ],
)
def test_issue_text_with_one_hump_names_stays_concept(query) -> None:
    assert _embedded_identifiers(query, _FRAMED) == []
    assert _resolve_mode(query, None, _FRAMED) == "concept"


@pytest.mark.parametrize(
    "token",
    [
        "executeToolWithRetryBackoff",
        "getToolkitMigrationPlan",
        "AnthropicStreamingAdapter",
        "validate_trigger_nonce",
        "OpenAIProvider",
        "MAX_RETRIES",
        "client.proxyExecute",
    ],
)
def test_code_shaped_names(token) -> None:
    assert _looks_like_code_name(token)


@pytest.mark.parametrize(
    "token",
    [
        "TypeScript",
        "JavaScript",
        "GitHub",
        "PostgreSQL",
        "iPhone",
        "macOS",
        "Python",
        "API",
        "AuthService login",
    ],
)
def test_product_and_language_words_are_not_code_shaped(token) -> None:
    assert not _looks_like_code_name(token)


def test_a_module_path_is_not_a_missing_symbol() -> None:
    paths = ["app/services/mcp_tools/_tools_search.py", "src/client.ts"]
    assert _names_a_path("app.services.mcp_tools", paths)
    assert _names_a_path("_tools_search", paths)
    assert not _names_a_path("validate_trigger_nonce", paths)


def test_pages_for_a_missing_symbol_are_labelled_and_capped() -> None:
    items = [{"confidence_score": 0.9}, {"confidence_score": 0.2}, {}]
    _mark_not_the_named_symbol(items)
    assert {item["relation"] for item in items} == {"related, not the named symbol"}
    assert [item.get("confidence_score") for item in items] == [0.45, 0.2, None]


@pytest.mark.parametrize(
    "query, parts",
    [
        ("short_code|share_code|public_code", ["short_code", "share_code", "public_code"]),
        (r"\b(path_origin|code_origin)\b", ["path_origin", "code_origin"]),
        ("(?:a_b|c_d)", ["a_b", "c_d"]),
        ("def run|def stop", ["def run", "def stop"]),
        (r"enqueue\(|dequeue\(", ["enqueue(", "dequeue("]),
        ("config.yaml|setup.py", ["config.yaml", "setup.py"]),
        ("a|a|b", ["a", "b"]),
    ],
)
def test_an_alternation_is_split_into_literal_parts(query, parts) -> None:
    from repowise.server.mcp_server._query_shape import alternation_parts, query_pattern

    assert alternation_parts(query) == parts
    assert query_pattern(query) == ("alternation", parts)


@pytest.mark.parametrize("query", ["a|b(c|d)", r"\w+|foo", "a||b", "a|", "plain words", "x ||"])
def test_a_query_that_is_not_a_literal_alternation_is_not_split(query) -> None:
    from repowise.server.mcp_server._query_shape import alternation_parts

    assert alternation_parts(query) is None


@pytest.mark.parametrize(
    "query, needle",
    [
        (r"enqueue_index\(", "enqueue_index("),
        (r"_NON_READY_GRACE\s*=", "_NON_READY_GRACE"),
        (r"class \w+Analyzer\b", "Analyzer"),
        (r"^from app\.core import", "from app.core import"),
        (r"[a-z]+_origin", "_origin"),
        (r"\bfoo\b", "foo"),
        (r"(?i)retry_limit\s*=", None),
        (r"x\d+", None),
    ],
)
def test_a_regex_query_compiles_with_its_required_text(query, needle) -> None:
    from repowise.server.mcp_server._query_shape import query_pattern, required_literal

    kind, pattern = query_pattern(query)
    assert kind == "regex"
    assert required_literal(pattern) == needle


@pytest.mark.parametrize(
    "query",
    [
        "scan_literal",
        "how does the cache work?",
        r"packages\server\src\app.py",
        r"packages\server\src\repowise",
        "packages/web/src/app/repos/[id]/page.tsx",
        "user authentication session tokens",
        "(a+)+b",  # backtracks without bound: not run as a regex
        r"([a-z]*)*x",
        r"(a|aa)+$",
        r"src\.github\workflows",  # a Windows path, though \. is an escape
    ],
)
def test_names_paths_prose_and_runaway_patterns_are_not_regexes(query) -> None:
    from repowise.server.mcp_server._query_shape import query_pattern

    assert query_pattern(query) is None


def test_a_regex_is_searched_one_line_at_a_time() -> None:
    from repowise.server.mcp_server._line_hits import _regex_lines
    from repowise.server.mcp_server._query_shape import regex_query

    lines = ["x = 1", "import os", "foo", "bar = 2"]
    assert _regex_lines(lines, regex_query(r"^import os$"), float("inf")) == ([(2, "import os")], 0)
    # A class that could match a newline never joins two lines.
    assert _regex_lines(lines, regex_query(r"foo\s+bar"), float("inf")) == ([], 0)


def test_an_over_long_line_is_counted_not_searched() -> None:
    from repowise.server.mcp_server._line_hits import MAX_REGEX_LINE_CHARS, _regex_lines
    from repowise.server.mcp_server._query_shape import regex_query

    lines = ["a" * (MAX_REGEX_LINE_CHARS + 1) + " def x(", "def y("]
    assert _regex_lines(lines, regex_query(r"def \w+\("), float("inf")) == ([(2, "def y(")], 1)


def test_every_alternative_is_returned_for_the_caller_to_cap() -> None:
    from repowise.server.mcp_server._query_shape import _MAX_ALTERNATIVES, alternation_parts

    names = [f"name_{i}" for i in range(_MAX_ALTERNATIVES + 2)]
    assert alternation_parts("|".join(names)) == names


def test_a_regex_with_backslashes_is_not_a_path() -> None:
    assert _resolve_mode(r"_MAX_\w+_BYTES", None) == "concept"
    assert _resolve_mode(r"src\app\main.py", None) == "path"


@pytest.mark.parametrize(
    "query, branches",
    [
        (
            "nothing to launch|is at .* but this CLI is|orphaned",
            [
                ("nothing to launch", "nothing to launch"),
                (" but this CLI is", "is at .* but this CLI is"),
                ("orphaned", "orphaned"),
            ],
        ),
        (r"retry_limit\s*=|foo\d+", [("retry_limit", r"retry_limit\s*="), ("foo", r"foo\d+")]),
        (r"hello there|\d+", [("hello there", "hello there"), (None, r"\d+")]),
        # The alternatives of the issue's shape: the middle one has no literal.
        (r"hello there|conn.*47821", [("hello there", "hello there"), ("47821", "conn.*47821")]),
    ],
)
def test_an_alternation_regex_names_each_alternatives_literal(query, branches) -> None:
    from repowise.server.mcp_server._query_shape import branch_literals, query_pattern

    kind, pattern = query_pattern(query)
    assert kind == "regex"
    assert branch_literals(pattern) == branches


@pytest.mark.parametrize(
    "query",
    [
        r"x(?:foo|bar)y",  # the alternation sits below the top level
        r"class \w+Analyzer\b",  # not an alternation at all
    ],
)
def test_a_regex_that_is_not_a_bare_alternation_names_no_branch_literals(query) -> None:
    from repowise.server.mcp_server._query_shape import branch_literals, query_pattern

    kind, pattern = query_pattern(query)
    assert kind == "regex"
    assert branch_literals(pattern) is None


def test_a_case_insensitive_alternation_names_no_branch_literals() -> None:
    import re

    from repowise.server.mcp_server._query_shape import branch_literals

    assert branch_literals(re.compile("error|warn", re.IGNORECASE)) is None


@pytest.mark.parametrize(
    "query, branches",
    [
        (r"ab|foo\d+", [(None, "ab"), ("foo", r"foo\d+")]),  # a run under 3 characters
    ],
)
def test_a_short_literal_run_names_no_branch_literal(query, branches) -> None:
    from repowise.server.mcp_server._query_shape import branch_literals, query_pattern

    kind, pattern = query_pattern(query)
    assert kind == "regex"
    assert branch_literals(pattern) == branches


def test_a_class_starting_with_a_bracket_keeps_its_bar_from_the_split() -> None:
    """A ``]`` right after ``[`` (or ``[^``) is a class member, so a ``|``
    inside such a class stays off the top-level split and each alternative
    keeps its own text in the branch sources."""
    import re

    from repowise.server.mcp_server._query_shape import branch_literals

    assert branch_literals(re.compile(r"[]a|b]|cool")) == [
        (None, r"[]a|b]"),
        ("cool", "cool"),
    ]
    assert branch_literals(re.compile(r"[^]x]|cool")) == [
        (None, r"[^]x]"),
        ("cool", "cool"),
    ]
