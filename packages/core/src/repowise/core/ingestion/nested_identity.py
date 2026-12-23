"""Ids of members whose classes share a name in one file.

A member's id holds only the class right around it, ``F.cs::Destination::Name``,
so two test classes that each nest a ``Destination`` would share one symbol.
Members of different classes that collide take the id of the class declaring
them instead, ``F.cs::WhenMapping::Destination::Name``, and a class whose own id
collides goes one class further out. A symbol that collides with nothing keeps
its id. So do ``name``, ``parent_name`` and ``qualified_name`` of all of them.

A colliding pair stays one symbol when the class of either is unknown: the body
``void A::Inner::f() {}`` names only ``Inner``, and splitting the declarations
would cut it from its own. Ceilings: C++ namespaces are in no id, and two
classes written on one line are not told apart.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence

from ..ids import SYMBOL_SEP
from .models import Symbol
from .symbol_identity import (
    file_of_symbol,
    is_type_forward_declaration,
    local_symbol_id,
    make_symbol_id,
    outer_scope,
    split_symbol_id,
)

#: Kinds whose body gives its members their first id segment.
_SCOPE_KINDS = frozenset({"class", "interface", "struct", "enum", "trait", "impl", "module"})


def declaring_type(member: Symbol, types: Sequence[Symbol]) -> Symbol | None:
    """Which of *types*, those named as *member*'s class, declares it.

    The innermost whose lines hold it, or the only one there is.
    """
    around = [
        t for t in types if t.start_line <= member.start_line and member.end_line <= t.end_line
    ]
    if around:
        return max(around, key=lambda t: (t.start_line, -t.end_line))
    return types[0] if len({t.id for t in types}) == 1 else None


def _own_segment(type_symbol: Symbol) -> str:
    return split_symbol_id(type_symbol.id)[0].rpartition(SYMBOL_SEP)[2]


def _class_segment(symbol: Symbol) -> str:
    """The id segment of the class around *symbol*; an anonymous class adds more after it."""
    return (symbol.parent_name or "").partition(SYMBOL_SEP)[0]


class _Scopes:
    """The class around each symbol of one file, by lines."""

    def __init__(self, symbols: Iterable[Symbol]) -> None:
        self._types: dict[str, list[Symbol]] = defaultdict(list)
        for symbol in symbols:
            if symbol.kind in _SCOPE_KINDS and not is_type_forward_declaration(vars(symbol)):
                self._types[_own_segment(symbol)].append(symbol)

    def shared(self, segment: str) -> bool:
        return len({t.id for t in self._types.get(segment, ())}) > 1

    def owner(self, symbol: Symbol) -> Symbol | None:
        # A C++ template and the class it declares are two symbols of one id.
        types = [
            t
            for t in self._types.get(_class_segment(symbol), ())
            if t is not symbol and (t.id != symbol.id or t.end_line != symbol.end_line)
        ]
        return declaring_type(symbol, types)


class _Namesakes:
    """Decides, from the ids as parsed, which symbols of one file take a longer one."""

    def __init__(self, symbols: list[Symbol]) -> None:
        self._scopes = _Scopes(symbols)
        self._short = {id(s): s.id for s in symbols}
        self._paths: dict[int, str | None] = {}
        groups: dict[str, list[Symbol]] = defaultdict(list)
        for symbol in symbols:
            if symbol.parent_name:
                groups[split_symbol_id(symbol.id)[0]].append(symbol)
        self._split: set[int] = set()
        for members in groups.values():
            paths = {self._path(s) for s in members} if len(members) > 1 else set()
            if len(paths) > 1 and None not in paths:
                self._split.update(map(id, members))

    def _below_class(self, symbol: Symbol) -> str:
        """What *symbol*'s id holds after its class: ``::Name``."""
        short = self._short[id(symbol)]
        return short[len(make_symbol_id(file_of_symbol(short), _class_segment(symbol))) :]

    def _path(self, symbol: Symbol) -> str | None:
        """*symbol* under every class around it, or None when its class is not known."""
        if id(symbol) not in self._paths:
            owner = self._scopes.owner(symbol)
            path = None
            if owner is not None:
                around = self._path(owner) or split_symbol_id(self._short[id(owner)])[0]
                path = around + split_symbol_id(self._below_class(symbol))[0]
            self._paths[id(symbol)] = path
        return self._paths[id(symbol)]

    def settled_id(self, symbol: Symbol) -> str:
        if id(symbol) not in self._split:
            return self._short[id(symbol)]
        owner = self._scopes.owner(symbol)
        assert owner is not None  # a group with an unknown class is never split
        return self.settled_id(owner) + self._below_class(symbol)


