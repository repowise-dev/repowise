"""Rust items inside ``cfg_* ! { ... }`` macro blocks are indexed.

tree-sitter parses a macro body as a ``token_tree`` of loose tokens, so
``fn``/``struct``/``impl`` items wrapped in a ``cfg_rt!``-style block at
file or module scope never became symbols: tokio's ``blocking.rs`` indexed
zero symbols because both of its blocks wrap every item. The provider
re-parses each brace-bodied block's interior as Rust (everything outside
blanked, newlines kept) and emits the items with the existing ``rust.scm``
queries, so lines and byte offsets stay true.

Out of scope by design: ``macro_rules!`` definitions (templates with
``$var``), ``(...)``/``[...]`` calls such as ``vec![]``, and the ``cfg_if!``
mod imports and ``include!`` handled elsewhere.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from repowise.core.ingestion import FileTraverser, GraphBuilder
from repowise.core.ingestion.models import FileInfo
from repowise.core.ingestion.parser import ASTParser

_PARSER = ASTParser()


def _parse(src: str):
    info = FileInfo(
        path="src/lib.rs",
        abs_path="/repo/src/lib.rs",
        language="rust",
        size_bytes=100,
        git_hash="",
        last_modified=datetime.now(),
        is_test=False,
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )
    return _PARSER.parse_file(info, src.encode("utf-8"))


def _symbols(src: str):
    return _parse(src).symbols


def _find(symbols, name, kind=None, parent=None):
    """The symbol named *name*, disambiguated when a struct and its impl share it."""
    found = [
        s
        for s in symbols
        if s.name == name and (kind is None or s.kind == kind) and s.parent_name == parent
    ]
    assert len(found) == 1, f"expected one {kind or ''} {name!r}, got {found!r}"
    return found[0]


def _named(symbols, name):
    return [s for s in symbols if s.name == name]


def test_fn_struct_and_impl_method_inside_cfg_macro_are_found() -> None:
    """The issue's repro: tokio's ``spawn_blocking`` block indexes nothing today."""
    src = (
        "pub fn outside() {}\n"
        "cfg_rt! {\n"
        "    pub fn spawn_blocking() {}\n"
        "    pub struct Builder;\n"
        "    impl Builder { pub fn new() -> Self { Builder } }\n"
        "}\n"
    )
    syms = _symbols(src)

    assert _find(syms, "outside", "function").kind == "function"
    fn = _find(syms, "spawn_blocking", "function")
    assert fn.visibility == "public"
    assert (fn.start_line, fn.end_line) == (3, 3)
    struct = _find(syms, "Builder", "struct")
    assert (struct.start_line, struct.end_line) == (4, 4)
    method = _find(syms, "new", "method", parent="Builder")
    assert (method.start_line, method.end_line) == (5, 5)


def test_nested_macro_blocks_are_expanded() -> None:
    src = "cfg_a! {\n    cfg_b! {\n        pub fn inner() {}\n    }\n}\n"
    syms = _symbols(src)

    assert _find(syms, "inner", "function").start_line == 3


def test_macro_rules_body_yields_nothing() -> None:
    """A ``macro_rules!`` body is a template, not items to index."""
    src = "macro_rules! make_fn {\n    () => { pub fn generated() {} };\n}\npub fn real() {}\n"
    syms = _symbols(src)

    assert _named(syms, "generated") == []
    assert _find(syms, "real", "function").kind == "function"


def test_paren_and_bracket_macros_are_not_expanded() -> None:
    src = "foo! ( pub fn paren_fn() {} );\nbar! [ pub fn bracket_fn() {} ];\npub fn real() {}\n"
    syms = _symbols(src)

    assert _named(syms, "paren_fn") == []
    assert _named(syms, "bracket_fn") == []
    assert _find(syms, "real", "function").kind == "function"


def test_cfg_if_and_include_are_not_expanded() -> None:
    """``cfg_if!`` mod imports and ``include!`` keep their existing handling."""
    src = (
        "cfg_if! {\n"
        '    if #[cfg(feature = "x")] {\n'
        "        pub fn gated() {}\n"
        "    }\n"
        "}\n"
        'include!("other.rs");\n'
        "pub fn real() {}\n"
    )
    syms = _symbols(src)

    assert _named(syms, "gated") == []
    assert _find(syms, "real", "function").kind == "function"


def test_call_inside_a_macro_block_belongs_to_that_function() -> None:
    """Calls inside the block attach to the new function, not the file."""
    src = "cfg_rt! {\n    pub fn worker() { helper(); }\n}\npub fn helper() {}\n"
    parsed = _parse(src)
    worker = _find(parsed.symbols, "worker", "function")

    calls = [c for c in parsed.calls if c.target_name == "helper"]
    assert len(calls) == 1
    assert calls[0].caller_symbol_id == worker.id


def test_mod_scope_macro_block_keeps_its_mod_parent() -> None:
    src = "mod inner {\n    cfg_rt! {\n        pub fn deep() {}\n    }\n}\n"
    syms = _symbols(src)

    # A mod-level fn reads as a method with its mod as parent, exactly as
    # the same fn written outside any macro block does.
    deep = _find(syms, "deep", "method", parent="inner")
    assert deep.start_line == 3


def test_a_mod_declaration_inside_a_macro_block_yields_no_symbol() -> None:
    """``mod x;`` names another file; a ``mod x { .. }`` with a body is still a symbol."""
    syms = _symbols("cfg_rt! {\n    mod worker;\n    mod inline { pub fn go() {} }\n}\n")

    assert _named(syms, "worker") == []
    assert _find(syms, "inline", "module").start_line == 3
    assert _find(syms, "go", "method", parent="inline").start_line == 3


def test_variants_of_one_name_in_two_blocks_get_their_own_ids():
    source = """
