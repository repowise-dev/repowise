"""Declarations of a language that stores no facts, made from its graph symbols.

An engine's language can call into another one (C# into VB.NET or F#). What is declared
there enters the index by name alone: no parameter, result or base is known, so a call
links to a member only where one can be meant.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import NamedTuple

from ..models import Symbol
from .facts import REST, UNREAD, Header, Member, Param, TypeDecl

#: The modifier of a type made here.
NEIGHBOUR = "neighbour"
#: The modifier of a member nobody knows to be static or not.
EITHER = "either"

_TYPES = frozenset({"class", "struct", "interface", "enum", "trait"})
_MEMBERS = {"method": "method", "function": "method", "property": "property", "variable": "field"}
#: Takes any arguments.
_ANY = (Param("arguments", None, REST),)


class _Around(NamedTuple):
    """A declaration that holds others."""

    end: int
    #: The namespace inside it.
    space: str
    #: Its place among the types, None for a namespace.
    type: int | None
    is_module: bool


def neighbour_header(
    symbols: Iterable[Symbol],
    derived: frozenset[str],
    is_namespace: Callable[[Symbol], bool],
    is_module: Callable[[Symbol], bool],
    *,
    marks_static: bool,
) -> Header:
    """The types among *symbols*, one file's, and what they declare. *derived* names those
    that have a base. *is_module*: a type whose members are all static.
    *marks_static*: a method without a modifier is known to be an instance's."""
    made: list[TypeDecl] = []
    members: list[list[Member]] = []
    around = [_Around(1 << 60, "", None, False)]
    for symbol in sorted(symbols, key=lambda s: (s.start_line, -s.end_line)):
        while around[-1].end < symbol.end_line:
            around.pop()
        _, space, outer, in_module = around[-1]
        if symbol.kind == "module" and is_namespace(symbol):
            inside = f"{space}.{symbol.name}" if space else symbol.name
            around.append(_Around(symbol.end_line, inside, None, False))
        elif symbol.kind in _TYPES or symbol.kind == "module":
            # The first module of a file may be written with its namespace.
            before, _, name = symbol.name.rpartition(".")
            space = ".".join(filter(None, (space, before)))
            around.append(_Around(symbol.end_line, space, len(made), is_module(symbol)))
            made.append(
                TypeDecl(
                    name,
                    "class" if symbol.kind == "module" else symbol.kind,
                    space,
                    outer=outer,
                    bases=(UNREAD,) if symbol.name in derived else (),
                    mods=(NEIGHBOUR,),
                    symbol_id=symbol.id,
                    line=symbol.start_line,
                )
            )
            members.append([])
        elif outer is not None and symbol.kind in _MEMBERS:
            kind = _MEMBERS[symbol.kind]
            static = in_module or bool({"static", "shared"} & {m.lower() for m in symbol.modifiers})
            mods = ("static",) if static else () if marks_static else (EITHER,)
            params = _ANY if kind == "method" else ()
            members[outer].append(Member(symbol.name, kind, params, mods=mods, symbol_id=symbol.id))
    return Header(tuple(t._replace(members=tuple(m)) for t, m in zip(made, members, strict=True)))
