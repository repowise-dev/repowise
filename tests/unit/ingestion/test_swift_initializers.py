"""What the symbols of Swift initializers and aliases do to the links between types."""

from __future__ import annotations

from pathlib import Path

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder


def _links(root: Path, files: dict[str, str], *kinds: str) -> set[tuple[str, str]]:
    for name, text in files.items():
        (root / name).write_text(text, encoding="utf-8")
    builder, parser = GraphBuilder(root), ASTParser()
    for info in FileTraverser(root).traverse():
        builder.add_file(parser.parse_file(info, Path(info.abs_path).read_bytes()))
    edges = builder.build().edges(data="edge_type")
    return {(a.split("::", 1)[-1], b) for a, b, kind in edges if kind in kinds}


def test_a_nested_alias_takes_nothing_from_a_class_of_its_name(tmp_path: Path) -> None:
    files = {
        "a.swift": "class View {}\nclass Config {}\nfunc go() { _ = View() }\n",
        "b.swift": (
            "struct Q { typealias View = Int }\n"
            "class Holder {\n typealias Config = [String: Int]\n}\nclass Sub: Config {}\n"
        ),
    }
    assert _links(tmp_path, files, "calls") == {("go", "a.swift::View")}
    assert _links(tmp_path, files, "extends") == {("Sub", "a.swift::Config")}


def test_no_type_extends_an_extension(tmp_path: Path) -> None:
    files = {
        "a.swift": "extension View { func big() {} }\nextension Base { func more() {} }\n",
        "b.swift": "class Base {}\n",
        "c.swift": "struct Page: View {}\nclass Child: Base {}\nextension Child: Mark {}\nprotocol Mark {}\n",
    }
    assert _links(tmp_path, files, "extends", "implements") == {
        ("Child", "b.swift::Base"),
        ("Child", "c.swift::Mark"),
    }


def test_a_construction_links_to_the_type_and_an_initializer_calls(tmp_path: Path) -> None:
    files = {
        "a.swift": (
            "protocol P {\n init(z: Int)\n}\n"
            "class A: P {\n required init(z: Int) { go() }\n init(y: Int) { self.init(z: y) }\n"
            " func go() {}\n deinit { go() }\n}\n"
            "class B: A {\n required init(z: Int) { super.init(z: z) }\n deinit {}\n}\n"
            "func make() { _ = A(z: 1) ; _ = A.init(y: 1) ; let a: A = .init(z: 2) }\n"
        )
    }
    assert _links(tmp_path, files, "calls") >= {
        ("make", "a.swift::A"),
        ("A::init#1(z:Int)", "a.swift::A::go"),
        ("A::deinit", "a.swift::A::go"),
    }
    assert not _links(tmp_path, files, "dispatches_to")
