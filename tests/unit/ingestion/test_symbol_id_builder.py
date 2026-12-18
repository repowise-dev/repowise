"""The symbol id builder spells every id the graph builder emits."""

from __future__ import annotations

from pathlib import Path

from repowise.core.ingestion.graph import GraphBuilder
from repowise.core.ingestion.parser import ASTParser
from repowise.core.ingestion.symbol_identity import (
    file_of_symbol,
    local_symbol_id,
    make_symbol_id,
    module_symbol_id,
)
from repowise.core.ingestion.traverser import FileInfo

# Nested classes, a SQL name qualified with a dot, and a path holding ``::``.
# Paths are only strings here, so the last one runs on every platform even
# though Windows cannot create such a file.
_FILES = {
    "pkg/mod.py": (
        "python",
        "class Outer:\n    class Inner:\n        def meth(self):\n            pass\n"
        "    def top(self):\n        pass\n\ndef f():\n    pass\n\nf()\n",
    ),
    "src/Foo.java": ("java", "package x;\npublic class Foo {\n  static class Bar {\n    void baz() {}\n  }\n}\n"),
    "db/schema.sql": ("sql", "CREATE TABLE app.users (id int);\n"),
    "a::b/odd.py": ("python", "def g():\n    pass\n"),
}


def _graph(root: Path, files: dict[str, tuple[str, str]] = _FILES):
    parser = ASTParser()
    builder = GraphBuilder(root)
    for path, (language, text) in files.items():
        source = text.encode()
        info = FileInfo(
            path=path,
            abs_path=str(root / path),
            language=language,
            size_bytes=len(source),
            git_hash="0",
            last_modified=0.0,
            is_test=False,
            is_config=False,
            is_api_contract=False,
            is_entry_point=False,
        )
        builder.add_file(parser.parse_file(info, source))
    return builder.build()


def test_builder_reproduces_every_graph_symbol_id(tmp_path: Path) -> None:
    graph = _graph(tmp_path)
    expected = {
        make_symbol_id("pkg/mod.py", "Outer"),
        make_symbol_id("pkg/mod.py", "Outer", "Inner"),
        make_symbol_id("pkg/mod.py", "Inner", "meth"),
        make_symbol_id("pkg/mod.py", "Outer", "top"),
        make_symbol_id("pkg/mod.py", "f"),
        make_symbol_id("src/Foo.java", "Foo"),
        make_symbol_id("src/Foo.java", "Foo", "Bar"),
        make_symbol_id("src/Foo.java", "Bar", "baz"),
        make_symbol_id("db/schema.sql", "app.users"),
        make_symbol_id("a::b/odd.py", "g"),
        *(module_symbol_id(path) for path in _FILES),
    }
    symbols = {n for n, d in graph.nodes(data=True) if d.get("node_type") == "symbol"}
    assert symbols == expected
    # Spelled out once, so a change to the builder cannot pass by changing both sides.
    assert "pkg/mod.py::Outer::Inner" in symbols
    assert "pkg/mod.py::__module__" in symbols
    assert "db/schema.sql::app.users" in symbols


def test_file_of_symbol_reads_the_path_back(tmp_path: Path) -> None:
    graph = _graph(tmp_path)
    for node, data in graph.nodes(data=True):
        if data.get("node_type") == "symbol" and "::" not in data["file_path"]:
            assert file_of_symbol(node) == data["file_path"]


def test_helpers() -> None:
    assert make_symbol_id("a.py", "C", "m#1") == "a.py::C::m#1"
    assert module_symbol_id("a.py") == "a.py::__module__"
    assert file_of_symbol("a.py::C::m") == "a.py"
    assert file_of_symbol("a.py") == "a.py"
    assert local_symbol_id("a.py::C::m#1") == "C::m#1"
    assert local_symbol_id("a.py") == ""


def _symbol_table(root: Path, files: dict[str, tuple[str, str]]) -> dict[str, tuple[str, int]]:
    graph = _graph(root, files)
    return {
        node: (data["kind"], data["start_line"])
        for node, data in graph.nodes(data=True)
        if data.get("node_type") == "symbol" and not node.endswith("::__module__")
    }


