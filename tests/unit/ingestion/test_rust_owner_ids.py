"""Rust members one file declares under one name carry the trait or enum that owns them.

``impl From<A> for X`` and ``impl From<B> for X`` each declare ``X::from``, and
two enums of a file may both hold a variant ``Auto``. They shared one id, so the
graph kept one node for all of them.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer
from repowise.core.ids import file_path_of
from repowise.core.ingestion.graph import GraphBuilder
from repowise.core.ingestion.symbol_identity import (
    _rust_trait_tag,
    base_symbol_id,
    build_variant_set,
    file_of_symbol,
    id_segment_name,
    overload_signature,
    split_symbol_id,
    symbol_id_arity,
    untyped_symbol_id,
)
from repowise.server.mcp_server._enclosing import display_name
from repowise.server.mcp_server._symbol_lookup import bare_name, symbol_id_variants
from tests.unit._graph_parity import PatchedRepo, parse_in_process
from tests.unit._open_calls import open_calls
from tests.unit.ingestion.test_rust_cfg_variants import _ids, _parse

_ERROR = """pub enum Error { Io, Text }

impl From<std::io::Error> for Error {
    fn from(_: std::io::Error) -> Self { Error::Io }
}
"""
_SECOND = """
impl From<std::fmt::Error> for Error {
    fn from(_: std::fmt::Error) -> Self { Error::Text }
}
"""


def _members(text: str) -> list[str]:
    return [i.removeprefix("lib.rs::") for i in _ids(_parse("lib.rs", text))]


class TestIds:
    def test_a_method_of_two_trait_impls_names_its_trait(self) -> None:
        text = _ERROR.replace("std::io::Error", "Io") + _SECOND.replace("std::fmt::Error", "Utf8")
        ids = _members(text)
        assert "Error::from#impl(From<Io>)" in ids
        assert "Error::from#impl(From<Utf8>)" in ids
        assert "Error::from" not in ids

    def test_one_impl_keeps_the_plain_id(self) -> None:
        assert "Error::from" in _members(_ERROR)

    def test_an_inherent_method_keeps_the_plain_id(self) -> None:
        ids = _members(
            "pub struct D;\nimpl D { fn path(&self) {} }\nimpl Colorable for D { fn path(&self) {} }\n"
        )
        assert "D::path" in ids
        assert "D::path#impl(Colorable)" in ids

    def test_one_trait_of_two_types_names_the_type_too(self) -> None:
        impl = "impl Store for Repo<{0}> {{ fn get(&self) {{}} }}\n"
        text = "struct Repo<T>(T);\n" + impl.format("Mem") + impl.format("Disk")
        assert _members(text)[1:] == [
            "Repo",
            "Repo::get#impl(Store_for_Repo<Mem>)",
            "Repo",
            "Repo::get#impl(Store_for_Repo<Disk>)",
        ]
        text += "impl Log for Repo<Mem> { fn get(&self) {} }\n"
        assert "Repo::get#impl(Log)" in _members(text)

    def test_an_impl_for_a_reference_puts_its_members_under_the_type(self) -> None:
        text = (
            "pub struct Bag;\n"
            "impl<'a> IntoIterator for &'a Bag { fn into_iter(self) {} }\n"
            "impl<'a> IntoIterator for &'a mut Bag { fn into_iter(self) {} }\n"
            "impl std::ops::Add for &Bag { type Output = Bag; fn add(self, o: &Bag) -> Bag { Bag } }\n"
        )
        assert _members(text)[1:] == [
            "Bag",
            "Bag::into_iter#impl(IntoIterator_for_&Bag)",
            "Bag",
            "Bag::into_iter#impl(IntoIterator_for_&mut_Bag)",
            "Bag",
            "Bag::Output",
            "Bag::add",
        ]

    def test_an_impl_in_a_macro_block_is_told_from_one_outside(self) -> None:
        block = "cfg_rt! {{\n{}}}\n"
        impl = "impl From<{0}> for X {{ fn from(_: {0}) -> X {{ X }} }}\n"
        text = "pub struct X;\n" + impl.format("u32") + block.format(impl.format("u8"))
        one = [i for i in _members(text) if i.startswith("X::")]
        assert one == ["X::from#impl(From<u32>)", "X::from#impl(From<u8>)"]
        text += block.format(impl.format("u16"))
        both = [i for i in _members(text) if i.startswith("X::")]
        assert both == [*one, "X::from#impl(From<u16>)"]

    def test_a_variant_of_two_enums_names_its_enum(self) -> None:
        ids = _members("enum Color {\n    Auto,\n    Never,\n}\nenum Mode {\n    Auto,\n}\n")
        assert {"Auto#in(Color)", "Auto#in(Mode)", "Never"} <= set(ids)

    def test_a_type_beside_a_variant_keeps_the_plain_id(self) -> None:
        ids = _members("enum Message {\n    Begin(Begin),\n}\nstruct Begin;\nimpl Begin {}\n")
        assert ids.count("Begin") == 2  # the struct and its impl block
        assert "Begin#in(Message)" in ids

    def test_a_variant_beside_an_impl_of_a_foreign_type_keeps_the_plain_id(self) -> None:
        ids = _members("enum Kind {\n    Work,\n}\nimpl Work {}\n")
        assert not any("#" in i for i in ids)

    def test_fields_keep_sharing_an_id(self) -> None:
        ids = _members("struct A {\n    n: u8,\n}\nstruct B {\n    n: u8,\n}\n")
        assert ids.count("n") == 2


_TWIN = "#[cfg({0})]\nimpl {1} for X {{\n    #[cfg({0})]\n    fn from(_: u8) -> Self {{ X }}\n}}\n"


class TestBuildVariants:
    def test_one_trait_under_two_cfgs_keeps_the_cfg_tag(self) -> None:
        text = "struct X;\n" + _TWIN.format("unix", "From<u8>") + _TWIN.format("windows", "From<u8>")
        ids = [i for i in _members(text) if "from" in i]
        assert ids == ["X::from#cfg(unix)", "X::from#cfg(windows)"]

    def test_a_third_impl_adds_its_trait_to_both(self) -> None:
        text = (
            "struct X;\n"
            + _TWIN.format("unix", "From<u8>")
            + _TWIN.format("windows", "From<u8>")
            + "impl From<u16> for X { fn from(_: u16) -> Self { X } }\n"
        )
        ids = [i for i in _members(text) if "from" in i]
        assert ids == [
            "X::from#impl(From<u8>,cfg(unix))",
            "X::from#impl(From<u8>,cfg(windows))",
            "X::from#impl(From<u16>)",
        ]
        assert [build_variant_set(i) for i in ids] == ["X::from#impl(From<u8>)"] * 2 + [None]

    def test_impls_nothing_tells_apart_stay_one_id(self) -> None:
        text = "struct X;\n" + "impl From<u8> for X { fn from(_: u8) -> Self { X } }\n" * 2
        ids = _members(text)
        assert ids.count("X::from") == 2
        assert ids == _members(text)


_TRAITS = [
    ("From<(A, B)>", "From<(A,B)>"),
    ("Handler<fn(A, B) -> std::io::Result<C>>", "Handler<fn(A,B)=std_io_Result<C>>"),
    ("From<&'a mut str>", "From<&mut_str>"),
    ("Visitor<'de>", "Visitor"),
    ("std::ops::Add<&'a dyn a::b::Shape>", "std_ops_Add<&dyn_a_b_Shape>"),
    ("From<\n    Vec<u8>, // bytes. a/b #1\n    /* :: */ 4\n>", "From<Vec<u8>,4>"),
    ("::core::convert::From<<T as a::Tr>::Out>", "core_convert_From<<T_as_a_Tr>_Out>"),
    ("From<r#type::X>", "From<type_X>"),
    ("From<[u8; 4]>", "From<[u8;4]>"),
    ("Pick<'x'>", "Pick<'x'>"),
    ("Pick<'/'>", "Pick<'_'>"),
    ("From<)>", "From<)>"),
    ("P<\n    u8,\n    (u16, [T; 2],),\n>", "P<u8,(u16,[T;2])>"),
    ("Store for Repo<Mem>", "Store_for_Repo<Mem>"),
]


@pytest.mark.parametrize(("written", "tag"), _TRAITS)
def test_every_reader_of_an_id_survives_the_trait_text(written: str, tag: str) -> None:
    assert _rust_trait_tag(written) == tag
    base = "src/a.rs::m::X::from"
    for payload in (f"impl({tag})", f"impl({tag},cfg(all(unix,not(x))))"):
        symbol_id = f"{base}#{payload}"
        assert split_symbol_id(symbol_id) == (base, payload)
        assert base_symbol_id(symbol_id) == base
        assert id_segment_name(symbol_id.rsplit("::", 1)[-1]) == "from"
        assert file_of_symbol(symbol_id) == "src/a.rs"
        assert file_path_of(symbol_id) == "src/a.rs"
        assert untyped_symbol_id(symbol_id) == symbol_id
        assert (overload_signature(symbol_id) or "")[:1] != "1"
        assert display_name(symbol_id) == "m.X.from"
        assert bare_name(symbol_id) == "from"
        assert symbol_id in symbol_id_variants(f"src/a.rs::m.X.from#{payload}")
        # The web client and the editor extension split on the separator alone.
        assert symbol_id.split("::") == ["src/a.rs", "m", "X", f"from#{payload}"]
    assert symbol_id_arity(f"{base}#impl({tag})") is None
    assert symbol_id_arity(f"{base}#impl({tag},cfg(unix))") == "cfg(unix)"


def _graph(files: dict[str, str], root: Path):
    builder = GraphBuilder(root)
    for path, text in files.items():
        builder.add_file(_parse(path, text, root))
    return builder.build()


def test_a_trait_method_dispatches_to_an_owned_implementation(tmp_path: Path) -> None:
    graph = _graph(
        {
            "lib.rs": "pub trait Store { fn put(&self); }\npub trait Log { fn put(&self); }\n"
            "pub struct Mem;\nimpl Store for Mem { fn put(&self) {} }\n"
            "impl Log for Mem { fn put(&self) {} }\n"
        },
        tmp_path,
    )
    dispatched = {
        (u, v) for u, v, d in graph.edges(data=True) if d.get("edge_type") == "dispatches_to"
    }
    assert dispatched == {
        ("lib.rs::Store::put", "lib.rs::Mem::put#impl(Store)"),
        ("lib.rs::Log::put", "lib.rs::Mem::put#impl(Log)"),
    }


def test_a_call_reaches_a_method_of_an_impl_for_a_reference(tmp_path: Path) -> None:
    graph = _graph(
        {
            "lib.rs": "pub trait Store { fn put(&self); }\npub struct Mem;\n"
            "impl Store for &Mem { fn put(&self) {} }\n"
            "pub fn run(m: &Mem) { m.put(); }\n"
        },
        tmp_path,
    )
    called = [
        v for _, v, d in graph.out_edges("lib.rs::run", data=True) if d.get("edge_type") == "calls"
    ]
    assert called == ["lib.rs::Mem::put"]


@pytest.mark.parametrize("error", ["io", "fmt"])
def test_a_call_reaches_the_impl_that_takes_its_argument(error: str, tmp_path: Path) -> None:
    text = f"{_ERROR}{_SECOND}pub fn run(e: std::{error}::Error) -> Error {{ Error::from(e) }}\n"
    graph = _graph({"src/lib.rs": text}, tmp_path)
    called = [
        v
        for _, v, d in graph.out_edges("src/lib.rs::run", data=True)
        if d.get("edge_type") == "calls"
    ]
    assert called == [f"src/lib.rs::Error::from#impl(From<std_{error}_Error>)"]


def test_a_call_whose_argument_is_not_known_is_left_open(tmp_path: Path) -> None:
    text = f"{_ERROR}{_SECOND}pub fn run() -> Error {{ Error::from(unknown!()) }}\n"
    graph = _graph({"src/lib.rs": text}, tmp_path)
    (call,) = [c for c in open_calls(graph) if c.name == "from"]
    assert (call.reason, call.closed) == ("overload", True)
    assert len(call.candidates) == 2


_FAN = """pub struct Fan;
pub trait Mk { fn make() -> u8; }
"""
_FAN_VARIANTS = """impl Fan {
    #[cfg(windows)] pub fn make() -> u8 { 2 }
    #[cfg(unix)] pub fn make() -> u8 { 1 }
}
"""
_FAN_TRAIT = "impl Mk for Fan { fn make() -> u8 { 9 } }\n"
_FAN_REPO = {
    "Cargo.toml": '[package]\nname = "demo"\nversion = "0.1.0"\nedition = "2021"\n',
    "src/lib.rs": "pub mod fan;\npub mod run;\n",
    "src/run.rs": "use crate::fan::Fan;\n\npub fn run() -> u8 { Fan::make() }\n",
}


@pytest.mark.parametrize(
    "parts", [(_FAN_VARIANTS, _FAN_TRAIT), (_FAN_TRAIT, _FAN_VARIANTS)], ids=["first", "last"]
)
def test_an_inherent_method_of_several_builds_is_called_in_each(
    parts: tuple[str, str], tmp_path: Path
) -> None:
    graph = _graph({**_FAN_REPO, "src/fan.rs": _FAN + "".join(parts)}, tmp_path)
    assert {
        v
        for _, v, d in graph.out_edges("src/run.rs::run", data=True)
        if d.get("edge_type") == "calls"
    } == {"src/fan.rs::Fan::make#cfg(unix)", "src/fan.rs::Fan::make#cfg(windows)"}


def test_an_update_that_moves_an_impl_past_build_variants_equals_a_full_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parse_in_process(monkeypatch)
    last = {**_FAN_REPO, "src/fan.rs": _FAN + _FAN_VARIANTS + _FAN_TRAIT}
    first = {**_FAN_REPO, "src/fan.rs": _FAN + _FAN_TRAIT + _FAN_VARIANTS}
    edited = {**first, "src/run.rs": first["src/run.rs"].replace("run()", "again()")}
    repo = PatchedRepo(tmp_path, last)
    for files in (first, edited, last):
        _, wrong, _ = repo.update(files)
        assert wrong == []


_KINDS = (
    "pub enum Color {\n    Auto(u8),\n    Begin(u8),\n}\npub enum Mode {\n    Auto(u8),\n}\n"
    "pub struct Begin(u8);\n"
)


@pytest.mark.parametrize(
    ("body", "called"),
    [
        ("pub fn run() { Mode::Auto(1); }", ["Auto#in(Mode)"]),
        ("pub fn run() { Color::Auto(1); }", ["Auto#in(Color)"]),
        ("use crate::kinds::Mode::*;\npub fn run() { Auto(1); }", ["Auto#in(Mode)"]),
        ("pub fn run() { Color::Begin(1); }", ["Begin#in(Color)"]),
        ("pub fn run() { Begin(1); }", ["Begin"]),
    ],
)
def test_a_call_reaches_the_variant_whose_enum_it_names(
    body: str, called: list[str], tmp_path: Path
) -> None:
    graph = _graph(
        {
            "src/lib.rs": "mod kinds;\nmod run;\n",
            "src/kinds.rs": _KINDS,
            "src/run.rs": f"use crate::kinds::{{Begin, Color, Mode}};\n{body}\n",
        },
        tmp_path,
    )
    assert [
        v.removeprefix("src/kinds.rs::")
        for _, v, d in graph.out_edges("src/run.rs::run", data=True)
        if d.get("edge_type") == "calls"
    ] == called


def test_a_use_of_the_member_with_the_plain_id_keeps_it_alive(tmp_path: Path) -> None:
    graph = _graph(
        {
            "lib.rs": "mod msg;\nuse msg::Begin;\npub fn run(b: Begin) {}\n",
            "msg.rs": "pub enum Message {\n    Begin(u8),\n}\npub struct Begin;\n",
        },
        tmp_path,
    )
    analyzer = DeadCodeAnalyzer(graph, git_meta_map={})
    assert analyzer._overload_unit("msg.rs::Begin") == [
        "msg.rs::Begin",
        "msg.rs::Begin#in(Message)",
    ]


_REPO = {
    "Cargo.toml": '[package]\nname = "demo"\nversion = "0.1.0"\nedition = "2021"\n',
    "src/lib.rs": "pub mod error;\npub mod color;\npub mod run;\n",
    "src/error.rs": _ERROR,
    "src/color.rs": "pub enum Color {\n    Auto,\n}\n",
    "src/run.rs": (
        "use crate::color::Color;\nuse crate::error::Error;\n\n"
        "pub fn wrap(e: std::io::Error) -> Error { Error::from(e) }\n"
        "pub fn pick() -> Color { Color::Auto }\n"
    ),
}


@pytest.mark.parametrize(
    ("path", "added"),
    [("src/error.rs", _SECOND), ("src/color.rs", "pub enum Mode {\n    Auto,\n}\n")],
    ids=["impl", "variant"],
)
def test_an_update_that_renames_an_id_moves_its_callers_in_other_files(
    path: str, added: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second member renames the first; dropping it renames it back."""
    parse_in_process(monkeypatch)
    repo = PatchedRepo(tmp_path, _REPO)
    one = dict(_REPO)
    two = {**_REPO, path: _REPO[path] + added}
    for files in (two, one, two):
        _, wrong, moved = repo.update(files)
        assert wrong == []
        if path == "src/error.rs":
            assert "src/run.rs" in moved


