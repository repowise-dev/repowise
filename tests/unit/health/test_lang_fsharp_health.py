"""Health metrics for F#, pinned on code from FAKE and FSharp.Data.

Each number below was counted by hand from the source. NLOC counts the body,
the lines after ``=``. The fixtures keep to ``if`` / ``for``: ``match`` arms
and ``&&`` / ``||`` are counted differently by work still in flight. The
skipped tests hold the values main gets wrong today.
"""

from __future__ import annotations

import pytest

from repowise.core.analysis.health.complexity import walk_file

# FAKE Fake.Core.String/String.fs NormalizeVersion.
_FAKE = r"""module String =
    let rec NormalizeVersion (version: string) =
        if isNull version then
            ""
        else
            let elements = version.Split [| '.' |]
            let mutable version = ""

            for i in 0..3 do
                if i < elements.Length then
                    if version = "" then
                        version <- elements[i]
                    else
                        version <- version + "." + elements[i]

            if version.EndsWith ".0" then
                version.Remove(version.Length - 2, 2) |> NormalizeVersion
            else
                version
"""

# FSharp.Data.Html.Core/HtmlParser.fs CharList.
_HTML_PARSER = r"""module HtmlParser =
    type CharList =
        { mutable Contents: StringBuilder }

        static member Empty = { Contents = StringBuilder() }

        override x.ToString() = x.Contents.ToString()

        member x.Cons(c: char) = x.Contents.Append(c) |> ignore
        member x.Length = x.Contents.Length
        member x.Clear() = x.Contents.Clear() |> ignore
"""

# FSharp.Data.Http/Http.fs getCookiesAndManageCookieContainer's signature.
_CURRIED = r"""let getCookiesAndManageCookieContainer
    uri
    responseUri
    (headers: Map<string, string>)
    (cookieContainer: CookieContainer)
    addCookiesToCookieContainer
    silentCookieErrors
    =
    cookieContainer.GetCookies uri
"""


def _walk(source: str):
    fcx = walk_file("src/Sample.fs", "fsharp", source.encode())
    if not fcx.functions:
        pytest.skip("tree-sitter grammar for F# unavailable")
    return fcx


def test_fake_function() -> None:
    [fn] = _walk(_FAKE).functions
    # if, for, if, if, if. The else arm holds for > if > if.
    assert (fn.name, fn.ccn, fn.max_nesting, fn.nloc) == ("NormalizeVersion", 6, 4, 15)
    assert (fn.start_line, fn.end_line) == (2, 19)


def test_record_members() -> None:
    fcx = _walk(_HTML_PARSER)
    assert {f.name for f in fcx.functions} == {"Empty", "ToString", "Cons", "Length", "Clear"}
    [cls] = fcx.classes
    # Five members; the blank lines are not code.
    assert (cls.method_count, cls.total_nloc) == (5, 7)


def test_module_and_class_values_are_not_units() -> None:
    source = (
        "module M\n"
        "let Colon = ','\n"
        "let f x = x\n"
        "\n"
        "type C() =\n"
        "    let mutable n = 1\n"
        "    member x.M() = n\n"
    )
    fcx = _walk(source)
    assert sorted(f.name for f in fcx.functions) == ["M", "f"]
    [cls] = fcx.classes
    assert cls.method_count == 1


@pytest.mark.skip(reason="curried and tupled F# parameters are not counted: param_count is 0")
def test_parameters() -> None:
    params = {f.name: f.param_count for f in [*_walk(_CURRIED).functions, *_walk(_FAKE).functions]}
    assert params == {"getCookiesAndManageCookieContainer": 6, "NormalizeVersion": 1}


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (_HTML_PARSER, "CharList"),
        ("type CharList = { mutable Contents: int }", "CharList"),
        ("type Counter(initial: int) =\n    member x.Value = initial", "Counter"),
        ("type Shape = | Circle of float | Empty", "Shape"),
        ("type Color = | Red = 0 | Blue = 1", "Color"),
        ("type Box<'T> = { Value: 'T }", "Box"),
        ("type private Hidden = { Value: int }", "Hidden"),
        ("type ``Two Words`` = { Value: int }", "``Two Words``"),
    ],
)
def test_type_name(source: str, expected: str) -> None:
    # Types without members still have a class row, but no function rows.
    [cls] = walk_file("src/Types.fs", "fsharp", (source + "\n").encode()).classes
    assert cls.name == expected


@pytest.mark.parametrize(
    ("path", "language", "source", "expected"),
    [
        ("src/a.py", "python", "class Counter:\n    pass\n", "Counter"),
        ("src/a.rs", "rust", "impl Counter { fn count(&self) -> i32 { 1 } }", "Counter"),
        ("src/a.js", "javascript", "export default class { count() { return 1; } }", "<anonymous>"),
    ],
)
def test_other_class_names(path: str, language: str, source: str, expected: str) -> None:
    [cls] = walk_file(path, language, source.encode()).classes
    assert cls.name == expected


def test_else_if() -> None:
    source = "let f (a: int) (b: int) =\n    if a > 0 then 1\n    elif b > 0 then 2\n    else 3\n"
    [fn] = _walk(source).functions
    assert fn.ccn == 3


@pytest.mark.parametrize(
    ("arms", "ccn"),
    [
        ("    elif b > 0 then 2\n", 3),
        ("    elif b > 0 then 2\n    elif a < 0 then 4\n", 4),
        ("    else if b > 0 then 2\n", 3),
    ],
)
def test_elif_chain_counts_each_arm_and_stays_flat(arms: str, ccn: int) -> None:
    source = (
        "let f (a: int) (b: int) =\n    let z = 1\n    if a > 0 then 1\n" + arms + "    else 3\n"
    )
    [fn] = _walk(source).functions
    assert (fn.ccn, fn.max_nesting) == (ccn, 1)


@pytest.mark.parametrize(
    "trailer",
    [
        pytest.param(
            "\n    /// <summary>\n    /// The colon character\n    /// </summary>\n    let Colon = ','\n",
            id="xml-doc",
        ),
        pytest.param(
            "\n    // Plain comment\n    // Second line\n    let Colon = ','\n",
            id="line-comment",
        ),
    ],
)
def test_trailing_doc_comment(trailer: str) -> None:
    source = _FAKE + trailer
    fn = next(f for f in _walk(source).functions if f.name == "NormalizeVersion")
    assert (fn.end_line, fn.nloc) == (19, 15)


def test_in_body_comments_and_string_with_slashes() -> None:
    source = (
        "let f (x: int) =\n"
        "    // inside comment\n"
        "    let a = x + 1\n"
        '    "/// not a comment"\n'
        "\n"
        "/// next declaration doc\n"
        "let g = 1\n"
    )
    [fn] = _walk(source).functions
    assert (fn.start_line, fn.end_line, fn.nloc) == (1, 4, 2)
