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
        "Cargo.toml": "[package]\nname = \"app\"\nversion = \"0.1.0\"\n",
        "src/lib.rs": "mod config;\nmod real;\npub fn f(c: config::Config) {}\n",
        "src/config.rs": "pub use crate::real::Config;\n",
        "src/real.rs": "pub struct Config;\n",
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
