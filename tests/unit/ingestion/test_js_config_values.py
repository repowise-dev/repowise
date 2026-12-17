"""Unit tests for reading JS/TS config text in ``js_config_values``."""

from __future__ import annotations

from repowise.core.ingestion.languages.js_config_values import (
    TEST_SETUP_KEYS,
    plugin_path_arguments,
    strip_comments,
    value_spans,
)


class TestStripComments:
    def test_drops_block_and_line_comments(self) -> None:
        assert strip_comments(b"a /* b */ c // d\ne") == b"a  c \ne"

    def test_comment_markers_inside_strings_stay(self) -> None:
        assert strip_comments(b'x("docs/*"); y /* c */') == b'x("docs/*"); y '
        assert strip_comments(b"x('a//b', `c/*d`)") == b"x('a//b', `c/*d`)"

    def test_trailing_line_comment_after_code_is_dropped(self) -> None:
        assert strip_comments(b'a(), // b("c")\nd') == b"a(), \nd"

    def test_unquoted_url_is_not_a_comment(self) -> None:
        assert strip_comments(b"u: https://example.com") == b"u: https://example.com"

    def test_escaped_quote_does_not_end_the_string(self) -> None:
        assert strip_comments(b'"a\\"/*b" // c') == b'"a\\"/*b" '

    def test_quote_without_a_close_on_its_line_opens_no_string(self) -> None:
        # The apostrophe in a regex literal must not hide the comments after it.
        text = b"const re = /it's/;\n// setupFiles: ['./old.ts']\nexport default {}\n"
        assert strip_comments(text) == b"const re = /it's/;\n\nexport default {}\n"
        assert value_spans(text, TEST_SETUP_KEYS) == []
        assert strip_comments(b"`a\nb` // c") == b"`a\nb` "


def test_a_plugin_call_with_no_argument_names_no_path():
    config = b'plugins: [firstPlugin(), secondPlugin( ), thirdPlugin("./src/i18n/request.ts")]'
    assert plugin_path_arguments(config) == ["./src/i18n/request.ts"]