cfg_rt! {
    #[cfg(unix)]
    pub fn park() {}
    #[cfg(not(unix))]
    pub fn park() {}
    pub fn spawn() {}
}
cfg_not_rt! { pub fn spawn() {} }
cfg_a! { cfg_b! { fn deep() {} } cfg_c! { fn deep() {} } fn once() {} }
#[cfg(loom)]
mod sync { cfg_rt! { pub fn lock() {} } }
"""
    ids = sorted(s.id for s in _symbols(source))
    assert ids == [
        "src/lib.rs::deep#cfg(all(cfg_a!,cfg_b!))",
        "src/lib.rs::deep#cfg(all(cfg_a!,cfg_c!))",
        "src/lib.rs::once",
        "src/lib.rs::park#cfg(all(cfg_rt!,not(unix)))",
        "src/lib.rs::park#cfg(all(cfg_rt!,unix))",
        "src/lib.rs::spawn#cfg(cfg_not_rt!)",
        "src/lib.rs::spawn#cfg(cfg_rt!)",
        "src/lib.rs::sync",
        "src/lib.rs::sync::lock",
    ]


def test_a_qualified_cfg_if_is_not_expanded():
    source = "cfg_if::cfg_if! { if #[cfg(unix)] { fn a() {} } else { fn a() {} } }\n"
    assert _named(_symbols(source), "a") == []


def test_a_call_reaches_every_block_variant(tmp_path):
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "x"\nversion = "0.1.0"\n')
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text(
        "cfg_rt! { pub fn spawn() {} }\ncfg_not_rt! { pub fn spawn() {} }\nfn go() { spawn(); }\n"
    )
    builder = GraphBuilder(repo_path=tmp_path)
    for info in FileTraverser(tmp_path).traverse():
        builder.add_file(_PARSER.parse_file(info, Path(info.abs_path).read_bytes()))
    called = {
        target
        for source, target, data in builder.build().edges(data=True)
        if data.get("edge_type") == "calls" and source == "src/lib.rs::go"
    }
    assert called and called <= {
        "src/lib.rs::spawn#cfg(cfg_rt!)",
        "src/lib.rs::spawn#cfg(cfg_not_rt!)",
    }
