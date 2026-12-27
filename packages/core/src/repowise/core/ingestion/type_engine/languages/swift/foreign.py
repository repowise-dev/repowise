"""What Swift sees of the other languages in its build: the functions of C, the classes of
Objective-C and what a Kotlin framework declares.

They enter the index by name alone: nothing is known of what they take or give, so they
answer a call only where no Swift declaration does.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable

from ....models import Symbol
from ....parser.flow.swift import FILE
from ....symbol_identity import file_of_symbol
from ...facts import REST, Header, Member, Param, TypeDecl

#: The path of all of them: one class can be declared in one file and written in another.
FOREIGN = "?foreign"
FUNCTIONS_ONLY = frozenset({"c", "cpp"})
FOREIGN_LANGUAGES = FUNCTIONS_ONLY | {"objectivec", "kotlin"}

_TYPES = frozenset({"class", "struct", "interface", "enum"})
_MEMBERS = {"method": "function", "function": "function", "property": "property", "variable": "property"}
_ANY = (Param("arguments", None, REST),)


def foreign_header(symbols: Iterable[Symbol], called: Collection[str]) -> Header:
    """The types among *symbols*, and the functions of a name in *called*."""
    types: dict[str, list[Symbol]] = {}
    members: dict[str, dict[str, list[Symbol]]] = {}
    free: dict[str, list[Symbol]] = {}
    for symbol in symbols:
        if symbol.visibility == "private":
            continue
        owner, plain = symbol.parent_name, symbol.language in FUNCTIONS_ONLY
        # ``fetch:then:`` is ``fetch(_:then:)`` in Swift.
        name = symbol.name.partition(":")[0]
        if owner is None and symbol.kind == "function":
            if name in called:
                free.setdefault(name, []).append(symbol)
        elif plain:
            continue
        elif owner is None and symbol.kind in _TYPES:
            types.setdefault(name, []).append(symbol)
        elif owner is not None and symbol.kind in _MEMBERS:
            members.setdefault(owner, {}).setdefault(name, []).append(symbol)
    made = [TypeDecl(FILE, "package", members=_members(free))]
    for name, found in types.items():
        held = _members(members.get(name, {}))
        made.append(TypeDecl(name, "class", members=held, symbol_id=_written(found)[0].id))
    return Header(tuple(made))


def _written(found: list[Symbol]) -> list[Symbol]:
    """Those of *found* that are more than a line in a header, where there are any."""
    return [s for s in found if not (s.is_declaration or file_of_symbol(s.id).endswith(".h"))] or found


def _members(named: dict[str, list[Symbol]]) -> tuple[Member, ...]:
    return tuple(
        Member(name, kind, _ANY if kind == "function" else (), symbol_id=symbol.id)
        for name, found in named.items()
        for symbol in _written(found)
        for kind in (_MEMBERS[symbol.kind],)
    )
