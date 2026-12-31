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
            b"package example\ntype Entity[T any] struct{}\n"
            b"func Score[Q any, I any](query Entity[Q], index Entity[I]) float64 { return 0 }\n",
            "Score",
            "function Score[Q any, I any](query Entity[Q], index Entity[I]) -> float64",
        ),
        (
            "score.go",
            "go",
            b"package example\nfunc Plain(a int) int { return a }\n",
            "Plain",
            "function Plain(a int) -> int",
        ),
        (
            "util.ts",
            "typescript",
            b"export function first<T>(xs: T[]): T { return xs[0]; }\n",
            "first",
            "function first<T>(xs: T[]) -> T",
        ),
        (
            "filter.go",
            "go",
            b"package example\nfunc Filter[T any, F func(T) bool](xs []T, f F) []T { return xs }\n",
            "Filter",
            "function Filter[T any, F func(T) bool](xs []T, f F) -> []T",
        ),
        (
            "pick.rs",
            "rust",
            b"pub fn pick<T: Clone>(xs: &[T]) -> T { xs[0].clone() }\n",
            "pick",
            "fn pick<T: Clone>(xs: &[T]) -> T",
        ),
    ],
)
def test_generic_function_signature_keeps_its_type_parameters(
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


_TS_BOUND_FUNCTIONS = b"""export const load = async (id: number): Promise<User> => fetchUser(id);
const label = (u: User): string => u.name;
const echo = x => x;
const untyped = (a: number) => a;
api.save = (id: string): Promise<boolean> => db.save(id);
class Store {
  static create = (n: number): Store => new Store();
  handler = x => x;
}
"""


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("load", "load(id: number) -> Promise<User>"),
        ("label", "label(u: User) -> string"),
        ("echo", "echo(x)"),
        ("untyped", "untyped(a: number)"),
        ("save", "save(id: string) -> Promise<boolean>"),
        ("create", "create(n: number) -> Store"),
        ("handler", "handler(x)"),
    ],
)
def test_ts_bound_function_signature_keeps_its_return_type(
    parser: ASTParser, name: str, expected: str
) -> None:
    result = parser.parse_file(_make_file_info("store.ts", "typescript"), _TS_BOUND_FUNCTIONS)
    function = next(symbol for symbol in result.symbols if symbol.name == name)
    assert function.signature == expected