_BEGINNING = "pub enum Error { Io, Text }\n"


@pytest.mark.parametrize(
    ("path", "first", "second"),
    [
        ("src/error.rs", _ERROR.removeprefix(_BEGINNING), _SECOND),
        (
            "src/color.rs",
            "pub enum Color {\n    Auto(u8),\n}\n",
            "pub enum Mode {\n    Auto(u8),\n}\n",
        ),
    ],
    ids=["impl", "variant"],
)
def test_an_update_that_only_reorders_equals_a_full_build(
    path: str, first: str, second: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parse_in_process(monkeypatch)
    head = _BEGINNING if path == "src/error.rs" else ""
    files = {
        **_REPO,
        "src/run.rs": "use crate::color::{Color, Mode};\nuse crate::error::Error;\n\n"
        "pub fn wrap(e: std::io::Error) -> Error { Error::from(e) }\n"
        "pub fn pick() -> Mode { Mode::Auto(1) }\n",
        path: head + first + second,
    }
    repo = PatchedRepo(tmp_path, files)
    for text in (head + second + first, head + first + second):
        _, wrong, _ = repo.update({**files, path: text})
        assert wrong == []


@pytest.mark.parametrize("block", ['extern "C"', 'unsafe extern "C"'])
def test_an_extern_function_leads_to_its_c_definition(tmp_path: Path, block: str) -> None:
    files = {
        "src/lib.rs": block + ' {\n    pub fn user_agent() -> *const u8;\n}\n'
        "pub fn run() { unsafe { user_agent(); } }\n",
        "export.c": 'const char *user_agent(void)\n{\n\treturn "x";\n}\n',
    }
    graph = _graph(files, tmp_path)
    assert "export.c::user_agent" in graph.successors("src/lib.rs::run")


def test_a_trait_method_stays_the_callee(tmp_path: Path) -> None:
    files = {
        "store.rs": "pub trait Store { fn put(&self); }\npub fn run(s: &dyn Store) { s.put(); }\n",
        "other.rs": "use crate::store::run;\npub struct Store;\nimpl Store { pub fn put(&self) {} }\n",
        "lib.rs": "mod store;\nmod other;\n",
    }
    callees = _graph(files, tmp_path).successors("store.rs::run")
    assert [c for c in callees if c.endswith("put")] == ["store.rs::Store::put"]


_TWINS = {
    "Cargo.toml": '[package]\nname = "demo"\nversion = "0.1.0"\n',
    "src/main.rs": '#[cfg(unix)]\n#[path = "unix.rs"]\nmod imp;\n'
    '#[cfg(windows)]\n#[path = "windows.rs"]\nmod imp;\nmod run;\nfn main() { imp::f(); }\n',
    "src/run.rs": "pub fn run() { crate::imp::f(); }\n",
    "src/unix.rs": "pub fn f() {}\n",
    "src/windows.rs": "pub fn g() {}\n",
    "src/other.rs": "pub fn f() {}\n",
}


@pytest.mark.parametrize(
    ("path", "text", "woken"),
    [
        ("src/windows.rs", "pub fn g() {}\npub fn f() {}\n", True),
        ("src/main.rs", _TWINS["src/main.rs"].replace("windows.rs", "other.rs"), True),
        ("src/unix.rs", "pub fn h() {}\n", True),
        ("src/windows.rs", "pub fn g() { let _ = 1; }\n", False),
    ],
    ids=["gains the name", "another path", "loses the name", "body only"],
)
def test_an_update_of_one_file_of_a_module_with_two(
    path: str, text: str, woken: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parse_in_process(monkeypatch)
    repo = PatchedRepo(tmp_path, _TWINS)
    # There and back: the way back takes away what the first update added.
    for files in ({**_TWINS, path: text}, _TWINS):
        plan, wrong, moved = repo.update(files)
        assert wrong == []
        assert ("src/run.rs" in moved) == woken
        # An edit that moves a module rebuilds.
        assert plan.eligible is (path != "src/main.rs")
