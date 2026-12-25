"""A type found by its name alone ties two files for reachability, never into a loop."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.ingestion.cohesion import (
    INFERRED_NAME_HINT,
    MODULE_DECLARATION_HINT,
    withdraw_weak_hint,
)
from repowise.core.ingestion.cycles import file_cycles
from repowise.core.ingestion.parser import ASTParser
from tests.unit.ingestion.test_cohesion_cycles import _builder
from tests.unit.ingestion.test_rust_type_use import _file_info


pytestmark = pytest.mark.usefixtures("loops_in_every_language")


def _graph(repo: Path, files: dict[str, str]):
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return _builder(repo).graph()


def _cargo(name: str) -> str:
    return f'[package]\nname = "{name}"\nversion = "0.1.0"\n'


_RUST = {
    "Cargo.toml": _cargo("app"),
    "src/lib.rs": "pub mod haystack;\npub mod path;\npub mod search;\n",
    "src/path.rs": "use crate::search::Search;\npub struct Printer { s: Search }\n",
    "src/haystack.rs": "use crate::search::Search;\npub struct Haystack { s: Search }\n",
}


def test_a_library_type_named_like_a_file_closes_no_loop(tmp_path: Path) -> None:
    search = "use std::path::Path;\npub struct Search;\npub fn run(p: &Path) {}\n"
    graph = _graph(tmp_path, {**_RUST, "src/search.rs": search})
    assert graph["src/search.rs"]["src/path.rs"]["hint_source"] == INFERRED_NAME_HINT
    assert file_cycles(graph) == []


@pytest.mark.parametrize(
    "search",
    [
        "pub struct Search;\npub fn run(h: &crate::haystack::Haystack) {}\n",
        "pub struct Search;\npub fn run(h: Vec<super::haystack::Haystack>) {}\n",
        # The module is imported and the type is named through it.
        "use crate::haystack;\npub struct Search;\npub fn run(h: haystack::Haystack) {}\n",
    ],
)
def test_a_rust_type_named_by_an_inline_path_still_closes_one(tmp_path: Path, search: str) -> None:
    graph = _graph(tmp_path, {**_RUST, "src/search.rs": search})
    assert "hint_source" not in graph["src/search.rs"]["src/haystack.rs"]
    assert file_cycles(graph) == [("src/haystack.rs", "src/search.rs")]


def test_a_rust_type_imported_through_a_reexport_is_no_guess(tmp_path: Path) -> None:
    graph = _graph(
        tmp_path,
        {
            "Cargo.toml": _cargo("app"),
            "src/lib.rs": "pub mod models;\npub mod api;\n",
            "src/models/mod.rs": "mod cipher;\npub use self::cipher::Cipher;\n",
            "src/models/cipher.rs": "pub struct Cipher;\n",
            "src/api.rs": "use crate::models::Cipher;\npub fn get(c: Cipher) {}\n",
        },
    )
    edge = graph["src/api.rs"]["src/models/cipher.rs"]
    assert "hint_source" not in edge


_USER = {
    "Cargo.toml": _cargo("app"),
    "src/lib.rs": "pub mod models;\npub mod api;\n",
    "src/models/user.rs": "use crate::api::Api;\npub struct User { a: Api }\n",
    "src/api.rs": "use crate::models::*;\npub struct Api;\npub fn get(u: User) {}\n",
}


@pytest.mark.parametrize(
    "files",
    [
        {"src/models/mod.rs": "mod user;\npub use user::*;\n"},
        {"src/models/mod.rs": "mod user;\npub use self::user::User;\n"},
        # Two modules pass it on.
        {
            "src/models/mod.rs": "mod user;\nmod all;\npub use all::*;\n",
            "src/models/all.rs": "pub use super::user::User;\n",
        },
        # A child sees what its parent imports for itself.
        {
            "src/models/mod.rs": "mod user;\npub use user::User;\n",
            "src/lib.rs": "pub mod models;\npub mod api;\nuse models::User;\n",
            "src/api.rs": "use super::*;\npub struct Api;\npub fn get(u: User) {}\n",
        },
    ],
    ids=["glob-of-glob", "glob-of-name", "two-modules", "super"],
)
def test_a_rust_type_behind_a_glob_is_a_written_link(tmp_path: Path, files: dict) -> None:
    graph = _graph(tmp_path, {**_USER, **files})
    assert "hint_source" not in graph["src/api.rs"]["src/models/user.rs"]
    assert any({"src/api.rs", "src/models/user.rs"} <= set(loop) for loop in file_cycles(graph))


@pytest.mark.parametrize(
    ("use", "written"),
    [
        ("use crate::prelude::Path;", "Path"),
        ("use crate::prelude::*;", "Path"),
        ("use std::path::Path;\nuse super::*;", "Path"),
        ("use super::*;", "std::path::Path"),
    ],
)
def test_a_library_type_passed_on_by_a_module_is_still_a_guess(
    tmp_path: Path, use: str, written: str
) -> None:
    graph = _graph(
        tmp_path,
        {
            "Cargo.toml": _cargo("app"),
            "src/lib.rs": "pub mod path;\npub mod prelude;\npub mod search;\n",
            "src/prelude.rs": "pub use std::path::Path;\n",
            "src/path.rs": "use crate::search::Search;\npub struct Path { s: Search }\n",
            "src/search.rs": f"{use}\npub struct Search;\npub fn run(p: &{written}) {{}}\n",
        },
    )
    assert graph["src/search.rs"]["src/path.rs"]["hint_source"] == INFERRED_NAME_HINT
    assert file_cycles(graph) == []


@pytest.mark.parametrize(
    ("use", "written", "guess"),
    [
        ("use crate::models::User;", "User", False),
        ("", "crate::models::User", False),
        ("use crate::models::Name as User;", "User", True),
    ],
)
def test_a_reexport_inside_a_macro_still_leads_to_the_type(
    tmp_path: Path, use: str, written: str, guess: bool
) -> None:
    files = {
        "src/models/mod.rs": "cfg_rt! {\n    mod user;\n    pub use user::User;\n}\n",
        "src/api.rs": f"{use}\npub struct Api;\npub fn get(u: {written}) {{}}\n",
    }
    graph = _graph(tmp_path, {**_USER, **files})
    assert ("hint_source" in graph["src/api.rs"]["src/models/user.rs"]) is guess


def test_a_module_kept_under_another_file_name_is_a_written_link(tmp_path: Path) -> None:
    files = {
        "Cargo.toml": _cargo("app"),
        "src/lib.rs": '#[path = "sys/config.rs"]\nmod imp;\npub fn f(c: imp::Config) {}\n',
        "src/sys/config.rs": "pub use elsewhere::Config;\n",
    }
    assert "hint_source" not in _graph(tmp_path, files)["src/lib.rs"]["src/sys/config.rs"]


@pytest.mark.parametrize(
    "models",
    [
        # Lines that pass nothing on do not make up for the hidden re-export.
        "cfg_rt! {\n    mod user;\n    pub use user::User;\n}\n"
        "#[cfg(test)]\nmod tests {\n    use super::*;\n}\n",
        "use std::io::*;\ncfg_rt! {\n    mod user;\n    pub use user::User;\n}\n",
        # Only the ``mod`` line knows the file.
        '#[path = "user.rs"]\nmod imp;\npub use imp::User;\n',
        '#[path = "user.rs"]\nmod imp;\npub use self::imp::User;\n',
    ],
)
def test_a_reexport_the_module_does_not_show_plainly_is_followed(
    tmp_path: Path, models: str
) -> None:
    files = {
        "src/models/mod.rs": models,
        "src/api.rs": "use crate::models::User;\npub struct Api;\npub fn get(u: User) {}\n",
    }
    graph = _graph(tmp_path, {**_USER, **files})
    assert "hint_source" not in graph["src/api.rs"]["src/models/user.rs"]


@pytest.mark.parametrize("globs", [("a", "b"), ("b", "a")])
def test_the_order_of_the_use_lines_changes_nothing(tmp_path: Path, globs: tuple) -> None:
    uses = "".join(f"use crate::{g}::*;\n" for g in globs)
    files = {
        "src/lib.rs": "pub mod models;\npub mod a;\npub mod b;\npub mod m;\npub mod api;\n",
        "src/models/mod.rs": "pub mod user;\n",
        "src/a.rs": "pub use crate::m::*;\n",
        "src/b.rs": "pub use crate::m::User;\n",
        "src/m.rs": "cfg_rt! {\n    pub use crate::models::user::User;\n}\n",
        "src/api.rs": f"{uses}pub struct Api;\npub fn get(u: User) {{}}\n",
    }
    graph = _graph(tmp_path, {**_USER, **files})
    assert "hint_source" not in graph["src/api.rs"]["src/models/user.rs"]


def test_a_path_to_another_type_of_the_same_name_is_a_guess(tmp_path: Path) -> None:
    files = {
        "src/lib.rs": "pub mod user;\npub mod types;\npub mod api;\n",
        "src/user.rs": "use crate::api::Api;\npub struct User { a: Api }\n",
        "src/types.rs": "pub struct User;\n",
        "src/api.rs": "pub struct Api;\npub fn get(u: crate::types::User) {}\n",
    }
    graph = _graph(tmp_path, {"Cargo.toml": _cargo("app"), **files})
    assert file_cycles(graph) == []


def test_modules_that_pass_each_other_on_end_the_search(tmp_path: Path) -> None:
    files = {
        "src/lib.rs": "pub mod models;\npub mod a;\npub mod b;\npub mod api;\n",
        "src/models/mod.rs": "mod user;\n",
        "src/a.rs": "pub use crate::b::*;\n",
        "src/b.rs": "pub use crate::a::*;\n",
        "src/api.rs": "use crate::a::*;\npub struct Api;\npub fn get(u: User) {}\n",
    }
    graph = _graph(tmp_path, {**_USER, **files})
    assert graph["src/api.rs"]["src/models/user.rs"]["hint_source"] == INFERRED_NAME_HINT


def test_a_type_the_rust_file_declares_is_its_own(tmp_path: Path) -> None:
    files = {
        "Cargo.toml": _cargo("app"),
        "src/lib.rs": "pub mod format;\npub mod fixed;\n",
        "src/format.rs": "pub enum Fixed { A }\npub fn show(f: Fixed) {}\n",
        "src/fixed.rs": "pub struct Offset;\n",
    }
    assert not _graph(tmp_path, files).has_edge("src/format.rs", "src/fixed.rs")


@pytest.mark.parametrize(
    ("written", "qualifier"),
    [
        ("Haystack", None),
        ("&crate::haystack::Haystack", "crate::haystack"),
        ("grep::printer::Stats<W>", "grep::printer"),
        ("&mut dyn a::Sink", "a"),
    ],
)
def test_a_rust_type_reference_keeps_the_path_before_its_name(
    written: str, qualifier: str | None
) -> None:
    source = f"fn f(x: {written}) {{}}\n"
    refs = ASTParser().parse_file(_file_info("a.rs", "/r/a.rs"), source.encode()).type_refs
    assert [r.qualifier for r in refs] == [qualifier]


def test_a_rust_path_through_a_declared_module_is_a_written_link(tmp_path: Path) -> None:
    files = {
        "Cargo.toml": _cargo("app"),
        "src/lib.rs": "mod config;\npub fn f(c: config::Config) {}\n",
        # Defined in another crate, so no file here declares it.
        "src/config.rs": "pub use elsewhere::Config;\n",
    }
    # Without it dead code would read `mod config;` as the only link.
    assert "hint_source" not in _graph(tmp_path, files)["src/lib.rs"]["src/config.rs"]


_CMAKE = "add_library(app src/a.cpp src/b.cpp)\n"


def test_a_cpp_type_the_file_declares_is_never_a_sibling_s(tmp_path: Path) -> None:
    body = "struct KernelArgs {{ int x; }};\nvoid {name}(KernelArgs args) {{}}\n"
    files = {f"src/{n}.cpp": body.format(name=n) for n in ("a", "b")}
    graph = _graph(tmp_path, {"CMakeLists.txt": _CMAKE, **files})
    assert not graph.has_edge("src/a.cpp", "src/b.cpp")
    assert graph.nodes["src/a.cpp"]["local_type_uses"] == {"KernelArgs"}


def test_a_cpp_forward_declaration_is_not_the_file_s_own_type(tmp_path: Path) -> None:
    files = {
        "CMakeLists.txt": "add_library(app src/a.cpp src/b.cpp src/c.cpp)\n",
        "src/a.cpp": "class Widget;\nvoid use(Widget* w) {}\n",
        "src/b.cpp": "class Widget;\nvoid other(Widget* w) {}\n",
        "src/c.cpp": "class Widget { public: int x; };\n",
    }
    graph = _graph(tmp_path, files)
    # The sibling that defines it, not the one that only announces it too.
    assert graph.has_edge("src/a.cpp", "src/c.cpp") and not graph.has_edge("src/a.cpp", "src/b.cpp")


def test_a_cpp_type_is_never_a_sibling_function_of_that_name(tmp_path: Path) -> None:
    files = {
        "CMakeLists.txt": _CMAKE,
        "src/a.cpp": "void draw(const filter& f) {}\n",
        "src/b.cpp": "int filter(int x) { return x; }\n",
    }
    assert not _graph(tmp_path, files).has_edge("src/a.cpp", "src/b.cpp")


def test_a_cpp_sibling_type_is_reachable_and_closes_no_loop(tmp_path: Path) -> None:
    files = {
        "CMakeLists.txt": _CMAKE,
        "src/a.cpp": "struct Left { int x; };\nvoid useRight(Right r) {}\n",
        "src/b.cpp": "struct Right { int x; };\nvoid useLeft(Left l) {}\n",
    }
    graph = _graph(tmp_path, files)
    assert graph["src/a.cpp"]["src/b.cpp"]["hint_source"] == INFERRED_NAME_HINT
    assert file_cycles(graph) == []


def test_a_typescript_type_no_import_binds_closes_no_loop(tmp_path: Path) -> None:
    files = {
        "src/Widget.ts": "import { run } from './run';\nexport interface Widget { r: typeof run }\n",
        "src/run.ts": "export function run(w: Widget) { return w; }\n",
    }
    graph = _graph(tmp_path, files)
    assert graph["src/run.ts"]["src/Widget.ts"]["hint_source"] == INFERRED_NAME_HINT
    assert file_cycles(graph) == []


@pytest.mark.parametrize("hint", [MODULE_DECLARATION_HINT, INFERRED_NAME_HINT])
def test_a_real_reference_withdraws_a_weak_hint(hint: str) -> None:
    data = {"hint_source": hint}
    withdraw_weak_hint(data)
    assert data == {}
