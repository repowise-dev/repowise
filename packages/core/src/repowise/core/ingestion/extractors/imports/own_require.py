"""Whether a JavaScript ``require`` is one that the file declares itself, not Node's.

A plain parameter is Node's: bundler and AMD wrappers pass the real one in. So are
``createRequire`` for this file and an ambient ``declare const require``. Scopes are not
told apart: a file with its own ``require`` anywhere has none of its inline ones recorded.
"""

from __future__ import annotations

import re
from functools import lru_cache

from tree_sitter import Node

_REQUIRE_NAME = re.compile(rb"\brequire\b")
# Made for another path, it would resolve ``./x`` from there.
_NODE_REQUIRE = re.compile(
    rb"(?:\w+\.)?createRequire\(\s*(?:import\.meta\.(?:url|filename)|__filename)\s*,?\s*\)"
)
_PATTERN_TYPES = (
    "object_pattern",
    "array_pattern",
    "pair_pattern",
    "rest_pattern",
    "assignment_pattern",
    "object_assignment_pattern",
)
# The field of each declaration that holds the name it gives.
_NAME_FIELDS = {
    "variable_declarator": ("name",),
    "function_declaration": ("name",),
    "function_expression": ("name",),
    "import_specifier": ("alias", "name"),
    "required_parameter": ("pattern",),
}


def is_own_require(call: Node) -> bool:
    """Whether the file of *call* declares a ``require``, in any scope."""
    root = call
    while root.parent is not None:
        root = root.parent
    return _declares_require(root)


@lru_cache(maxsize=1)
def _declares_require(root: Node) -> bool:
    for match in _REQUIRE_NAME.finditer(root.text or b""):
        start, end = (root.start_byte + at for at in match.span())
        name = root.descendant_for_byte_range(start, end)
        if name is not None and name.text == b"require" and _is_declared_by(name):
            return True
    return False


def _is_declared_by(name: Node) -> bool:
    """Whether *name* is given by a declaration here, and not only used."""
    node, owner = name, name.parent
    while owner is not None and owner.type in _PATTERN_TYPES:
        if owner.child_by_field_name("right") == node:
            return False
        node, owner = owner, owner.parent
    if owner is None:
        return False
    if owner.type == "formal_parameters":
        # ``(require = custom) => ..`` chooses its own, a plain parameter is given one.
        return node.type == "assignment_pattern"
    if owner.type == "import_clause":
        return True
    given = (owner.child_by_field_name(field) for field in _NAME_FIELDS.get(owner.type, ()))
    return next((c for c in given if c is not None), None) == node and not _is_nodes(owner)


def _is_nodes(declaration: Node) -> bool:
    value = declaration.child_by_field_name("value")
    if value is None:
        holder = declaration.parent and declaration.parent.parent
        return declaration.type == "required_parameter" or (
            holder is not None and holder.type == "ambient_declaration"
        )
    return _NODE_REQUIRE.fullmatch(value.text or b"") is not None