def _heritage_edges(root: Path, files: dict[str, tuple[str, str]]) -> set[tuple[str, str, str]]:
    graph = _graph(root, files)
    return {
        (source, target, data["edge_type"])
        for source, target, data in graph.edges(data=True)
        if data.get("edge_type") in ("extends", "implements")
    }


_ISSUE_SOURCE = (
    "export const EXPORT_PDF = 'reveal.exportPDF'\n"
    "export type EXPORT_PDF = typeof EXPORT_PDF\n"
    "export const Theme = { dark: 'dark', light: 'light' } as const\n"
    "export interface Theme { dark: string; light: string }\n"
)


def test_a_type_beside_a_value_of_the_same_name_gets_the_type_suffix(tmp_path: Path) -> None:
    table = _symbol_table(tmp_path, {"commands.ts": ("typescript", _ISSUE_SOURCE)})
    assert table == {
        "commands.ts::EXPORT_PDF": ("constant", 1),
        "commands.ts::EXPORT_PDF#type": ("type_alias", 2),
        "commands.ts::Theme": ("variable", 3),
        "commands.ts::Theme#type": ("interface", 4),
    }


def test_a_lone_type_alias_keeps_its_plain_id(tmp_path: Path) -> None:
    table = _symbol_table(tmp_path, {"t.ts": ("typescript", "export type Foo = string | number\n")})
    assert table == {"t.ts::Foo": ("type_alias", 1)}


def test_a_lone_interface_keeps_its_plain_id(tmp_path: Path) -> None:
    table = _symbol_table(tmp_path, {"t.ts": ("typescript", "export interface Bar { a: string }\n")})
    assert table == {"t.ts::Bar": ("interface", 1)}


def test_a_lone_type_alias_beside_unrelated_values_keeps_its_plain_id(tmp_path: Path) -> None:
    source = "export const other = 1\nexport type Foo = string\n"
    table = _symbol_table(tmp_path, {"t.ts": ("typescript", source)})
    assert table == {"t.ts::other": ("variable", 1), "t.ts::Foo": ("type_alias", 2)}


def test_classes_and_enums_keep_their_plain_ids(tmp_path: Path) -> None:
    source = "export class Widget {}\nexport enum Mode { A, B }\nexport type Alias = Widget\n"
    table = _symbol_table(tmp_path, {"t.ts": ("typescript", source)})
    assert table == {
        "t.ts::Widget": ("class", 1),
        "t.ts::Mode": ("enum", 2),
        "t.ts::Alias": ("type_alias", 3),
    }


def test_a_let_variable_and_its_type_alias_split(tmp_path: Path) -> None:
    source = "export let counter = 0\nexport type counter = number\n"
    table = _symbol_table(tmp_path, {"t.ts": ("typescript", source)})
    assert table["t.ts::counter"] == ("variable", 1)
    assert table["t.ts::counter#type"] == ("type_alias", 2)
    assert len(table) == 2


def test_an_arrow_function_and_its_interface_split(tmp_path: Path) -> None:
    source = "export const handler = () => 1\nexport interface handler { id: string }\n"
    table = _symbol_table(tmp_path, {"t.ts": ("typescript", source)})
    assert set(table) == {"t.ts::handler", "t.ts::handler#type"}
    assert table["t.ts::handler#type"] == ("interface", 2)
    assert table["t.ts::handler"][1] == 1


def test_a_function_declaration_and_its_type_alias_split(tmp_path: Path) -> None:
    source = "export function build() { return 1 }\nexport type build = () => number\n"
    table = _symbol_table(tmp_path, {"t.ts": ("typescript", source)})
    assert table == {
        "t.ts::build": ("function", 1),
        "t.ts::build#type": ("type_alias", 2),
    }


