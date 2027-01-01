"""Swift constructor detail belongs to a site, even when two sites share a graph edge."""

from pathlib import Path

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.call_resolver import CallResolver


def _resolve(root, source, caller="make"):
    path = "Test.swift"
    (root / path).write_text(source)
    parser = ASTParser()
    parsed = {
        f.path: parser.parse_file(f, Path(f.abs_path).read_bytes())
        for f in FileTraverser(root).traverse()
    }
    builder = GraphBuilder(root)
    for file in parsed.values():
        builder.add_file(file)
    graph = builder.build()
    resolver = CallResolver(parsed, {p: set() for p in parsed}, repo_path=root)
    calls = resolver.resolve_file(path, parsed[path].calls)
    return graph, [c for c in calls if c.caller_id == f"Test.swift::{caller}"]


def test_overloads_share_one_edge_but_keep_their_own_sites(tmp_path):
    source = """struct User {
    init(id: Int) {}
    init(name: String) {}
}
func make() { _ = User(id: 1); _ = User(name: "Ann") }
"""
    graph, calls = _resolve(tmp_path, source)
    assert list(graph.successors("Test.swift::make")) == ["Test.swift::User"]
    assert len(calls) == 2
    assert {c.initializer for c in calls} == {
        (source.index("User(id:"), "Test.swift::User::init#1(id:Int)"),
        (source.index("User(name:"), "Test.swift::User::init#1(name:String)"),
    }


def test_unresolved_and_synthesized_initializers_have_no_detail(tmp_path):
    _, calls = _resolve(
        tmp_path,
        """struct User {
    init(id: Int) {}
    init(id: String) {}
}
struct Row { let id: Int }
func make() { _ = User(id: unknown); _ = Row(id: 2) }
""",
    )
    assert {c.callee_id for c in calls} == {"Test.swift::User", "Test.swift::Row"}
    assert all(c.initializer is None for c in calls)


def test_delegation_and_initializer_reference(tmp_path):
    source = """struct User {
    init(id: Int) {}
    init() { self.init(id: 1) }
}
func make() { _ = User.init(id:) }
"""
    _, calls = _resolve(tmp_path, source)
    assert all(c.initializer is None for c in calls)
    _, delegated = _resolve(tmp_path, source, "User::init#0")
    assert [c.initializer for c in delegated] == [
        (source.index("init(id: 1)"), "Test.swift::User::init#1")
    ]


def test_reusing_caller_after_an_initializer_label_changes(tmp_path):
    caller = tmp_path / "Test.swift"
    caller.write_text("func make() { _ = User(id: 42) }\n")
    model = tmp_path / "Model.swift"
    parser = ASTParser()

    def resolve(label, cached=None):
        model.write_text(f"struct User {{ init({label}: Int) {{}} }}\n")
        parsed = {}
        for file in FileTraverser(tmp_path).traverse():
            if cached is not None and file.path == caller.name:
                parsed[file.path] = cached
            else:
                parsed[file.path] = parser.parse_file(file, Path(file.abs_path).read_bytes())
        resolver = CallResolver(parsed, {p: set() for p in parsed}, repo_path=tmp_path)
        calls = resolver.resolve_file(caller.name, parsed[caller.name].calls)
        return parsed[caller.name], [c.initializer for c in calls]

    cached, before = resolve("id")
    assert before == [(caller.read_bytes().index(b"User"), "Model.swift::User::init")]
    assert resolve("other", cached)[1] == resolve("other")[1] == [None]


def test_opaque_value_is_distinct_from_a_label_only_reference(tmp_path):
    source = """import Foundation
struct User {
    init(id: Int32) {}
}
func make() { _ = User(id: ProcessInfo.processInfo.processIdentifier); _ = User.init(id:) }
"""
    _, calls = _resolve(tmp_path, source)
    assert [c.initializer for c in calls if c.initializer] == [
        (source.index("User(id:"), "Test.swift::User::init")
    ]
