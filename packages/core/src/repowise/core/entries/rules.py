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
    """Whether *node* is test code inside a source file: it, or a Rust module around it, says so."""
    parts = node.split("::")
    for end in range(len(parts), 1, -1):
        symbol = "::".join(parts[:end])
        attrs = graph.nodes.get(symbol, {}) if symbol in graph else {}
        if attrs.get("language") == "rust" and any(
            rust_attribute_is_test(d) for d in attrs.get("decorators") or ()
        ):
            return True
    return False


def never_an_entry(graph: Any, node: str) -> bool:
    """A test, a constructor or a protocol method."""
    attrs = graph.nodes.get(node, {}) if node in graph else {}
    return attrs.get("name") in _PROTOCOL or is_constructor(attrs) or is_test_symbol(graph, node)
