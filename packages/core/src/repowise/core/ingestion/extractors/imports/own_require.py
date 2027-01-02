"""Whether a JavaScript ``require`` is one that the file declares itself, not Node's.

A plain parameter is Node's: bundler and AMD wrappers pass the real one in. So are
``createRequire`` for this file and an ambient ``declare const require``. A declaration
counts in the innermost block or function around it: a ``var`` read past its block stays
Node's, which only keeps a file in use.
"""

from __future__ import annotations

import re
from functools import lru_cache

from tree_sitter import Node

_REQUIRE_NAME = re.compile(rb"\brequire\b")
# ``createRequire`` under any name it was imported as, for this file: also as
# ``createRequire(fileURLToPath(import.meta.url))``. Made for another path, it would
# resolve ``./x`` from there.
_NODE_REQUIRE = re.compile(
    rb"(?:(?:new\s++)?[\w$.]++\(\s*+)++(?:import\.meta\.(?:url|filename)|__filename)"
    rb"(?:\s*+(?:,\s*+)?\))++"
)
_PATTERN_TYPES = (
    "object_pattern",
    "array_pattern",
    "pair_pattern",
    "rest_pattern",
    "assignment_pattern",
    "object_assignment_pattern",
)
_SCOPE_TYPES = (
    "program",
    "statement_block",
    "switch_body",
    "for_statement",
    "function_declaration",
    "function_expression",
    "arrow_function",
    "method_definition",
    "generator_function",
    "generator_function_declaration",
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
    """Whether *call*, or the name it calls, is where a ``require`` of the file's own holds."""
    root = call
    while root.parent is not None:
        root = root.parent
    return any(start <= call.start_byte < end for start, end in _own_scopes(root))


@lru_cache(maxsize=1)
def _own_scopes(root: Node) -> list[tuple[int, int]]:
    """The byte range each ``require`` the file declares holds in."""
    scopes = []
    for match in _REQUIRE_NAME.finditer(root.text or b""):
        start, end = (root.start_byte + at for at in match.span())
        name = root.descendant_for_byte_range(start, end)
        if name is None or name.text != b"require":
            continue
        scope = _declared_by(name)
        # A function declaration names itself outside its own body.
        if scope is not None and scope.type == "function_declaration":
            scope = scope.parent
        while scope is not None and scope.type not in _SCOPE_TYPES:
            scope = scope.parent
        if scope is not None:
            scopes.append((scope.start_byte, scope.end_byte))
    return scopes


def _declared_by(name: Node) -> Node | None:
    """The declaration here that gives *name*, ``None`` when it is only used."""
    node, owner = name, name.parent
    while owner is not None and owner.type in _PATTERN_TYPES:
        if owner.child_by_field_name("right") == node:
            return None
        node, owner = owner, owner.parent
    if owner is None:
        return None
    if owner.type == "formal_parameters":
        # ``(require = custom) => ..`` chooses its own, a plain parameter is given one.
        return owner if node.type == "assignment_pattern" else None
    if owner.type == "import_clause":
        return owner
    given = (owner.child_by_field_name(field) for field in _NAME_FIELDS.get(owner.type, ()))
    declares = next((c for c in given if c is not None), None) == node and not _is_nodes(owner)
    return owner if declares else None


def _is_nodes(declaration: Node) -> bool:
    value = declaration.child_by_field_name("value")
    if value is None:
        holder = declaration.parent and declaration.parent.parent
        return declaration.type == "required_parameter" or (
            holder is not None and holder.type == "ambient_declaration"
        )
    return _NODE_REQUIRE.fullmatch(value.text or b"") is not None
