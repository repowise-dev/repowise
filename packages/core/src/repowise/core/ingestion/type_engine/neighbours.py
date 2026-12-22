"""Declarations of a language that stores no facts, made from its graph symbols.

An engine's language can call into another one (C# into VB.NET). What is declared there
enters the index by name alone: no parameter, result or base is known, so a call links
to a member only where one can be meant.
"""

from __future__ import annotations

from collections.abc import Iterable

from ..models import Symbol
from .facts import UNREAD, Header, Member, Param, TypeDecl

#: The modifier of a type made here.
NEIGHBOUR = "neighbour"

_TYPES = frozenset({"class", "struct", "interface", "enum", "trait"})
_MEMBERS = {"method": "method", "function": "method", "property": "property", "variable": "field"}
#: Takes any arguments.
_ANY = (Param("arguments", None, "params"),)


def neighbour_header(symbols: Iterable[Symbol], derived: frozenset[str]) -> Header:
    """The types among *symbols*, one file's, and what they declare. *derived* names
    those that have a base."""
    made: list[TypeDecl] = []
    members: list[list[Member]] = []
    around: list[tuple[int, Symbol]] = []
    space = ""
    for symbol in sorted(symbols, key=lambda s: (s.start_line, -s.end_line)):
        around = [(i, s) for i, s in around if s.end_line >= symbol.end_line]
        outer = around[-1][0] if around else None
        if symbol.kind == "module":
            space = symbol.name
        elif symbol.kind in _TYPES:
            bases = (UNREAD,) if symbol.name in derived else ()
            around.append((len(made), symbol))
            made.append(
                TypeDecl(
                    symbol.name,
                    symbol.kind,
                    space,
                    outer=outer,
                    bases=bases,
                    mods=(NEIGHBOUR,),
                    symbol_id=symbol.id,
                    line=symbol.start_line,
                )
            )
            members.append([])
        elif outer is not None and symbol.kind in _MEMBERS:
            kind = _MEMBERS[symbol.kind]
            static = ("static",) if {"static", "shared"} & set(symbol.modifiers) else ()
            params = _ANY if kind == "method" else ()
            members[outer].append(
                Member(symbol.name, kind, params, mods=static, symbol_id=symbol.id)
            )
    return Header(tuple(t._replace(members=tuple(m)) for t, m in zip(made, members, strict=True)))
