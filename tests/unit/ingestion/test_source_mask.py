"""mask_source on JSX: text between tags is not a string or a regex literal."""

from __future__ import annotations

import pytest

from repowise.core.ingestion.source_mask import can_mask, mask_source


def test_an_apostrophe_in_jsx_text_does_not_mask_the_next_line() -> None:
    text = "<p>Don't</p>\nconst a = Card;\n"

    # The apostrophe still opens a string, but only to the end of its line.
    assert mask_source(text, ".tsx", strings=True) == "<p>Don'     \nconst a = Card;\n"


def test_a_closing_tag_is_not_a_regex_literal() -> None:
    text = "  </Card>\n"

    assert mask_source(text, ".tsx", strings=True) == text


def test_a_self_closing_tag_after_a_braced_attribute_is_not_a_regex_literal() -> None:
    text = (
        "const a = <Item id={id} />; run(a);\n"
        "const b = <Row {...p} />;\n"
        "function f() {\n  return <Cell\n    on={() => g(1)}\n  />;\n}\n"
    )

    assert mask_source(text, ".tsx", strings=True) == text


@pytest.mark.parametrize(
    "text, expected",
    [
        ("const r = {a: 1}\n/>/.test(s)\n", "const r = {a: 1}\n/  .test(s)\n"),
        ("if (a) {}\n/>'/.test(s); run('x');\n", "if (a) {}\n/   .test(s); run(' ');\n"),
        ("if (xreturn <b) {}\n/>/.test(s)\n", "if (xreturn <b) {}\n/  .test(s)\n"),
    ],
    ids=["regex-after-object", "regex-after-block", "comparison-after-name-ending-return"],
)
def test_a_slash_after_a_brace_outside_a_tag_still_opens_a_regex(text, expected) -> None:
    assert mask_source(text, ".ts", strings=True) == expected


@pytest.mark.parametrize(
    "head",
    ["if (this.return < max) {", "if (this .\n    return < max) {"],
    ids=["member-return", "member-return-across-a-line-break"],
)
def test_a_member_named_return_opens_no_tag(head) -> None:
    text = head + "\n  return items.map(x => <Row b={x} />);\n}\n"

    assert mask_source(text, ".tsx", strings=True) == text


def test_template_literals_still_span_lines() -> None:
    text = "const t = `a\nCard`;\n"

    assert mask_source(text, ".ts", strings=True) == "const t = ` \n    `;\n"


def test_an_object_literal_inside_an_interpolation_does_not_end_it() -> None:
    text = "const t = `${{a: 1}.a + fetch(url)}`;\n"
    assert mask_source(text, ".js", strings=True) == text


def test_nested_templates_resume_the_outer_template_after_their_own_brace() -> None:
    text = "const t = `a${`b${x}c`}d`;\n"
    assert mask_source(text, ".ts", strings=True) == "const t = ` ${` ${x} `} `;\n"


def test_a_regex_literal_is_still_masked() -> None:
    assert mask_source("const r = /ab/;\n", ".ts", strings=True) == "const r = /   ;\n"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # A backslash keeps the quote from closing a raw string too: one string.
        ('x = r"a\\"b"\ny = "c"\n', 'x = r"    "\ny = " "\n'),
        ("x = rb'a\\'b'\ny = 'c'\n", "x = rb'    '\ny = ' '\n"),
        # An escaped backslash still lets the next quote close it.
        ('x = r"a\\\\"\ny = "c"\n', 'x = r"   "\ny = " "\n'),
    ],
)
def test_a_python_raw_string_ends_where_python_ends_it(text: str, expected: str) -> None:
    assert mask_source(text, ".py", strings=True) == expected


def test_a_slash_in_a_character_class_does_not_end_a_regex_literal() -> None:
    text = "s.replace(/[\\\\/]+$/, '');\nf(`${B}/a/b`);\n"
    assert mask_source(text, ".js") == "s.replace(/        , '');\nf(`${B}/a/b`);\n"


def test_a_regex_literal_keeps_an_escaped_line_end() -> None:
    assert mask_source("r = /a\\\nb/;\n", ".js") == "r = /  \n  ;\n"


@pytest.mark.parametrize(
    "text",
    [
        'const a = i++ / 2; fetch("/api/x");',
        'const a = i-- / 2; fetch("/api/x");',
        'const a = x! / 2; fetch("/api/x");',
        'const a = arr[0]! / 2; fetch("/api/x");',
        'const a = fn()! / 2; fetch("/api/x");',
    ],
    ids=["postfix-increment", "postfix-decrement", "non-null", "non-null-index", "non-null-call"],
)
def test_a_slash_after_postfix_update_or_non_null_is_division(text: str) -> None:
    masked = mask_source(text, ".ts", strings=True)

    assert len(masked) == len(text)
    assert masked == text.replace("/api/x", "      ")