def test_function_overloads_keep_their_ids_while_the_alias_takes_the_suffix(tmp_path: Path) -> None:
    source = (
        "export function pick(a: string): string\n"
        "export function pick(a: number): number\n"
        "export function pick(a: any): any { return a }\n"
        "export type pick = typeof pick\n"
    )
    table = _symbol_table(tmp_path, {"t.ts": ("typescript", source)})
    assert "t.ts::pick#type" in table
    assert table["t.ts::pick#type"] == ("type_alias", 4)
    assert {kind for node, (kind, _) in table.items() if node != "t.ts::pick#type"} == {"function"}
    assert all(node.startswith("t.ts::pick") for node in table)


def test_merged_interfaces_without_a_value_share_the_plain_id(tmp_path: Path) -> None:
    source = "export interface Opts { a: string }\nexport interface Opts { b: string }\n"
    table = _symbol_table(tmp_path, {"t.ts": ("typescript", source)})
    assert set(table) == {"t.ts::Opts"}


def test_merged_interfaces_beside_a_value_all_take_the_type_suffix(tmp_path: Path) -> None:
    source = (
        "export const Opts = { a: 1 }\n"
        "export interface Opts { a: number }\n"
        "export interface Opts { b: number }\n"
    )
    table = _symbol_table(tmp_path, {"t.ts": ("typescript", source)})
    assert set(table) == {"t.ts::Opts", "t.ts::Opts#type"}
    assert table["t.ts::Opts"] == ("variable", 1)
    assert table["t.ts::Opts#type"][0] == "interface"


def test_a_tsx_file_splits_the_same_way(tmp_path: Path) -> None:
    source = "export const Size = { s: 1 } as const\nexport type Size = typeof Size[keyof typeof Size]\n"
    table = _symbol_table(tmp_path, {"ui/size.tsx": ("typescript", source)})
    assert table == {
        "ui/size.tsx::Size": ("variable", 1),
        "ui/size.tsx::Size#type": ("type_alias", 2),
    }


def test_a_javascript_file_with_a_same_named_const_is_unaffected(tmp_path: Path) -> None:
    source = "export const Theme = { dark: 'dark' }\nexport function Theme2() {}\n"
    table = _symbol_table(tmp_path, {"t.js": ("javascript", source)})
    assert set(table) == {"t.js::Theme", "t.js::Theme2"}
    assert not any("#type" in node for node in table)


def test_a_type_beside_a_value_in_another_file_keeps_its_plain_id(tmp_path: Path) -> None:
    files = {
        "values.ts": ("typescript", "export const Theme = { dark: 'dark' } as const\n"),
        "types.ts": ("typescript", "export interface Theme { dark: string }\n"),
    }
    table = _symbol_table(tmp_path, files)
    assert table == {
        "values.ts::Theme": ("variable", 1),
        "types.ts::Theme": ("interface", 1),
    }


_THEME_FILE = (
    "typescript",
    "export const Theme = { dark: 'dark' } as const\nexport interface Theme { dark: string }\n"
    "export class Impl implements Theme {}\nexport interface Sub extends Theme {}\n",
)


def test_same_file_implements_and_extends_resolve_to_the_type_side(tmp_path: Path) -> None:
    edges = _heritage_edges(tmp_path, {"a.ts": _THEME_FILE})
    assert edges == {
        ("a.ts::Impl", "a.ts::Theme#type", "implements"),
        ("a.ts::Sub", "a.ts::Theme#type", "extends"),
    }


def test_imported_implements_and_extends_resolve_to_the_type_side(tmp_path: Path) -> None:
    files = {
        "a.ts": (
            "typescript",
            "export const Theme = { dark: 'dark' } as const\n"
            "export interface Theme { dark: string }\n",
        ),
        "b.ts": (
            "typescript",
            "import { Theme } from './a'\n"
            "export class Other implements Theme {}\n"
            "export interface Sub2 extends Theme {}\n",
        ),
    }
    edges = _heritage_edges(tmp_path, files)
    assert edges == {
        ("b.ts::Other", "a.ts::Theme#type", "implements"),
        ("b.ts::Sub2", "a.ts::Theme#type", "extends"),
    }
