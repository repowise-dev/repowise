"""Functions that are never where the code is started from, though nothing calls them."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from repowise.core.analysis.health.complexity.languages import get_language_map
from repowise.core.test_paths import rust_attribute_is_test

# Construction and protocol methods are not operations a reader asks about.
_PROTOCOL = frozenset({"__new__", "__post_init__", "__repr__", "__str__", "__eq__", "__hash__"})
# Swift and Kotlin constructors are a syntax node; these are the names their symbols get.
_NODE_NAMED = frozenset({"init", "constructor"})


def is_constructor(attrs: Mapping[str, Any]) -> bool:
    """Whether a symbol builds an object: by its language's name for it, or its class's own name."""
    name = attrs.get("name") or ""
    if name and name == attrs.get("parent_name"):
        return True
    lmap = get_language_map(attrs.get("language") or "")
    if lmap is None:
        return False
    if name in lmap.ctor_names or (lmap.ctor_kinds and name in _NODE_NAMED):
        return True
    return lmap.ctor_name_pattern is not None and bool(lmap.ctor_name_pattern.fullmatch(name))


def is_test_symbol(graph: Any, node: str) -> bool:
    """Whether *node* is test code inside a source file (:func:`is_test_line`)."""
    attrs = graph.nodes.get(node, {}) if node in graph else {}
    path, line = attrs.get("file_path"), attrs.get("start_line")
    return attrs.get("language") == "rust" and is_test_line(graph, path, line)


def is_test_line(graph: Any, path: str | None, line: int | None) -> bool:
    """Whether a Rust test, or a module kept for tests, holds the line. By lines: the
    id of a symbol below a nested module or an ``impl`` does not name the module."""
    if not line or path not in graph or graph.nodes[path].get("language") != "rust":
        return False
    return any(
        (at := graph.nodes[held]).get("node_type") == "symbol"
        and (at.get("start_line") or 0) <= line <= (at.get("end_line") or 0)
        and any(rust_attribute_is_test(d) for d in at.get("decorators") or ())
        for held in graph.successors(path)
    )


def never_an_entry(graph: Any, node: str) -> bool:
    """A test, a constructor or a protocol method."""
    attrs = graph.nodes.get(node, {}) if node in graph else {}
    return attrs.get("name") in _PROTOCOL or is_constructor(attrs) or is_test_symbol(graph, node)
