"""Lexical ownership of Python function symbols."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from ..return_types import signature_parameters

if TYPE_CHECKING:
    from collections.abc import Mapping

    from tree_sitter import Node

    from ..models import Symbol


#: The modifier of a class declared in a function body, and of its members.
LOCAL = "local"
#: Where a function inside another is a symbol of kind ``function`` with a parent.
_LOCAL_FUNCTION_LANGUAGES = frozenset({"python", "swift"})
#: Where a symbol can carry :data:`LOCAL`.
_LOCAL_LANGUAGES = _LOCAL_FUNCTION_LANGUAGES | {"typescript", "javascript"}


def lexical_owner(node: Node) -> str | None:
    """The scopes around a definition that sits inside a function, joined by ``::``.

    None outside every function: a member of a class at module level keeps the
    parser's own class-name convention.
    """
    names: list[str] = []
    inside_function = False
    ancestor = node.parent
    while ancestor is not None:
        if ancestor.type in ("class_definition", "function_definition"):
            is_class = ancestor.type == "class_definition"
            inside_function = inside_function or not is_class
            name = ancestor.child_by_field_name("name")
            if name is not None:
                names.append(name.text.decode("utf-8"))
            if is_class and not _in_function(ancestor):
                break
        ancestor = ancestor.parent
    return "::".join(reversed(names)) if inside_function else None


def _in_function(node: Node) -> bool:
    ancestor = node.parent
    while ancestor is not None and ancestor.type != "function_definition":
        ancestor = ancestor.parent
    return ancestor is not None


def is_member(node: Node) -> bool:
    """Whether a definition stands directly in a class body."""
    ancestor = node.parent
    while ancestor is not None and ancestor.type not in ("class_definition", "function_definition"):
        ancestor = ancestor.parent
    return ancestor is not None and ancestor.type == "class_definition"


def is_local_definition(symbol: Symbol) -> bool:
    """Whether only the function around *symbol*, in Python or JavaScript, can name it."""
    return is_local(vars(symbol))


def is_local(symbol: Mapping[str, Any]) -> bool:
    """:func:`is_local_definition` for a symbol's attributes, as a graph node holds them."""
    language = symbol.get("language")
    if language in _LOCAL_LANGUAGES and LOCAL in (symbol.get("modifiers") or ()):
        return True
    return (
        language in _LOCAL_FUNCTION_LANGUAGES
        and symbol.get("kind") == "function"
        and symbol.get("parent_name") is not None
    )


def parameter_names(symbol: Symbol) -> frozenset[str]:
    """The names a Python function's parameters bind."""
    return frozenset(
        re.split(r"[:=]", piece, maxsplit=1)[0].strip().lstrip("*")
        for piece in signature_parameters(symbol.signature or "") or ()
    )


def definition_time_scopes(site: Node) -> set[tuple[int, int]]:
    """Nested functions whose headers contain *site*, rather than their bodies.

    Defaults and annotations execute where the function is defined. AST body
    boundaries, not line comparisons, distinguish a one-line function's
    default argument from its body on the very same line.
    """
    scopes: set[tuple[int, int]] = set()
    child, ancestor = site, site.parent
    while ancestor is not None:
        if (
            ancestor.type == "function_definition"
            and child != ancestor.child_by_field_name("body")
            and _in_function(ancestor)
        ):
            scopes.add((ancestor.start_point[0] + 1, ancestor.end_point[0] + 1))
        child, ancestor = ancestor, ancestor.parent
    return scopes
