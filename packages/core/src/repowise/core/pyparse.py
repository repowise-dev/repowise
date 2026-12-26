"""Parse repo-owned Python source without leaking its warnings to the console.

An invalid escape sequence is a SyntaxWarning from Python 3.12 and a
DeprecationWarning before it, so both are silenced.
"""

from __future__ import annotations

import ast
import symtable
import warnings
from functools import cache
from typing import Any

#: What the parser raises beside ``SyntaxError``: an expression nested or chained
#: too deep, and text it cannot encode.
_UNREADABLE = (ValueError, RecursionError, MemoryError)


def parse_python(source: str | bytes, **kwargs: Any) -> ast.Module:
    """``ast.parse`` that stays quiet about warnings in the analysed repo's own code.

    Source it cannot parse raises ``SyntaxError``, whatever the reason.
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        warnings.simplefilter("ignore", DeprecationWarning)
        try:
            return ast.parse(source, **kwargs)
        except _UNREADABLE as exc:
            raise SyntaxError(str(exc) or type(exc).__name__) from exc


#: Fields that hold no node, or only a mark without a place (``ctx``, an operator).
_LEAF_FIELDS = frozenset(
    {"ctx", "op", "ops", "id", "attr", "module", "level", "asname", "conversion", "kind"}
    | {"lineno", "simple", "is_async", "type_comment"}
)


@cache
def _node_fields(kind: type[ast.AST]) -> tuple[str, ...]:
    return tuple(name for name in kind._fields if name not in _LEAF_FIELDS)


def child_nodes(node: ast.AST) -> list[ast.AST]:
    """``ast.iter_child_nodes`` in its order, without ``ctx`` and operator marks:
    a large part of a tree, and no reader of names and calls asks for them."""
    out: list[ast.AST] = []
    for name in _node_fields(type(node)):
        value = getattr(node, name, None)
        if isinstance(value, ast.AST):
            out.append(value)
        elif type(value) is list:
            out += [item for item in value if isinstance(item, ast.AST)]
    return out


def symtable_python(source: str) -> symtable.SymbolTable:
    """Module symbol table of *source*, quiet like ``parse_python``."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        warnings.simplefilter("ignore", DeprecationWarning)
        try:
            return symtable.symtable(source, "<module>", "exec")
        except _UNREADABLE as exc:
            raise SyntaxError(str(exc) or type(exc).__name__) from exc
