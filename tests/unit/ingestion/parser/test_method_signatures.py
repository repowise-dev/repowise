from __future__ import annotations

import pytest

from repowise.core.ingestion.parser import ASTParser
from tests.unit.ingestion.parser._helpers import _make_file_info


@pytest.mark.parametrize(
    ("path", "language", "source", "name", "expected"),
    [
        (
            "Example.java",
            "java",
            b"class Example { V get(K key) { return null; } }",
            "get",
            "get(K key) -> V",
        ),
        (
            "Example.cs",
            "csharp",
            b"class Example { V Get(K key) { return default; } }",
            "Get",
            "Get(K key) -> V",
        ),
        (
            "example.cpp",
            "cpp",
            b"Widget make(int key) { return Widget(); }",
            "make",
            "make(int key) -> Widget",
        ),
        (
            "example.go",
            "go",
            b'package example\ntype Example struct{}\nfunc (e *Example) Get(key string) (string, error) { return "", nil }',
            "Get",
            "func (e *Example) Get(key string) -> (string, error)",
        ),
    ],
)
def test_method_signature_uses_language_syntax(
    parser: ASTParser, path: str, language: str, source: bytes, name: str, expected: str
) -> None:
    result = parser.parse_file(_make_file_info(path, language), source)
    method = next(symbol for symbol in result.symbols if symbol.name == name)
    assert method.signature == expected


@pytest.mark.parametrize(
    ("path", "language", "source", "name", "expected"),
    [
        (
            "score.go",
            "go",
            b"package score\nfunc Score[Q any, I any](query Entity[Q], index Entity[I]) float64 { return 0 }",
            "Score",
            "function Score[Q any, I any](query Entity[Q], index Entity[I]) -> float64",
        ),
        (
            "plain.go",
            "go",
            b"package score\nfunc Plain(a int) int { return a }",
            "Plain",
            "function Plain(a int) -> int",
        ),
        (
            "util.ts",
            "typescript",
            b"export function first<T>(xs: T[]): T { return xs[0]; }",
            "first",
            "function first<T>(xs: T[]) -> T",
        ),
        (
            "pick.rs",
            "rust",
            b"pub fn pick<T: Clone>(xs: &[T]) -> T { xs[0].clone() }",
            "pick",
            "fn pick<T: Clone>(xs: &[T]) -> T",
        ),
        (
            "plain.rs",
            "rust",
            b"pub fn plain(a: i32) -> i32 { a }",
            "plain",
            "fn plain(a: i32) -> i32",
        ),
    ],
)
def test_generic_function_signature_keeps_type_parameters(
    parser: ASTParser, path: str, language: str, source: bytes, name: str, expected: str
) -> None:
    result = parser.parse_file(_make_file_info(path, language), source)
    function = next(symbol for symbol in result.symbols if symbol.name == name)
    assert function.signature == expected


_KOTLIN_EXTENSIONS = b"""class Song
fun String?.artworkAt(size: Int): String = ""
fun Song.artworkAt(size: Int): String = ""
fun <T> List<T>.second(): T = this[1]
fun f(x: Int): Int = x
fun <T : Comparable<T>> larger(a: T, b: T): T = a
"""


@pytest.mark.parametrize(
    ("receiver", "name", "expected"),
    [
        ("String?", "artworkAt", "function String?.artworkAt(size: Int) -> String"),
        ("Song", "artworkAt", "function Song.artworkAt(size: Int) -> String"),
        ("List", "second", "function <T> List<T>.second() -> T"),
        (None, "f", "function f(x: Int) -> Int"),
        (None, "larger", "function larger(a: T, b: T) -> T"),
    ],
)
def test_kotlin_extension_signature_keeps_its_receiver(
    parser: ASTParser, receiver: str | None, name: str, expected: str
) -> None:
    result = parser.parse_file(_make_file_info("player.kt", "kotlin"), _KOTLIN_EXTENSIONS)
    function = next(
        symbol
        for symbol in result.symbols
        if symbol.name == name and symbol.written_receiver == receiver
    )
    assert function.signature == expected
