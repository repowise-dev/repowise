"""C++ functions of a namespace whose body is written outside of it.

``int a::f() { }`` reads as a member of a type ``a``: only the file that declares ``f``
says that ``a`` is a namespace. Paired by parent and name alone, the prototype and its body
would be two functions.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from .models import Symbol
from .type_engine.facts import unpack_header

#: ``(file, id it is indexed under, symbol)`` of a definition.
Row = tuple[str, str, Symbol]
_CALLABLE = frozenset({"function", "method"})


def declared_keys(symbol: Symbol) -> tuple[tuple[str | None, str], ...]:
    """The ``(parent, name)`` that a declaration of the body *symbol* can have."""
    key = (symbol.parent_name, symbol.name)
    if symbol.parent_name is None or symbol.language != "cpp" or symbol.kind not in _CALLABLE:
        return (key,)
    return key, (None, symbol.name)


class NamespaceBodies:
    """Finds the bodies written outside for the functions that a namespace declares."""

    def __init__(
        self,
        definitions: Mapping[tuple[str | None, str], Iterable[Row]],
        parsed_files: Mapping[str, Any],
        is_type: Callable[[str], bool],
    ) -> None:
        self._written: dict[str, list[Row]] = defaultdict(list)
        for (parent, name), rows in definitions.items():
            if parent is not None:
                self._written[name] += [r for r in rows if len(declared_keys(r[2])) > 1]
        self._parsed_files = parsed_files
        self._is_type = is_type
        self._spaces: dict[str, dict[str, str]] = {}

    def of(self, path: str, declared: Symbol) -> list[Row]:
        """The bodies that ``declared``, a prototype in *path*, may have outside its namespace."""
        if declared.parent_name is not None or declared.language != "cpp":
            return []
        rows = self._written.get(declared.name)
        if not rows:
            return []
        space = self._space_of(path, declared)
        if not space or self._is_type(space):
            return []
        return [row for row in rows if row[2].parent_name == space]

    def _space_of(self, path: str, declared: Symbol) -> str:
        """The innermost namespace around *declared*, empty for the global one."""
        spaces = self._spaces.get(path)
        if spaces is None:
            flow = self._parsed_files[path].flow
            types = unpack_header(flow).types if flow is not None else ()
            spaces = self._spaces[path] = {
                m.symbol_id: t.name.rpartition("::")[2]
                for t in types
                if t.kind == "namespace"
                for m in t.members
                if m.symbol_id is not None
            }
        return spaces.get(declared.id, "")