def split_nested_namesakes(symbols: list[Symbol]) -> None:
    """Give members of different classes that share an id the id of their class, in place."""
    if len({split_symbol_id(s.id)[0] for s in symbols}) == len(symbols):
        return
    namesakes = _Namesakes(symbols)
    settled = [namesakes.settled_id(s) for s in symbols]
    renamed = [
        (symbol, symbol.id) for symbol, new in zip(symbols, settled, strict=True) if new != symbol.id
    ]
    for symbol, new in zip(symbols, settled, strict=True):
        symbol.id = new
    # A method's anonymous classes and local definitions are named under it.
    nested = [s for s in symbols if SYMBOL_SEP in (s.parent_name or "")]
    for host, old in renamed if nested else ():
        if host.kind not in _SCOPE_KINDS:
            move_held(host, old, nested)


def move_held(host: Symbol, old_id: str, symbols: Iterable[Symbol]) -> list[Symbol]:
    """Re-home what *host* holds from its *old_id* to its id, and return it."""
    prefix = old_id + SYMBOL_SEP
    held = [
        s
        for s in symbols
        if s.id.startswith(prefix) and host.start_line <= s.start_line <= host.end_line
    ]
    for symbol in held:
        symbol.id = host.id + symbol.id[len(old_id) :]
    return held


def members_of_shared_names(symbols: Iterable[Symbol]) -> tuple[tuple[str, str | None], ...]:
    """``(id, declaring type)``, in source order, for what types that share a name declare.

    Empty in the usual file, whose ids already say it: a member that collides
    with nothing keeps the short id, so moving it between two ``Builder``
    classes changes its owner and not its id. A type's own owner is None.
    """
    symbols = list(symbols)
    scopes = _Scopes(symbols)
    out: list[tuple[str, str | None]] = []
    for symbol in sorted(symbols, key=lambda s: (s.start_line, s.end_line, s.id)):
        if symbol.kind in _SCOPE_KINDS and scopes.shared(_own_segment(symbol)):
            out.append((symbol.id, None))
        elif scopes.shared(_class_segment(symbol)):
            owner = scopes.owner(symbol)
            out.append((symbol.id, owner.id if owner is not None else None))
    return tuple(out)


def types_of_shared_names(symbols: Iterable[Symbol]) -> dict[str, str | None]:
    """``{type id: id of the type around it}`` for the file's types that share a name.

    None at the top level, and for a class local to a method, which its class does not hold.
    """
    symbols = list(symbols)
    scopes = _Scopes(symbols)
    out: dict[str, str | None] = {}
    for symbol in symbols:
        if symbol.kind in _SCOPE_KINDS and scopes.shared(_own_segment(symbol)):
            local = SYMBOL_SEP in (symbol.parent_name or "")
            owner = None if local else scopes.owner(symbol)
            out[symbol.id] = owner.id if owner is not None else None
    return out


def declaring_types(symbols: Iterable[Symbol]) -> dict[str, str]:
    """``{member id: type id}`` for the members :func:`members_of_shared_names` places.

    A C++ body outside its class is of unknown owner and shares the id of its
    declaration, which names it. An id that two classes declare has none.
    """
    owners: dict[str, set[str]] = defaultdict(set)
    for member, owner in members_of_shared_names(symbols):
        if owner is not None:
            owners[member].add(owner)
    return {member: types.pop() for member, types in owners.items() if len(types) == 1}


def member_scopes(symbols: Iterable[Symbol]) -> dict[str, str]:
    """``{member id: "A::Inner"}``: the scope each member :func:`declaring_types` places is in.

    An anonymous class's own segments follow those of the class around it.
    """
    symbols = list(symbols)
    owners = declaring_types(symbols)
    return {
        s.id: local_symbol_id(owners[s.id]) + (s.parent_name or "")[len(_class_segment(s)) :]
        for s in symbols
        if s.id in owners
    }


def owning_type_id(symbol_id: str, parent_name: str) -> str:
    """The id of the class a member's id and ``parent_name`` give it, whether or not it exists.

    ``f::Outer::Inner::m`` of parent ``Inner`` is under ``f::Outer::Inner``.
    """
    scope = outer_scope(symbol_id)
    if scope.endswith(SYMBOL_SEP + parent_name):
        return scope
    return make_symbol_id(file_of_symbol(symbol_id), parent_name)


__all__ = [
    "declaring_type",
    "declaring_types",
    "member_scopes",
    "members_of_shared_names",
    "move_held",
    "owning_type_id",
    "split_nested_namesakes",
    "types_of_shared_names",
]
