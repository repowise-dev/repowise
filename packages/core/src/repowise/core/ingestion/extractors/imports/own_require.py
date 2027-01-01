"""Whether a JavaScript ``require`` is one that the file declares itself, not Node's.

A plain parameter is Node's: bundler and AMD wrappers pass the real one in. So are
``createRequire`` for this file and an ambient ``declare const require``.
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
_NAME_TYPES = ("identifier", "shorthand_property_identifier_pattern")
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
_BLOCK_TYPES = ("statement_block", "program")
_FUNCTION_TYPES = (
    "function_declaration",
    "function_expression",
    "generator_function_declaration",
    "generator_function",
    "arrow_function",
    "method_definition",
)


def is_own_require(call: Node) -> bool:
    """Whether the ``require`` that *call* calls is declared by the file."""
    root = call
    while root.parent is not None:
        root = root.parent
    return any(
        start <= call.start_byte and call.end_byte <= end
        for start, end in _own_require_scopes(root)
    )


@lru_cache(maxsize=1)
def _own_require_scopes(root: Node) -> tuple[tuple[int, int], ...]:
    """The byte ranges in which ``require`` is the file's own."""
    scopes = []
    for match in _REQUIRE_NAME.finditer(root.text or b""):
        start, end = (root.start_byte + at for at in match.span())
        name = root.descendant_for_byte_range(start, end)
        if name is None or name.type not in _NAME_TYPES or name.text != b"require":
            continue
        declaration = _declaration_of(name)
        scope = _scope_of(declaration) if declaration is not None else None
        if scope is not None:
            scopes.append((scope.start_byte, scope.end_byte))
    return tuple(scopes)


def _declaration_of(name: Node) -> Node | None:
    """The declaration that gives *name*; ``None`` when it is only used there, or is Node's."""
    node, owner = name, name.parent
    while owner is not None and owner.type in _PATTERN_TYPES:
        if owner.child_by_field_name("right") == node:
            return None
        node, owner = owner, owner.parent
    if owner is None:
        return None
    if owner.type == "formal_parameters":
        # ``(require = custom) => ..`` chooses its own, a plain parameter is given one.
        return node if node.type == "assignment_pattern" else None
    if owner.type == "import_clause":
        return owner
    given = (owner.child_by_field_name(field) for field in _NAME_FIELDS.get(owner.type, ()))
    if next((child for child in given if child is not None), None) != node:
        return None
    return None if _is_nodes(owner) else owner


def _is_nodes(declaration: Node) -> bool:
    value = declaration.child_by_field_name("value")
    if declaration.type == "required_parameter":
        return value is None
    return value is not None and _NODE_REQUIRE.fullmatch(value.text or b"") is not None


def _scope_of(declaration: Node) -> Node | None:
    """The part of the file that sees the declared name; ``None`` for an ambient one."""
    if declaration.type == "function_expression":
        return declaration
    parent = declaration.parent
    if parent is not None and parent.type == "formal_parameters":
        return parent.parent
    # A ``var`` lives on to the end of its function.
    is_var = parent is not None and parent.type == "variable_declaration"
    while parent is not None and not _ends_scope(parent, is_var):
        if parent.type == "ambient_declaration":
            return None
        parent = parent.parent
    return parent


def _ends_scope(block: Node, is_var: bool) -> bool:
    if block.type not in _BLOCK_TYPES:
        return False
    holder = block.parent
    return not is_var or holder is None or holder.type in _FUNCTION_TYPES
