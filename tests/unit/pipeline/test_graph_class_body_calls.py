"""A class body that calls its own class's method keeps both facts.

The graph holds one edge per ordered pair, and the class already has a
``has_method`` edge to the method. The call starts at the file's module symbol
then, so containment stays what it is and the method keeps its caller.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer
from repowise.core.ingestion.symbol_identity import module_symbol_id
from repowise.core.pipeline.incremental import build_repo_graph
from tests.unit._graph_parity import PatchedRepo, parse_in_process, write_files

#: One class per language, and the methods its body calls.
_BODIES = {
    "a.py": (
        "class A:\n    def make():\n        return 1\n    value = make()\n",
        {"make"},
    ),
    "a.ts": (
        "export class A {\n  static size = A.count();\n  static { A.boot(); }\n"
        "  static count() { return 1; }\n  static boot() { return 1; }\n}\n",
        {"count", "boot"},
    ),
    "a.js": (
        "export class A {\n  static size = A.count();\n  static { A.boot(); }\n"
        "  static count() { return 1; }\n  static boot() { return 1; }\n}\n",
        {"count", "boot"},
    ),
    "A.java": (
        "class A {\n  int value = make();\n  static int size = count();\n  static { boot(); }\n"
        "  private int make() { return 1; }\n  private static int count() { return 1; }\n"
        "  private static void boot() { }\n}\n",
        {"make", "count", "boot"},
    ),
    "A.kt": (
        "class A {\n  val value = make()\n  init { boot() }\n"
        "  private fun make(): Int { return 1 }\n  private fun boot() { }\n}\n",
        {"make", "boot"},
    ),
    "A.cs": (
        "class A {\n  static int size = Count();\n  int Value { get; } = Count();\n"
        "  static int Count() { return 1; }\n}\n",
        {"Count"},
    ),
    "A.dart": (
        "class A {\n  static int size = count();\n  static int count() { return 1; }\n}\n",
        {"count"},
    ),
    "a.cpp": (
        "class A {\n  int value = make();\n  static int make() { return 1; }\n};\n",
        {"make"},
    ),
}


@pytest.fixture(autouse=True)
def _in_process(monkeypatch: pytest.MonkeyPatch) -> None:
    parse_in_process(monkeypatch)


def _built(tmp_path: Path, path: str) -> Any:
    write_files(tmp_path, {path: _BODIES[path][0]})
    return build_repo_graph(tmp_path, [], collect_sources=True)[2]


@pytest.mark.parametrize("path", _BODIES)
def test_every_call_site_in_a_class_body_is_on_a_call_edge(tmp_path: Path, path: str) -> None:
    builder = _built(tmp_path, path)
    graph = builder.graph()
    (parsed,) = builder._parsed_files.values()
    methods = _BODIES[path][1]
    sites = {(c.target_name, c.line) for c in parsed.calls if c.target_name in methods}
    drawn = {
        (callee.rsplit("::", 1)[-1], line)
        for _, callee, data in graph.edges(data=True)
        if data["edge_type"] == "calls"
        for line in data["call_lines"]
    }
    assert {name for name, _ in sites} == methods
    assert sites <= drawn


@pytest.mark.parametrize("path", _BODIES)
def test_the_class_still_owns_the_method(tmp_path: Path, path: str) -> None:
    graph = _built(tmp_path, path).graph()
    for name in _BODIES[path][1]:
        edge = graph[f"{path}::A"][f"{path}::A::{name}"]
        assert edge["edge_type"] == "has_method"
        assert "call_lines" not in edge


def test_a_call_with_a_free_pair_still_starts_at_the_class(tmp_path: Path) -> None:
    files = {"a.py": "def make():\n    return 1\n\nclass A:\n    value = make()\n"}
    write_files(tmp_path, files)
    graph = build_repo_graph(tmp_path, [], collect_sources=True)[2].graph()
    assert graph["a.py::A"]["a.py::make"]["edge_type"] == "calls"
    assert not graph.has_edge(module_symbol_id("a.py"), "a.py::make")


def test_dead_code_sees_the_use_of_a_method_only_the_class_body_calls(tmp_path: Path) -> None:
    analyzer = DeadCodeAnalyzer(_built(tmp_path, "A.java").graph(), {})
    assert analyzer._has_inbound_use("A.java::A::make")


@pytest.mark.parametrize(
    ("path", "call"),
    [("a.py", "    value = make()\n"), ("a.ts", "  static { A.boot(); }\n")],
)
def test_a_patch_that_adds_or_removes_the_call_equals_a_full_build(
    tmp_path: Path, path: str, call: str
) -> None:
    text = _BODIES[path][0]
    other = {"other.py": "def ping():\n    return 1\n", "other.ts": "export const x = 1;\n"}
    repo = PatchedRepo(tmp_path, {**other, path: text})
    for edited in (text.replace(call, ""), text):
        assert edited != repo.files[path]
        plan, wrong, _ = repo.update({**other, path: edited})
        assert plan is not None
        assert wrong == []
