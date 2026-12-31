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


_CALL = '; fetch("/api/x");\n'


@pytest.mark.parametrize(
    "head",
    [
        "a = i++ / 2",
        "a = i-- / 2",
        "a=i++/2",
        "a = o.n++ / 2",
        "a = b[i]++ / 2",
        "a = (o.n)++ / 2",
        "a = i++\n  / 2",
        "a = i ++ / 2",
        "a = x! / 2",
        "a=x!/2",
        "a = b[i]! / 2",
        "a = m.get(k)! / 2",
        "a = x!! / 2",
        "a = o.n!++ / 2",
        "a = o.default! / 2",
        "a = o\n  .return! / 2",
        "a = o.#in! / 2",
        "a = $! / 2",
        "let of = 2; const n = of++ / 2",
        "a = of-- / 2",
        "a = of! / 2",
        "return of! / 2",
        "a = e\u0301return! / 2",
        "a = e\u200creturn! / 2",
        "a = e\u200d++ / 2",
        "a = e\u0301++ / 2",
        'a = "x"! / 2',
        "a = `x`! / 2",
    ],
)
def test_a_slash_after_a_postfix_operator_divides(head: str) -> None:
    assert mask_source(head + _CALL, ".ts") == head + _CALL


@pytest.mark.parametrize("strings", [False, True])
def test_a_comment_beside_a_postfix_operator_does_not_hide_it(strings: bool) -> None:
    text = "a = i /* n */ ++ /* by */ / 2; f(x);\n"
    expected = "a = i         ++          / 2; f(x);\n"
    assert mask_source(text, ".ts", strings=strings) == expected


@pytest.mark.parametrize("comment", ["/* c */", " // c\n "])
def test_a_comment_between_a_member_and_its_dot_does_not_make_it_a_keyword(comment: str) -> None:
    text = f"a = o.{comment}return! / 2; f(x);\n"
    assert mask_source(text, ".ts").endswith("return! / 2; f(x);\n")


@pytest.mark.parametrize(
    "head",
    [
        "!",
        "!!",
        "return !",
        "return!",
        "return!!",
        "x = typeof!",
        "export default !",
        "[...await!",
        "a + ",
        "a+ +",
        "a - -",
        "a+++",
        "a---",
        "a = ++",
        "a + ++",
        "return ++",
        "a\n++",
        "a /*\n*/ ++",
        "a\r!",
        "a\u2028!",
        "a\u2029++",
        "a /*\r*/ ++",
        "a\n!",
        "a // b\n!",
        "if (a) !",
        "if(a)!",
        "if (a) ++",
        "if (a) {} !",
        "for (const a of !",
        "for (const [a] of!",
        "for (a.of of !",
        "for (const a\u200c of !",
        "for (const a /* c */ of !",
    ],
)
def test_a_slash_after_a_prefix_or_binary_operator_still_opens_a_regex(head: str) -> None:
    masked = mask_source(head + "/x'/.test(s)" + _CALL, ".ts")

    # A quote left in the pattern would open a string.
    assert masked.endswith("/   .test(s)" + _CALL)
    assert len(masked) == len(head + "/x'/.test(s)" + _CALL)


def test_a_regex_literal_keeps_an_escaped_line_end() -> None:
    assert mask_source("r = /a\\\nb/;\n", ".js") == "r = /  \n  ;\n"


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
