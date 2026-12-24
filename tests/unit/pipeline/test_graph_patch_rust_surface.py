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
pub mod user;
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
