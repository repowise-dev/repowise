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
    around = [t for t in types if _holds(t, member)]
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


class _Owners:
    """The type, namespace or module that declares each symbol of one file.

    The id does not say it: a type's holds the scope around the type, a member's
    only the type.
    """

    def __init__(self, symbols: Iterable[Symbol]) -> None:
        self._symbols = list(symbols)
        self._ids = {s.id for s in self._symbols}
        self._types: dict[str, list[Symbol]] = defaultdict(list)
        #: Rust ``impl`` blocks and Swift extensions: they stand for a type of another file.
        self._blocks: dict[str, list[Symbol]] = defaultdict(list)
        for symbol in self._symbols:
            if symbol.kind in _SCOPE_KINDS and not is_type_forward_declaration(vars(symbol)):
                named = self._blocks if symbol.kind == "impl" else self._types
                named[_own_segment(symbol)].append(symbol)

    def by_id(self) -> dict[str, str]:
        """``{symbol id: owner id}``. A declaration inside the type decides over a body
        outside it that shares its id, and an id that two types declare has no owner."""
        inside: dict[str, set[str]] = defaultdict(set)
        outside: dict[str, set[str]] = defaultdict(set)
        for symbol in self._symbols:
            if not symbol.parent_name:
                continue
            around = self._around(symbol)
            block = next(iter(_innermost(self._blocks.get(symbol.parent_name, ()), symbol)), None)
            # A Rust module may bear the name of the type an ``impl`` in it is for.
            if around and (block is None or not _holds(around[0], block)):
                inside[symbol.id].update(t.id for t in around)
            elif (written := self._written_for(symbol, block)) is not None:
                outside[symbol.id].add(written)
        return {
            member: next(iter(owners))
            for member, owners in {**outside, **inside}.items()
            if len(owners) == 1 and member not in owners
        }

    def _around(self, symbol: Symbol) -> list[Symbol]:
        """The innermost type of the parent's name whose lines hold *symbol*."""
        return _innermost(self._types.get(symbol.parent_name or "", ()), symbol)

    def _written_for(self, symbol: Symbol, block: Symbol | None) -> str | None:
        """The owner of a member no type of its parent's name is around: by name.

        A C++ body, a Go method and an ``impl`` name a type declared elsewhere in the file.
        """
        parent = symbol.parent_name or ""
        written = make_symbol_id(file_of_symbol(symbol.id), parent)
        # A path names a class in a function, a written ``A::B``, or an anonymous class,
        # which is no symbol: its members are not those of the class around it.
        if SYMBOL_SEP in parent:
            return next((i for i in (outer_scope(symbol.id), written) if i in self._ids), None)
        types = self._types.get(parent, [])
        if block is not None:
            return self._written_in_block(symbol, block, types, written)
        if visible := self._visible(types, symbol):
            return next(iter(visible)) if len(visible) == 1 else None
        # What holds a method need not be a type: a JavaScript object, a script.
        return written if written in self._ids else None

    def _written_in_block(
        self, symbol: Symbol, block: Symbol, types: list[Symbol], written: str
    ) -> str | None:
        """The owner of *symbol*, a member of the ``impl`` or extension *block*.

        A block has the id of the type it stands beside. Another one is for the type of
        the plain id, which heritage is drawn from as well, or for one of another file.
        """
        modules = {t.id for t in types if t.kind == "module"}
        types = [t for t in types if t.kind != "module"]
        if any(t.id == block.id for t in types):
            return block.id
        if written in self._ids and written not in modules:
            return written
        visible = self._visible(types, symbol) or {block.id}
        return next(iter(visible)) if len(visible) == 1 else None

    def _visible(self, types: Iterable[Symbol], symbol: Symbol) -> set[str]:
        """The ids of those *types* in the innermost scope that holds both them and *symbol*."""
        visible: dict[tuple[int, int], set[str]] = defaultdict(set)
        for one in types:
            scope = self._around(one)
            if not one.parent_name:
                visible[0, 0].add(one.id)
            elif scope and _holds(scope[0], symbol):
                visible[scope[0].start_line, -scope[0].end_line].add(one.id)
        return visible[max(visible)] if visible else set()


def _holds(scope: Symbol, symbol: Symbol) -> bool:
    return scope.start_line <= symbol.start_line and symbol.end_line <= scope.end_line


def _innermost(types: Iterable[Symbol], symbol: Symbol) -> list[Symbol]:
    """The innermost of *types* around *symbol*: several where one line holds them all."""
    # A C++ template and the class it declares are two symbols of one id.
    around = [
        t
        for t in types
        if _holds(t, symbol)
        and t is not symbol
        and (t.id != symbol.id or t.end_line != symbol.end_line)
    ]

    # Of a namespace and its namesake type on the same lines, the type is the inner one.
    def depth(one: Symbol) -> tuple[int, int, bool]:
        return one.start_line, -one.end_line, one.kind != "module"

    deepest = max(map(depth, around), default=None)
    return [t for t in around if depth(t) == deepest]


def owners_by_id(symbols: Iterable[Symbol]) -> dict[str, str]:
    """``{symbol id: id of what declares it}`` for the symbols of one file.

    Left out: what stands at the top level, has no owner in the file, or could have two.
    """
    return _Owners(symbols).by_id()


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
    "owners_by_id",
    "owning_type_id",
    "split_nested_namesakes",
    "types_of_shared_names",
]
