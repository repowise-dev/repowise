"""What Swift sees of the other languages in its build: the functions of C, the classes of
Objective-C and what a Kotlin framework declares.

They enter the index by name alone: nothing is known of what they take or give, so they
answer a call only where no Swift declaration does. Which file sees which module of them
is for who builds the engine to say.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from pathlib import PurePosixPath

from ....models import Symbol
from ....parser.flow.swift import FILE
from ....symbol_identity import file_of_symbol
from ...facts import REST, Header, Member, Param, TypeDecl

#: What the paths of their modules start with. A module is one file to the index: one class
#: can be declared in one file and written in another.
FOREIGN = "?foreign"
_FUNCTIONS_ONLY = frozenset({"c", "cpp"})
C_LANGUAGES = _FUNCTIONS_ONLY | {"objectivec"}
FOREIGN_LANGUAGES = C_LANGUAGES | {"kotlin"}

_TYPES = frozenset({"class", "struct", "interface", "enum"})
_MEMBERS = {"method": "function", "function": "function", "property": "property", "variable": "property"}
_ANY = (Param("arguments", None, REST),)


def foreign_header(symbols: Iterable[Symbol], called: Collection[str]) -> Header:
    """The types among *symbols*, and the functions of a name in *called*."""
    types: dict[str, list[Symbol]] = {}
    members: dict[str, dict[str, list[Symbol]]] = {}
    free: dict[str, list[Symbol]] = {}
    for symbol in symbols:
        if symbol.visibility == "private" and not _in_header(symbol):
            continue
        # The members of a category are those of its class.
        owner = symbol.parent_name.partition("(")[0] if symbol.parent_name else None
        plain = symbol.language in _FUNCTIONS_ONLY
        # ``fetch:then:`` is ``fetch(_:then:)`` in Swift.
        name = symbol.name.partition(":")[0]
        if owner is None and symbol.kind == "function":
            if symbol.language == "kotlin":
                # What a file declares outside any class is in one named after it.
                around = f"{PurePosixPath(file_of_symbol(symbol.id)).stem}Kt"
                around = around[:1].upper() + around[1:]
                types.setdefault(around, [])
                members.setdefault(around, {}).setdefault(name, []).append(symbol)
            elif name in called:
                free.setdefault(name, []).append(symbol)
        elif plain:
            continue
        elif owner is None and symbol.kind in _TYPES and "(" not in name:
            types.setdefault(name, []).append(symbol)
        elif owner is not None and symbol.kind in _MEMBERS:
            members.setdefault(owner, {}).setdefault(name, []).append(symbol)
    made = [TypeDecl(FILE, "package", members=_members(free))]
    for name, found in types.items():
        held = _members(members.get(name, {}))
        made.append(TypeDecl(name, "class", members=held, symbol_id=_written(found)[0].id if found else None))
    return Header(tuple(made))


def _written(found: list[Symbol]) -> list[Symbol]:
    """Those of *found* that are more than a line in a header, where there are any."""
    return [s for s in found if not (s.is_declaration or _in_header(s))] or found


def _in_header(symbol: Symbol) -> bool:
    return file_of_symbol(symbol.id).endswith(".h")


def _members(named: dict[str, list[Symbol]]) -> tuple[Member, ...]:
    return tuple(
        Member(name, kind, _ANY if kind == "function" else (), symbol_id=symbol.id)
        for name, found in named.items()
        for symbol in _written(found)
        for kind in (_MEMBERS[symbol.kind],)
    )