@pytest.mark.parametrize(
    "text, expected",
    [
        ("!/x/.test(s)", "!/  .test(s)"),
        ("return !/x/.test(s)", "return !/  .test(s)"),
        ("return!/x/.test(s)", "return!/  .test(s)"),
        ("a + /x/.source", "a + /  .source"),
        ("a+ +/x/", "a+ +/  "),
        ("(a) + /x/", "(a) + /  "),
    ],
    ids=[
        "unary-bang",
        "return-bang",
        "minified-return-bang",
        "plus-regex",
        "unary-plus-regex",
        "grouped-plus-regex",
    ],
)
def test_a_slash_after_bang_or_plus_still_opens_a_regex(text: str, expected: str) -> None:
    masked = mask_source(text, ".ts", strings=True)

    assert len(masked) == len(text)
    assert masked == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            'const a = i++ /* gap */ / 2; fetch("/api/x");',
            'const a = i++           / 2; fetch("      ");',
        ),
        (
            'const a = x! /* gap */ / 2; fetch("/api/x");',
            'const a = x!           / 2; fetch("      ");',
        ),
        (
            "const a = i++ // gap\n / 2; fetch('/api/x');",
            "const a = i++       \n / 2; fetch('      ');",
        ),
        (
            "const a = x! // gap\n / 2; fetch('/api/x');",
            "const a = x!       \n / 2; fetch('      ');",
        ),
        (
            'const a = i /* gap */ ++ / 2; fetch("/api/x");',
            'const a = i           ++ / 2; fetch("      ");',
        ),
        (
            'const a = (x)! / 2; fetch("/api/x");',
            'const a = (x)! / 2; fetch("      ");',
        ),
        (
            'const a = fn()! / 2; fetch("/api/x");',
            'const a = fn()! / 2; fetch("      ");',
        ),
        (
            'const a = obj.if()! / 2; fetch("/api/x");',
            'const a = obj.if()! / 2; fetch("      ");',
        ),
        (
            'const a = this.#return! / 2; fetch("/api/x");',
            'const a = this.#return! / 2; fetch("      ");',
        ),
        (
            'const a = x\u200c++ / 2; fetch("/api/x");',
            'const a = x\u200c++ / 2; fetch("      ");',
        ),
        (
            'const a = x\u200d++ / 2; fetch("/api/x");',
            'const a = x\u200d++ / 2; fetch("      ");',
        ),
        (
            'const a = x\u200c! / 2; fetch("/api/x");',
            'const a = x\u200c! / 2; fetch("      ");',
        ),
        (
            'const a = x\u200d! / 2; fetch("/api/x");',
            'const a = x\u200d! / 2; fetch("      ");',
        ),
    ],
    ids=[
        "increment-block-comment",
        "non-null-block-comment",
        "increment-line-comment",
        "non-null-line-comment",
        "increment-comment-before-operator",
        "grouped-non-null",
        "call-non-null",
        "member-if-call-non-null",
        "private-return-field",
        "zwnj-increment",
        "zwj-increment",
        "zwnj-non-null",
        "zwj-non-null",
    ],
)
def test_postfix_division_through_comments_private_names_and_ident_parts(
    text: str, expected: str
) -> None:
    masked = mask_source(text, ".ts", strings=True)

    assert len(masked) == len(text)
    assert masked == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("if (ok) !/x/.test(s)", "if (ok) !/  .test(s)"),
        ("while (ok) !/x/.test(s)", "while (ok) !/  .test(s)"),
        ("for (;;) !/x/.test(s)", "for (;;) !/  .test(s)"),
        ("with (o) !/x/.test(s)", "with (o) !/  .test(s)"),
        ("if (ok)!/x/.test(s)", "if (ok)!/  .test(s)"),
        ("if (ok) /* gap */ !/x/.test(s)", "if (ok)           !/  .test(s)"),
    ],
    ids=[
        "if-unary-regex",
        "while-unary-regex",
        "for-unary-regex",
        "with-unary-regex",
        "minified-if-unary-regex",
        "if-comment-then-unary-regex",
    ],
)
def test_a_slash_after_unary_bang_on_a_control_body_opens_a_regex(
    text: str, expected: str
) -> None:
    masked = mask_source(text, ".ts", strings=True)

    assert len(masked) == len(text)
    assert masked == expected


def test_postfix_slash_scan_keeps_offsets_and_stays_linear() -> None:
    line = 'const a = i++ / 2; const b = x! / 2; fetch("/api/x"); !/x/.test(s);\n'
    text = line * 4000
    masked = mask_source(text, ".ts", strings=True)

    assert len(masked) == len(text)
    assert masked == mask_source(line, ".ts", strings=True) * 4000


@pytest.mark.parametrize("suffix", [".mts", ".cts", ".cjs"])
def test_js_module_suffixes_mask_comments_and_strings_like_js(suffix: str) -> None:
    text = (
        "export function load(path) {\n"
        "  // 1) add the prefix\n"
        "  return fetch(`/api${path}`);\n"
        "}\n"
        'const note = "fetch()";\n'
    )
    comments = mask_source(text, suffix)
    strings = mask_source(text, suffix, strings=True)

    assert can_mask(suffix)
    assert comments == mask_source(text, ".js")
    assert comments == mask_source(text, ".ts")
    assert "  // 1) add the prefix\n" not in comments
    assert "return fetch(`/api${path}`);" in comments
    assert strings == mask_source(text, ".js", strings=True)
    assert "fetch()" not in strings
