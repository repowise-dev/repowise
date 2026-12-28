"""A call is made in the function around it, also where several functions share a line."""

from __future__ import annotations

from datetime import datetime

import pytest

from repowise.core.ingestion.models import FileInfo
from repowise.core.ingestion.parser import ASTParser


def _callers(path: str, language: str, text: str) -> dict[str, str | None]:
    """The caller of each called name, without the path in front of it."""
    source = text.encode()
    info = FileInfo(
        path=path,
        abs_path=path,
        language=language,  # type: ignore[arg-type]
        size_bytes=len(source),
        git_hash="",
        last_modified=datetime.now(),
        is_test=False,
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )
    calls = ASTParser().parse_file(info, source).calls
    return {
        c.target_name: c.caller_symbol_id and c.caller_symbol_id.partition("::")[2] for c in calls
    }


_IN_TWO = {"x": "a", "y": "b"}
_IN_A_CLASS = {"x": "A::a", "y": "A::b"}


@pytest.mark.parametrize(
    ("path", "language", "text", "expected"),
    [
        ("a.c", "c", "void a() { x(); } void b() { y(); }", _IN_TWO),
        ("a.cpp", "cpp", "void a() { x(); } void b() { y(); }", _IN_TWO),
        ("a.go", "go", "package p\nfunc a() { x() }; func b() { y() }", _IN_TWO),
        ("a.rs", "rust", "fn a() { x(); } fn b() { y(); }", _IN_TWO),
        ("a.swift", "swift", "func a() { x() }; func b() { y() }; z()", {**_IN_TWO, "z": None}),
        ("a.kt", "kotlin", "fun a() { x() }; fun b() { y() }", _IN_TWO),
        (
            "a.ts",
            "typescript",
            "z(); function a() { x(); } const b = () => y();",
            {**_IN_TWO, "z": None},
        ),
        (
            "a.js",
            "javascript",
            "function a() { x(); } function b() { y(); } z();",
            {**_IN_TWO, "z": None},
        ),
        (
            "a.php",
            "php",
            "<?php function a() { x(); } function b() { y(); } z();",
            {**_IN_TWO, "z": None},
        ),
        ("A.java", "java", "class A { void a() { x(); } void b() { y(); } }", _IN_A_CLASS),
        ("A.cs", "csharp", "class A { void a() { x(); } void b() => y(); }", _IN_A_CLASS),
        # What a class runs itself stays with the class.
        ("A.java", "java", "class A { static { z(); } void a() { x(); } }", {"z": "A", "x": "A::a"}),
        # Two lines, one of them shared.
        ("a.c", "c", "void a() {\n  x(); } void b() { y();\n}", _IN_TWO),
    ],
)
def test_each_function_of_a_line_has_its_own_calls(
    path: str, language: str, text: str, expected: dict[str, str | None]
) -> None:
    assert _callers(path, language, text) == expected


@pytest.mark.parametrize(
    ("path", "language", "text", "expected"),
    [
        # Overloads of one line: each has an id of its own.
        (
            "A.java",
            "java",
            "class A { void a() { x(); } void a(int i) { y(); } }",
            {"x": "A::a#0", "y": "A::a#1"},
        ),
        # A lambda has no symbol: its calls are of the function around it.
        ("a.kt", "kotlin", "fun a() { l { x() } }; fun b() { y() }", {"l": "a", **_IN_TWO}),
        ("a.ts", "typescript", "function a() { l(() => x()); }", {"l": "a", "x": "a"}),
        # A decorator above a function, and one on the line of a class that is exported.
        ("a.py", "python", "@x()\ndef a():\n    y()\n", {"x": None, "y": "a"}),
        ("a.ts", "typescript", "@x() export class A { b() { y(); } }", {"x": "A", "y": "A::b"}),
        # A default is read where the nested function is defined, not where it runs.
        (
            "a.py",
            "python",
            "def a():\n    def b(v=x()): return y()\n    return b\n",
            {"x": "a", "y": "a::b"},
        ),
        ("a.py", "python", "x(); v = y()", {"x": None, "y": "v"}),
        # The class body is run by the function that holds it.
        ("a.py", "python", "def a():\n    class B: v = x()\n    return B\n", {"x": "a"}),
    ],
)
def test_what_is_no_function_of_its_own_keeps_its_caller(
    path: str, language: str, text: str, expected: dict[str, str | None]
) -> None:
    assert _callers(path, language, text) == expected
