"""Inline ``typeof import(...)`` type arguments must not flag a TS file as unparsable.

tree-sitter-typescript reads ``load<typeof import("./fixture")>()`` as a
``<`` comparison, so the closing ``>()`` lands in an ERROR node and the file
gets ``has_error`` even though ``tsc`` accepts it (#6559). The same misread
hits ``io<import("./x").T>()`` and the multiline Vitest
``vi.importActual<typeof import('./x')>(...)`` form. The parser recovers by
masking those type-only spans and re-parsing; a file with a genuine syntax
error must still report it.
"""

from __future__ import annotations

from repowise.core.ingestion.parser import ASTParser
from tests.unit.ingestion.parser._helpers import _make_file_info

ISSUE_SOURCE = b"""\
declare function load<T>(): T;
export const result = load<typeof import("./fixture")>();
"""

IMPORT_MEMBER_SOURCE = b"""\
export const r = io<import("./x").T>();
"""

VITEST_MULTILINE_SOURCE = b"""\
export const r = await vi.importActual<typeof import('./x')>(
  './x',
);
"""

NESTED_UNION_SOURCE = b"""\
export const r = load<typeof import("./a") | typeof import("./b")>();
"""

REAL_ERROR_SOURCE = b"""\
export const r = load<typeof import("./x")>(;
"""

CLEAN_SOURCES = (
    # The aliased form already parsed; the recovery must leave it alone.
    b"""\
declare function load<T>(): T;
type Fixture = typeof import("./fixture");
export const result = load<Fixture>();
""",
    # A dynamic import() and a plain typeof are not type arguments.
    b"""\
export const m = await import("./x");
export type T = typeof foo;
""",
)


def _targets(parsed) -> set[str]:
    return {c.target_name for c in parsed.calls}


class TestInlineImportTypeArgument:
    def test_issue_fixture_has_no_parse_error(self, parser: ASTParser) -> None:
        parsed = parser.parse_file(_make_file_info("inline.ts", "typescript"), ISSUE_SOURCE)
        assert parsed.parse_errors == []
        assert "load" in _targets(parsed)

    def test_issue_fixture_keeps_its_import(self, parser: ASTParser) -> None:
        # The recovery masks the type argument to ``any``; the ``./fixture``
        # import edge the misparsed tree still found must survive it.
        parsed = parser.parse_file(_make_file_info("inline.ts", "typescript"), ISSUE_SOURCE)
        assert "./fixture" in {imp.module_path for imp in parsed.imports}

    def test_import_member_type_has_no_parse_error(self, parser: ASTParser) -> None:
        parsed = parser.parse_file(_make_file_info("inline.ts", "typescript"), IMPORT_MEMBER_SOURCE)
        assert parsed.parse_errors == []
        assert "io" in _targets(parsed)

    def test_vitest_multiline_has_no_parse_error(self, parser: ASTParser) -> None:
        # No call assertion: awaited generic calls (``await f<T>(...)``) are
        # not extracted even for valid code today — a separate extractor gap,
        # out of scope for the parse warning fixed here.
        parsed = parser.parse_file(
            _make_file_info("inline.ts", "typescript"), VITEST_MULTILINE_SOURCE
        )
        assert parsed.parse_errors == []

    def test_nested_union_has_no_parse_error(self, parser: ASTParser) -> None:
        parsed = parser.parse_file(_make_file_info("inline.ts", "typescript"), NESTED_UNION_SOURCE)
        assert parsed.parse_errors == []
        assert "load" in _targets(parsed)

    def test_real_syntax_error_still_reported(self, parser: ASTParser) -> None:
        parsed = parser.parse_file(_make_file_info("inline.ts", "typescript"), REAL_ERROR_SOURCE)
        assert parsed.parse_errors != []

    def test_clean_sources_unchanged(self, parser: ASTParser) -> None:
        for source in CLEAN_SOURCES:
            parsed = parser.parse_file(_make_file_info("inline.ts", "typescript"), source)
            assert parsed.parse_errors == []
