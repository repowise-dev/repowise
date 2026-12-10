"""``Symbol.is_async`` for every async spelling a language has.

TS/JS put ``async`` on the function value, not on the binding the parser
captures (``const f = async () => {}``, class fields, ``exports.f = ...``).
Rust, C# and Kotlin nest the keyword under a modifier node, and Dart puts it
on the body that follows the signature.
"""

from __future__ import annotations

import pytest

from repowise.core.ingestion.parser import ASTParser
from tests.unit.ingestion.parser._helpers import _make_file_info


def _flags(parser: ASTParser, path: str, language: str, source: str) -> dict[str, bool]:
    parsed = parser.parse_file(_make_file_info(path, language), source.encode("utf-8"))
    return {s.name: s.is_async for s in parsed.symbols if s.kind in ("function", "method")}


_TS_JS_FORMS = """\
export async function decl() { await x(); }
function plain() {}
export const arrow = async () => { await x(); };
const arrowParam = async y => y;
const fnExpr = async function () { await x(); };
const namedFnExpr = async function inner() {};
const syncArrow = () => 1;
export default async function defaultFn() {}
const first = () => 1, second = async () => 2;
var legacy = async function () {};
exports.handler = async (evt) => evt;
Foo.prototype.run = async function () {};
class Svc {
  async method() { await x(); }
  sync() {}
  static async st() {}
  async *gen() {}
}
const obj = {
  async objMethod() {},
  syncM() {},
};
"""

_TS_JS_EXPECTED = {
    "decl": True,
    "plain": False,
    "arrow": True,
    "arrowParam": True,
    "fnExpr": True,
    "namedFnExpr": True,
    "syncArrow": False,
    "defaultFn": True,
    "first": False,
    "second": True,
    "legacy": True,
    "handler": True,
    "run": True,
    "method": True,
    "sync": False,
    "st": True,
    "gen": True,
    "objMethod": True,
    "syncM": False,
}


@pytest.mark.parametrize(
    ("path", "language"),
    [
        ("app.ts", "typescript"),
        ("app.tsx", "typescript"),
        ("app.js", "javascript"),
        ("app.jsx", "javascript"),
    ],
)
def test_ts_js_async_forms(parser: ASTParser, path: str, language: str) -> None:
    assert _flags(parser, path, language, _TS_JS_FORMS) == _TS_JS_EXPECTED


@pytest.mark.parametrize("path", ["app.ts", "app.tsx"])
def test_ts_class_field_arrows(parser: ASTParser, path: str) -> None:
    source = """\
class Svc {
  field = async () => { await x(); };
  private typed = async (a: number): Promise<void> => {};
  handler = async function () {};
  syncField = () => 1;
}
export const typedConst: Handler = async (req) => req;
"""
    assert _flags(parser, path, "typescript", source) == {
        "field": True,
        "typed": True,
        "handler": True,
        "syncField": False,
        "typedConst": True,
    }


@pytest.mark.parametrize("path", ["app.ts", "app.tsx"])
def test_ts_wrapped_async_values(parser: ASTParser, path: str) -> None:
    source = """\
const paren = (async () => { await x(); });
const cast = (async function () {}) as Handler;
const checked = (async () => 1) satisfies Handler;
const syncParen = (() => 1);
"""
    assert _flags(parser, path, "typescript", source) == {
        "paren": True,
        "cast": True,
        "checked": True,
        "syncParen": False,
    }


def test_rust_async_fn(parser: ASTParser) -> None:
    source = """\
pub async fn top() {}
fn sync_top() {}
struct S;
impl S {
    pub async fn m(&self) {}
    fn n(&self) {}
}
trait T { async fn t(&self); }
"""
    assert _flags(parser, "lib.rs", "rust", source) == {
        "top": True,
        "sync_top": False,
        "m": True,
        "n": False,
        "t": True,
    }


def test_csharp_async_methods(parser: ASTParser) -> None:
    source = """\
class C {
  public async Task M() { await Task.Delay(1); }
  public static async Task<int> N() { return 1; }
  public void P() {}
}
"""
    assert _flags(parser, "C.cs", "csharp", source) == {"M": True, "N": True, "P": False}


def test_kotlin_suspend_functions(parser: ASTParser) -> None:
    source = """\
suspend fun top() {}
fun plain() {}
class K {
  suspend fun m() {}
  fun n() {}
}
"""
    assert _flags(parser, "K.kt", "kotlin", source) == {
        "top": True,
        "plain": False,
        "m": True,
        "n": False,
    }


def test_dart_async_bodies(parser: ASTParser) -> None:
    source = """\
Future<void> top() async {}
void plain() {}
class D {
  Future<int> m() async { return 1; }
  Stream<int> g() async* {}
  void n() {}
}
"""
    assert _flags(parser, "d.dart", "dart", source) == {
        "top": True,
        "plain": False,
        "m": True,
        "g": True,
        "n": False,
    }
