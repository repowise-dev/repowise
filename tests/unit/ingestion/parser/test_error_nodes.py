"""The search for syntax errors against a walk over every node."""

from __future__ import annotations

import pytest
from tree_sitter import Node, Parser

from repowise.core.ingestion.parser.grammars import _get_language
from repowise.core.ingestion.parser_helpers import _collect_error_nodes

_SOURCES = {
    "csharp": "class A {\n  int F(int a) { return a; }\n}\n",
    "go": "package p\nfunc F(a int) int {\n  return a\n}\n",
    "java": "class A {\n  int f(int a) { return a; }\n}\n",
    "kotlin": "class A {\n  fun f(a: Int): Int = a\n}\n",
    "python": "class A:\n  def f(self, a):\n    return [a]\n",
    "typescript": "class A {\n  f(a: number) { return [a]; }\n}\n",
}
_BREAKS = ("@", "\0", "$", "`", "?", "{", ")", '"')


def _every_node(root: Node) -> list[Node]:
    return [root, *(node for child in root.children for node in _every_node(child))]


@pytest.mark.parametrize("language", _SOURCES)
def test_every_error_is_found_in_source_order(language: str) -> None:
    source, parser = _SOURCES[language], Parser(_get_language(language))
    childless = 0
    for at in range(len(source) + 1):
        for wrong in _BREAKS:
            root = parser.parse((source[:at] + wrong + source[at:]).encode()).root_node
            errors = [node for node in _every_node(root) if node.type == "ERROR"]
            childless += any(not node.has_error for node in errors)
            assert _collect_error_nodes(root) == [
                f"Parse error at line {node.start_point[0] + 1}" for node in errors
            ]
    if language in ("csharp", "go", "python"):
        # The case a search that trusts ``has_error`` alone misses.
        assert childless
