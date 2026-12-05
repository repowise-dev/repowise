"""Parse repo-owned Python source without leaking its warnings to the console.

An invalid escape sequence is a SyntaxWarning from Python 3.12 and a
DeprecationWarning before it, so both are silenced.
"""

from __future__ import annotations

import ast
import symtable
import warnings
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path


def parse_python(source: str | bytes, **kwargs: Any) -> ast.Module:
    """``ast.parse`` that stays quiet about warnings in the analysed repo's own code."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        warnings.simplefilter("ignore", DeprecationWarning)
        return ast.parse(source, **kwargs)


def symtable_python(source: str) -> symtable.SymbolTable:
    """Module symbol table of *source*, quiet like ``parse_python``."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        warnings.simplefilter("ignore", DeprecationWarning)
        return symtable.symtable(source, "<module>", "exec")


def dunder_all(path: Path) -> frozenset[str] | None:
    """The string literals a module's ``__all__`` lists; None when it has none.

    Only plain string literals count; a computed ``__all__`` is refused
    whole rather than half-read, per the same rule the signature mapper follows.
    """
    try:
        tree = parse_python(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError, ValueError):
        return None
    names: set[str] | None = None
    for node in tree.body:
        if not isinstance(node, ast.Assign) or not any(
            isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets
        ):
            continue
        if not isinstance(node.value, ast.List | ast.Tuple):
            continue
        names = (names or set()) | {
            el.value
            for el in node.value.elts
            if isinstance(el, ast.Constant) and isinstance(el.value, str)
        }
    return None if names is None else frozenset(names)
