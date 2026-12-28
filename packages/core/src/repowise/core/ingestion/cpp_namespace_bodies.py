"""C++ functions of a namespace whose body is written outside of it.

``int a::f() { }`` reads as a member of a type ``a``: only the file that declares ``f``
says that ``a`` is a namespace. Paired by parent and name alone, the prototype and its body
would be two functions.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any, NamedTuple

from .models import Symbol
from .type_engine.facts import TRef, TypeDecl, unpack_header

#: ``(file, id it is indexed under, symbol)`` of a definition.
Row = tuple[str, str, Symbol]
_CALLABLE = frozenset({"function", "method"})


def declared_keys(symbol: Symbol) -> tuple[tuple[str | None, str], ...]:
    """The ``(parent, name)`` that a declaration of the body *symbol* can have."""
    key = (symbol.parent_name, symbol.name)
    if symbol.parent_name is None or symbol.language != "cpp" or symbol.kind not in _CALLABLE:
        return (key,)
    return key, (None, symbol.name)


class _Scope(NamedTuple):
    """Where a function is written."""

    #: The full name of the namespace around it, empty for the global one.
    space: str = ""
    #: The namespaces that the name in front of its own, as in ``int a::f() { }``, can mean.
    named: frozenset[str] = frozenset()

    def defines_in(self, space: str) -> bool:
        """Whether a body here may be of a function of the namespace *space*. C++ allows it
        only in one that encloses *space*."""
        return space in self.named and (not self.space or f"{space}::".startswith(f"{self.space}::"))


_GLOBAL = _Scope()


class NamespaceBodies:
    """Finds the bodies written outside for the functions that a namespace declares."""

    def __init__(
        self,
        definitions: Mapping[tuple[str | None, str], Iterable[Row]],
        parsed_files: Mapping[str, Any],
        includes: Callable[[str, str], bool],
    ) -> None:
        self._written: dict[str, list[Row]] = defaultdict(list)
        for (parent, name), rows in definitions.items():
            if parent is not None:
                self._written[name] += [r for r in rows if len(declared_keys(r[2])) > 1]
        self._parsed_files = parsed_files
        self._includes = includes
        self._scopes: dict[str, dict[str, _Scope]] = {}

    def of(self, path: str, declared: Symbol) -> list[Row]:
        """The bodies that ``declared``, a prototype in *path*, may have outside its namespace.

        The file of a body has to see the prototype: a name alone is no proof, however few
        others have it."""
        if declared.parent_name is not None or declared.language != "cpp":
            return []
        rows = self._written.get(declared.name)
        space = self._scope_of(path, declared.id).space if rows else ""
        return [row for row in rows or () if space and self._defines(row, space, path)]

    def _defines(self, row: Row, space: str, path: str) -> bool:
        """Whether *row* can be the body of a function of *space* that *path* declares."""
        file, _, body = row
        if not self._scope_of(file, body.id).defines_in(space):
            return False
        return file == path or self._includes(file, path)

    def _scope_of(self, path: str, symbol_id: str) -> _Scope:
        scopes = self._scopes.get(path)
        if scopes is None:
            flow = self._parsed_files[path].flow
            types = unpack_header(flow).types if flow is not None else ()
            brought = _brought(types)
            scopes = self._scopes[path] = {}
            for t, m in _written_in_spaces(types):
                scope = _scope(t, m.line, brought)
                # Two namespaces of a file can declare functions that share an id.
                known = scopes.setdefault(m.symbol_id, scope)
                scopes[m.symbol_id] = scope if known == scope else _GLOBAL
        return scopes.get(symbol_id, _GLOBAL)


def _written_in_spaces(types: Iterable[TypeDecl]) -> Iterator[tuple[TypeDecl, Any]]:
    """The symbols of namespaces and of what is defined outside its scope."""
    for t in types:
        if t.kind in ("namespace", "impl"):
            yield from ((t, m) for m in t.members if m.symbol_id is not None)


def _brought(types: Iterable[TypeDecl]) -> dict[str, list[tuple[int, str, str]]]:
    """``{namespace: [(line, alias, what it names)]}`` for the ``namespace x = a::b;`` in each,
    with an empty alias for a ``using namespace a::b;``."""
    return {
        _path(t.name): [
            (m.line, "" if m.kind == "using" else m.name, written)
            for m in t.members
            if (m.kind == "alias" or (m.kind == "using" and m.name == "*"))
            and (written := _written(m.ret))
        ]
        for t in types
        if t.kind == "namespace"
    }


def _scope(t: TypeDecl, line: int, brought: Mapping[str, list[tuple[int, str, str]]]) -> _Scope:
    """Where a member of *t* at *line* is written: what is brought in behind it does not count."""
    if t.kind == "namespace":
        return _Scope(_path(t.name))
    space, written = _path(t.space), _written(t.target)
    if not written:
        return _Scope(space)
    named = {
        _joined(place, name)
        for outer in _enclosing(space)
        for name in _meant(written, [b[1:] for b in brought.get(outer, ()) if b[0] <= line])
        for place in _enclosing(outer)
    }
    return _Scope(space, frozenset(named))


def _meant(written: str, brought: Iterable[tuple[str, str]]) -> Iterator[str]:
    """What *written* can stand for beside what a namespace has *brought* in."""
    yield written
    first, _, rest = written.partition("::")
    for alias, target in brought:
        if not alias:
            yield _joined(target, written)
        elif alias == first:
            yield _joined(target, rest)


def _path(space: str) -> str:
    return "" if space == "::" else space


def _joined(*parts: str) -> str:
    return "::".join(filter(None, parts))


def _enclosing(space: str) -> list[str]:
    """*space* and the namespaces around it, the global one last."""
    parts = space.split("::") if space else []
    return ["::".join(parts[:count]) for count in range(len(parts), -1, -1)]


def _written(ref: TRef) -> str:
    """The name *ref* writes, empty for one of a template, which is a class."""
    names: list[str] = []
    while ref is not None and ref[0] == "n" and ref[2] is None:
        names.append(ref[1])
        ref = ref[3]
    return "::".join(reversed(names)) if ref is None or ref[0] == "root" else ""
