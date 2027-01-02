"""An edit to what a Rust file declares patches the graph, and the patch equals a full build.

Every case moves an edge of a file nobody edited, which the test asserts. Each edit is
also undone, so adding and removing are both patched.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit._graph_edits import _files
from tests.unit._graph_parity import PatchedRepo, parse_in_process

_REPO = _files("""
=== Cargo.toml
[package]
name = "shop"
version = "0.1.0"
=== src/lib.rs
pub mod blanket;
pub mod kinds;
pub mod make;
pub mod more;
pub mod names;
pub mod run;
pub mod show;
pub mod state;
pub mod user;
=== src/kinds.rs
pub struct Foo;
impl Foo {
    pub fn go(&self) -> i32 { 1 }
    pub fn next(&self) -> Bar { Bar }
}
pub struct Bar;
impl Bar {
    pub fn go(&self) -> i32 { 2 }
}
=== src/make.rs
use crate::kinds::Foo;
pub fn make() -> Foo { Foo }
=== src/more.rs
pub struct Far;
=== src/names.rs
pub use crate::kinds::*;
pub use crate::make::make as build;
=== src/state.rs
use crate::kinds::Foo;
pub struct Inner { pub item: Foo }
pub struct Hold { pub mid: Inner }
=== src/run.rs
pub trait Run {
    fn run(&self) -> i32;
    fn twice(&self) -> i32 { self.run() }
}
=== src/show.rs
use crate::kinds::{Bar, Foo};
use crate::run::Run;
impl Run for Foo {
    fn run(&self) -> i32 { 1 }
}
impl Run for Bar {
    fn run(&self) -> i32 { 2 }
}
=== src/blanket.rs
pub trait Tell {
    fn tell(&self) -> i32;
}
=== src/user.rs
use crate::blanket::Tell;
use crate::kinds::Bar;
use crate::make::make;
use crate::names::{build, Foo};
use crate::run::Run;
use crate::state::Hold;
pub fn chain(h: &Hold) -> i32 { h.mid.item.go() }
pub fn made() -> i32 { make().next().go() }
pub fn built() -> i32 { build().go() }
pub fn named(f: Foo) -> i32 { f.next().go() }
pub fn shown(b: Bar) -> i32 { b.run() + b.twice() }
pub fn told(b: Bar) -> i32 { b.tell() }
""")

Edits = dict[str, tuple[str, str]]

#: Each edits one text of a file.
_CASES: dict[str, Edits] = {
    "function renamed": {"src/make.rs": ("fn make(", "fn made(")},
    "return type": {"src/make.rs": ("-> Foo { Foo }", "-> crate::kinds::Bar { crate::kinds::Bar }")},
    "method renamed": {"src/kinds.rs": ("fn next(", "fn after(")},
    "method return type": {"src/kinds.rs": ("next(&self) -> Bar { Bar }", "next(&self) -> Foo { Foo }")},
    "field type": {"src/state.rs": ("item: Foo", "item: crate::kinds::Bar")},
    "field type two hops up": {
        "src/state.rs": (
            "pub struct Hold { pub mid: Inner }",
            "pub struct Other { pub item: crate::kinds::Bar }\npub struct Hold { pub mid: Other }",
        )
    },
    "impl moved to another file": {
        "src/kinds.rs": ("impl Bar {\n    pub fn go(&self) -> i32 { 2 }\n}\n", ""),
        "src/more.rs": ("pub struct Far;", "impl crate::kinds::Bar {\n    pub fn go(&self) -> i32 { 2 }\n}"),
    },
    "own method before a trait's": {
        "src/more.rs": ("pub struct Far;", "impl crate::kinds::Bar {\n    pub fn run(&self) -> i32 { 3 }\n}")
    },
    "trait impl removed": {"src/show.rs": ("impl Run for Bar {\n    fn run(&self) -> i32 { 2 }\n}\n", "")},
    "trait impl for another type": {"src/show.rs": ("impl Run for Bar", "impl Run for crate::more::Far")},
    "trait default given": {
        "src/show.rs": ("fn run(&self) -> i32 { 2 }", "fn run(&self) -> i32 { 2 }\n    fn twice(&self) -> i32 { 4 }")
    },
    "trait method renamed": {"src/run.rs": ("fn twice(", "fn thrice(")},
    "impl of a trait nobody had": {
        "src/more.rs": (
            "pub struct Far;",
            "impl crate::blanket::Tell for crate::kinds::Bar {\n    fn tell(&self) -> i32 { 1 }\n}",
        )
    },
    "impl for every type": {
        "src/more.rs": (
            "pub struct Far;",
            "impl<T> crate::blanket::Tell for T {\n    fn tell(&self) -> i32 { 1 }\n}",
        )
    },
    "impl for every type with a bound": {
        "src/more.rs": (
            "pub struct Far;",
            "impl<T: crate::run::Run> crate::blanket::Tell for T {\n    fn tell(&self) -> i32 { 1 }\n}",
        )
    },
    "glob re-export gone": {"src/names.rs": ("pub use crate::kinds::*;\n", "")},
    "re-export of another function": {
        "src/names.rs": ("crate::make::make as build", "crate::more::other as build"),
        "src/more.rs": ("pub struct Far;", "pub fn other() -> crate::kinds::Bar { crate::kinds::Bar }"),
    },
    "name before a glob": {"src/names.rs": ("pub use crate::kinds::*;", "pub use crate::kinds::*;\npub type Foo = crate::kinds::Bar;")},
}


@pytest.fixture(autouse=True)
def _no_parse_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    parse_in_process(monkeypatch)


def _edited(edits: Edits) -> dict[str, str]:
    files = dict(_REPO)
    for path, (old, new) in edits.items():
        assert files[path].count(old) == 1, (path, old)
        files[path] = files[path].replace(old, new)
    return files


def test_an_edit_and_its_undoing_patch_to_the_full_graph(tmp_path: Path) -> None:
    repo = PatchedRepo(tmp_path, _REPO)
    problems = []
    for case, edits in _CASES.items():
        for step, files in (("edit", _edited(edits)), ("undo", _REPO)):
            plan, wrong, moved = repo.update(files)
            if not plan.eligible:
                problems.append(f"{case}, {step}: {plan.reason}")
            if not moved:
                problems.append(f"{case}, {step}: moves no other file")
            problems += [f"{case}, {step}: {line}" for line in wrong]
    assert not problems, "\n".join(problems)


def test_a_route_follows_the_function_its_handler_names(tmp_path: Path) -> None:
    router = "use axum::{Router, routing::get};\npub fn app() -> Router {\n"
    router += '    Router::new().route("/", get(crate::names::build))\n}\n'
    lib = _REPO["src/lib.rs"] + "pub mod web;\n"
    before = {**_REPO, "src/web.rs": router, "src/lib.rs": lib}
    after = {**before, **{p: _edited(_CASES["re-export of another function"])[p] for p in _REPO}}
    after["src/lib.rs"] = lib
    repo = PatchedRepo(tmp_path, before)

    def linked() -> set[str]:
        return {v for (u, v), e in repo.full[1].items() if u == "src/web.rs" and "framework" in str(e)}

    for files, target in ((after, "src/more.rs"), (before, "src/make.rs")):
        plan, wrong, _moved = repo.update(files)
        assert plan.eligible and not wrong
        assert linked() == {target}


_MODULES = {
    "module declared": ("src/more.rs", "pub mod late;\n"),
    "inline module": ("src/more.rs", "pub mod late { pub fn on() {} }\n"),
    "file added": ("src/late.rs", "pub fn on() {}\n"),
}


@pytest.mark.parametrize("case", _MODULES)
def test_an_edit_to_the_modules_of_a_crate_rebuilds(case: str, tmp_path: Path) -> None:
    """Which file is which module is read off all files at once, so nobody recorded who asked."""
    path, text = _MODULES[case]
    repo = PatchedRepo(tmp_path, _REPO)
    plan, wrong, _ = repo.update({**_REPO, path: _REPO.get(path, "") + text})
    assert not plan.eligible
    assert "modules it declares changed" in plan.reason or "a Rust file was added" in plan.reason
    assert not wrong


def test_a_module_moved_between_inline_modules_rebuilds(tmp_path: Path) -> None:
    lib = "pub mod one { %s }\npub mod two { %s }\npub mod user;\n"
    use = "pub fn user() -> i32 { crate::one::x::on() + crate::two::x::on() }\n"
    start = {
        "Cargo.toml": _REPO["Cargo.toml"],
        "src/lib.rs": lib % ("pub mod x;", ""),
        "src/one/x.rs": "pub fn on() -> i32 { 1 }\n",
        "src/two/x.rs": "pub fn on() -> i32 { 2 }\n",
        "src/user.rs": use,
    }
    repo = PatchedRepo(tmp_path, start)
    plan, wrong, _ = repo.update({**start, "src/lib.rs": lib % ("", "pub mod x;")})
    assert plan.reason == "src/lib.rs: the modules it declares changed"
    assert not wrong


_BUILDS = _files("""
=== Cargo.toml
[package]
name = "shop"
version = "0.1.0"
=== src/lib.rs
#[cfg(unix)]
#[path = "unix.rs"]
mod imp;
#[cfg(windows)]
#[path = "windows.rs"]
mod imp;
pub mod other;
pub mod user;
=== src/other.rs
pub struct Cmd;
pub fn open() -> i32 { 3 }
""")

_SHOUT = "macro_rules! shout { () => {} }\npub(crate) use shout;\n"


@pytest.mark.parametrize(
    ("unix", "windows", "both", "call"),
    [
        pytest.param(
            "pub fn open() -> i32 { 1 }\n",
            "pub fn close() -> i32 { 2 }\n",
            "pub fn close() -> i32 { 2 }\npub fn open() -> i32 { 2 }\n",
            "crate::imp::open()",
            id="function",
        ),
        pytest.param(
            "pub struct Cmd;\nimpl Cmd { pub fn open() -> i32 { 1 } }\n",
            "pub struct Cmd;\nimpl Cmd { pub fn close() -> i32 { 1 } }\n",
            "pub struct Cmd;\nimpl Cmd { pub fn close() -> i32 { 1 } pub fn open() -> i32 { 1 } }\n",
            "crate::imp::Cmd::open()",
            id="method",
        ),
        pytest.param(
            "pub struct Cmd(pub i32);\n",
            "pub struct Other(pub i32);\n",
            "pub struct Other(pub i32);\npub struct Cmd(pub i32);\n",
            "crate::imp::Cmd(1).0",
            id="type",
        ),
        pytest.param(
            "pub enum Cmd { Open(i32) }\n",
            "pub enum Cmd { Close(i32) }\n",
            "pub enum Cmd { Close(i32), Open(i32) }\n",
            "{ let _ = crate::imp::Cmd::Open(1); 1 }",
            id="variant",
        ),
        pytest.param(
            _SHOUT,
            "pub fn close() {}\n",
            "pub fn close() {}\n" + _SHOUT,
            "{ crate::imp::shout!(); 1 }",
            id="macro",
        ),
        pytest.param(
            "pub fn open() -> i32 { 1 }\n",
            "pub fn close() -> i32 { 2 }\n",
            "pub fn close() -> i32 { 2 }\n#[allow(non_upper_case_globals)]\npub static open: fn() -> i32 = close;\n",
            "crate::imp::open()",
            id="static",
        ),
        pytest.param(
            "pub struct Cmd(pub i32);\n",
            "pub fn close() {}\n",
            "pub fn close() {}\nimpl crate::other::Cmd { pub fn x(&self) {} }\n",
            "{ let _ = crate::imp::Cmd(1); 1 }",
            id="impl",
        ),
        pytest.param(
            "pub fn open() -> i32 { 1 }\n",
            "pub use crate::other::open;\n",
            "#[allow(non_upper_case_globals)]\npub static open: fn() -> i32 = crate::other::open;\n",
            "crate::imp::open()",
            id="static for a re-export",
        ),
    ],
)
def test_an_update_of_one_file_of_a_module_with_two(
    tmp_path: Path, unix: str, windows: str, both: str, call: str
) -> None:
    """A call into a module with a file per build runs what each file that has the name holds."""
    start = {
        **_BUILDS,
        "src/unix.rs": unix,
        "src/windows.rs": windows,
        "src/user.rs": f"pub fn user() -> i32 {{ {call} }}\n",
    }
    repo = PatchedRepo(tmp_path, start)
    for files in ({**start, "src/windows.rs": both}, start):
        plan, wrong, moved = repo.update(files)
        assert plan.eligible, plan.reason
        assert not wrong, "\n".join(wrong)
        assert moved == {"src/user.rs"}


_FOREIGN = {
    "Cargo.toml": _REPO["Cargo.toml"],
    "src/lib.rs": "pub mod ffi;\npub mod more;\npub mod user;\n",
    "src/ffi.rs": 'extern "C" { pub fn helper() -> i32; }\n',
    "src/more.rs": "pub fn x() {}\n",
    "src/user.rs": "pub fn user() -> i32 { unsafe { crate::ffi::helper() } }\n",
}


@pytest.mark.parametrize(
    ("path", "added"),
    [
        pytest.param("src/more.rs", '#[no_mangle]\npub extern "C" fn helper() -> i32 { 1 }\n', id="rust"),
        pytest.param("native/helper.c", "int helper(void) { return 1; }\n", id="c"),
    ],
)
def test_a_definition_of_a_foreign_function_reaches_its_callers(
    path: str, added: str, tmp_path: Path
) -> None:
    """The call of a function that is only declared goes on to the one definition of its name."""
    start = {**_FOREIGN, path: _FOREIGN.get(path, "int other(void) { return 1; }\n")}
    repo = PatchedRepo(tmp_path, start)
    for files in ({**start, path: start[path] + added}, start):
        plan, wrong, moved = repo.update(files)
        assert plan.eligible, plan.reason
        assert not wrong, "\n".join(wrong)
        assert moved == {"src/user.rs"}


_DEFINED = '#[no_mangle]\npub extern "C" fn helper() -> i32 { 1 }\n'


@pytest.mark.parametrize(
    ("first", "second", "edited"),
    [
        pytest.param(
            _DEFINED, _DEFINED, "use crate::ffi::Other;\n" + _DEFINED, id="the one that imports it"
        ),
        pytest.param(
            "use crate::ffi::Other;\n" + _DEFINED,
            _DEFINED,
            "use crate::ffi::Other;\n" + _DEFINED,
            id="a second one that imports it",
        ),
        pytest.param(
            "",
            f'#[cfg(target_os = "linux")]\n{_DEFINED}#[cfg(target_os = "macos")]\n{_DEFINED}',
            "".join(f'#[cfg(target_os = "{s}")]\n{_DEFINED}' for s in ("linux", "macos", "windows")),
            id="one more build",
        ),
    ],
)
def test_which_definition_a_foreign_function_means(
    first: str, second: str, edited: str, tmp_path: Path
) -> None:
    start = {
        **_FOREIGN,
        "src/lib.rs": "pub mod ffi;\npub mod more;\npub mod one;\npub mod user;\n",
        "src/ffi.rs": "pub struct Other;\n" + _FOREIGN["src/ffi.rs"],
        "src/one.rs": first,
        "src/more.rs": second,
    }
    repo = PatchedRepo(tmp_path, start)
    for files in ({**start, "src/more.rs": edited}, start):
        plan, wrong, moved = repo.update(files)
        assert plan.eligible, plan.reason
        assert not wrong, "\n".join(wrong)
        assert moved == {"src/user.rs"}


def test_a_re_export_decides_which_definition_a_foreign_function_means(tmp_path: Path) -> None:
    """Nobody edits the file that defines it, and its import leads elsewhere."""
    lib = "pub mod ffi;\npub mod more;\npub mod one;\npub mod other;\npub mod user;\npub use crate::%s::Other;\n"
    start = {
        **_FOREIGN,
        "src/lib.rs": lib % "ffi",
        "src/ffi.rs": "pub struct Other;\n" + _FOREIGN["src/ffi.rs"],
        "src/other.rs": "pub struct Other;\n",
        "src/one.rs": "use crate::Other;\n" + _DEFINED,
        "src/more.rs": _DEFINED,
    }
    repo = PatchedRepo(tmp_path, start)
    for files in ({**start, "src/lib.rs": lib % "other"}, start):
        plan, wrong, moved = repo.update(files)
        assert plan.eligible, plan.reason
        assert not wrong, "\n".join(wrong)
        assert "src/user.rs" in moved


def test_a_field_added_reaches_who_already_reads_it(tmp_path: Path) -> None:
    start = {
        **_REPO,
        "src/user.rs": "use crate::state::Inner;\n"
        "pub fn user(i: Inner) -> i32 { let Inner { extra, .. } = i; extra.go() }\n",
    }
    repo = PatchedRepo(tmp_path, start)
    more = start["src/state.rs"].replace("item: Foo", "item: Foo, pub extra: crate::kinds::Bar")
    for files in ({**start, "src/state.rs": more}, start):
        plan, wrong, moved = repo.update(files)
        assert plan.eligible, plan.reason
        assert not wrong, "\n".join(wrong)
        assert moved == {"src/user.rs"}


def test_a_struct_that_becomes_an_enum_reaches_who_names_its_variant(tmp_path: Path) -> None:
    start = {
        **_REPO,
        "src/more.rs": "pub struct Cmd { pub x: i32 }\n",
        "src/user.rs": "use crate::more::Cmd;\npub fn user() { let _ = Cmd::Open(1); }\n",
    }
    repo = PatchedRepo(tmp_path, start)
    for files in ({**start, "src/more.rs": "pub enum Cmd { Open(i32) }\n"}, start):
        plan, wrong, moved = repo.update(files)
        assert plan.eligible, plan.reason
        assert not wrong, "\n".join(wrong)
        assert moved == {"src/user.rs"}


def _c_export(name: str, abi: str = "C", attr: str = "#[no_mangle]") -> str:
    return f'{attr}\npub extern "{abi}" fn {name}() -> i32 {{ 1 }}\n'


_NEXT, _RESET = _c_export("counter_next"), _c_export("counter_reset")

_BOUND = {
    "Cargo.toml": '[package]\nname = "counter"\n\n[lib]\ncrate-type = ["staticlib"]\n',
    "src/lib.rs": _NEXT + _RESET,
    "include/Counter.h": "int counter_next(void);\nint counter_reset(void);\n",
    "include/module.modulemap": 'module CCounter {\n    header "Counter.h"\n}\n',
    "managed/Os.cs": (
        "using System.Runtime.InteropServices;\n"
        "static class Os {\n"
        '  [DllImport("engine")] public static extern uint enTick();\n'
        "}\n"
    ),
    "java/org/demo/Codec.java": (
        "package org.demo;\npublic class Codec {\n    public native int run(int n);\n}\n"
    ),
    "native/engine.cpp": (
        'extern "C" unsigned enTick() { return 1; }\n'
        'extern "C" int Java_org_demo_Codec_run(void* env, void* self, int n) { return n; }\n'
    ),
}

_BOTH = {"counter_next", "counter_reset"}


@pytest.mark.parametrize(
    ("source", "left"),
    [
        pytest.param(
            _c_export("counter_next", "system") + _c_export("counter_reset", "system"),
            set(),
            id="abi-of-both",
        ),
        pytest.param(_c_export("counter_next", "system") + _RESET, {"counter_reset"}, id="abi-of-one"),
        pytest.param(
            _c_export("counter_next", attr="#[inline]") + _RESET,
            {"counter_reset"},
            id="no_mangle-dropped",
        ),
        pytest.param(
            _c_export("counter_next", attr='#[export_name = "elsewhere"]') + _RESET,
            {"counter_reset"},
            id="export_name-given",
        ),
        pytest.param(_c_export("counter_step") + _RESET, {"counter_reset"}, id="one-renamed"),
        pytest.param(_RESET, {"counter_reset"}, id="one-removed"),
        pytest.param(
            _c_export("counter_step") + _c_export("counter_clear"), set(), id="both-renamed"
        ),
        pytest.param("pub fn nothing() {}\n", set(), id="both-removed"),
    ],
)
def test_an_update_of_a_rust_export_gives_the_bridge_edges_of_a_full_build(
    tmp_path: Path, source: str, left: set[str]
) -> None:
    repo = PatchedRepo(tmp_path, _BOUND)

    def bridged(hint: str) -> set[tuple[str, str]]:
        return {key for key, e in repo.full[1].items() if hint in str(e)}

    def others() -> set[tuple[str, str]]:
        return bridged("native_bridge:pinvoke") | bridged("native_bridge:jni")

    def reached() -> set[str]:
        return {v.split("::")[1] for _u, v in bridged("native_bridge:rust_export")}

    untouched = others()
    assert len(untouched) == 2
    assert reached() == _BOTH
    for files, expected in (({**_BOUND, "src/lib.rs": source}, left), (_BOUND, _BOTH)):
        _plan, wrong, _moved = repo.update(files)
        assert not wrong, "\n".join(wrong)
        assert reached() == expected
        assert (("include/Counter.h", "src/lib.rs") in repo.full[1]) == bool(expected)
        assert others() == untouched


def test_the_patched_cases_of_a_rust_export_are_patched_not_rebuilt(tmp_path: Path) -> None:
    repo = PatchedRepo(tmp_path, _BOUND)
    changed = _c_export("counter_next", "system") + _RESET
    for files in ({**_BOUND, "src/lib.rs": changed}, _BOUND):
        plan, wrong, _moved = repo.update(files)
        assert plan.eligible, plan.reason
        assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize(
    ("path", "text"),
    [
        pytest.param("include/module.modulemap", 'module CCounter {\n    header "Counter.h"\n    link "other"\n}\n', id="link"),
        pytest.param("include/Counter.h", "int counter_reset(void);\n", id="declaration-removed"),
        pytest.param("native/extra.c", "int counter_next(void) { return 2; }\n", id="competitor-added"),
        pytest.param("Cargo.toml", '[package]\nname = "counter"\n', id="crate-type-dropped"),
    ],
)
def test_an_update_of_what_the_binding_reads_gives_the_full_graph(
    tmp_path: Path, path: str, text: str
) -> None:
    repo = PatchedRepo(tmp_path, _BOUND)
    for files in ({**_BOUND, path: text}, _BOUND):
        _plan, wrong, _moved = repo.update(files)
        assert not wrong, "\n".join(wrong)
