"""A chain of calls is followed to its end, however many calls it has."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.ingestion.parser.flow import chains

from .test_same_line_calls import _call_edges, _parse

#: By language: the file, a chain of ``{chain}`` in it, one link, and the caller.
_CHAINS = {
    "csharp": (
        "A.cs",
        "class B { public B a(int i) { return this; } public void x() {} }\n"
        "class C { void g(B b) { b{chain}.x(); } }\n",
        ".a({i})",
        "C::g",
    ),
    "kotlin": (
        "a.kt",
        "class B { fun a(i: Int, f: () -> Unit): B? = this\n fun x() {} }\n"
        "fun g(b: B) { b{chain}!!.x() }\n",
        "?.a({i}) { }",
        "g",
    ),
    "python": (
        "a.py",
        "class B:\n    def a(self, i) -> 'B': return self\n    def x(self): pass\n"
        "def g(b: B): b{chain}.x()\n",
        ".a({i})",
        "g",
    ),
    "rust": (
        "a.rs",
        "struct B;\nimpl B { fn a(self, i: u8) -> Option<B> { None }\n fn x(self) {} }\n"
        "fn g(b: B) -> Option<()> { b{chain}.x(); None }\n",
        ".a({i})?",
        "g",
    ),
    "typescript": (
        "a.ts",
        "class B { a(i: number): B { return this; } x() {} }\nfunction g(b: B) { b{chain}.x(); }\n",
        ".a({i})",
        "g",
    ),
}


def _text(language: str, links: int) -> str:
    _, text, link, _ = _CHAINS[language]
    return text.replace("{chain}", "".join(link.replace("{i}", str(i % 100)) for i in range(links)))


@pytest.mark.parametrize("language", sorted(_CHAINS))
def test_the_last_call_of_a_long_chain_is_linked(language: str, tmp_path: Path) -> None:
    path, _, _, caller = _CHAINS[language]
    edges = _call_edges(tmp_path, path, language, _text(language, 1000))
    assert edges == {(f"{path}::{caller}", f"{path}::B::{name}") for name in ("a", "x")}


@pytest.mark.parametrize("language", sorted(_CHAINS))
def test_a_chain_is_read_once_however_long(
    language: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = 0
    chained = chains.ChainReader.chained

    def counted(self: chains.ChainReader, node: object) -> object:
        nonlocal asked
        asked += 1
        return chained(self, node)

    monkeypatch.setattr(chains.ChainReader, "chained", counted)
    _parse(_CHAINS[language][0], language, _text(language, 1000))
    assert 1000 <= asked < 1100


#: Links of several kinds, and chains among the arguments of a chain.
_MIXED = {
    "csharp": (
        "class B { public B n; public B this[int i] => n; public B a(B i) => i; public void x() {} }\n"
        "class C { void g(B b) { b.a(b)?.n.a(b.a(b).a(b).a(b.a(b).n))[0]!.a(b).x(); } }\n"
    ),
    "kotlin": (
        "class B(val n: B) { fun a(i: B, f: () -> Unit): B? = i\n fun x() {}\n"
        " operator fun get(i: Int): B = n }\n"
        "fun g(b: B) { b.a(b) { b.a(b) { }!!.n.x() }!!.n.a(b.a(b) { }!!.n) { }!![0].a(b) { }?.x() }\n"
    ),
    "python": (
        "class B:\n    n: 'B'\n    def __getitem__(self, i) -> 'B': return self\n"
        "    def a(self, i) -> 'B': return self\n    def x(self): pass\n"
        "def g(b: B): b.a(1).n.a(b.a(2).a(3).a(b.a(4).n))[0].a(5).x()\n"
    ),
    "rust": (
        "struct B { n: Box<B>, v: [B; 1] }\n"
        "impl B { fn a(&self, i: &B) -> Option<&B> { None }\n fn x(&self) {} }\n"
        "fn g(b: &B) -> Option<()> {"
        " b.a(b)?.n.a(b.a(b)?.a(b)?.a(&b.a(b)?.n)?)?.v[0].a(b)?.x(); None }\n"
    ),
    "typescript": (
        "class B { n?: B; a(i?: B): B { return this; } x() {} }\n"
        "function g(b: B) { b.a(b).n!.a(b.a(b).a(b).a(b.a(b).n))['n']!.a(b).x(); }\n"
    ),
}


@pytest.mark.parametrize("language", sorted(_MIXED))
def test_a_chain_in_parts_says_what_a_whole_one_does(
    language: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, _, _, caller = _CHAINS[language]
    whole = _call_edges(tmp_path, path, language, _MIXED[language])
    assert (f"{path}::{caller}", f"{path}::B::x") in whole
    monkeypatch.setattr(chains, "PART", 1)
    assert _call_edges(tmp_path, path, language, _MIXED[language]) == whole
