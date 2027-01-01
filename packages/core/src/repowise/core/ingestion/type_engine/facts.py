"""What the parser stores per file for the type engine, and how it is packed.

Facts depend on the file's bytes alone: a type stays as written (``TRef``) and an
expression holds no position. A name that is called or constructed holds a site
number, and :attr:`Body.sites` has the positions, so an edit that only moves lines
leaves every other part equal.

A ``TRef``, a type as written::

    ("n", name, args, qualifier)   qualifier: the TRef in front of the dot, or None
    ("opt", TRef)  ("arr", TRef)  ("tup", TRefs, names)  ("fn", params, ret)  ("union", TRefs)
    ("self",)     the enclosing type
    ("this",)     the type of the receiver
    ("wild", TRef, "extends" or "super")   a type argument that is a wildcard of Java
    ("unread",)   written, in a form the lowering does not read (nothing written is None)

An ``Expr`` is a tuple too, its first item the form. A language lowers to the forms
it needs::

    ("lit", TRef) or ("lit", TRef, integer)     ("null",)
    ("name", name, targs, site)                 ("member", expr, name, targs, site)
    ("this",)  ("base",)                        ("type", TRef)
    ("call", callee, args)                      ("index", expr, args)
    ("new", TRef or None, args, init, site)     ("construct", "this" or "base", args, site)
    ("chain", call, ((name, targs, site, args), ...)): each called on what the last one gave
    ("steps", exprs)  ("last",)    a longer chain in parts: each on what the last one gave
    ("await", expr)                             ("choice", test, exprs)
    ("seq", exprs)                              ("typed", exprs, TRef): the value is a TRef
    ("assign", target, value)                   ("binary", op, left, right)
    ("tuple", exprs, names)                     ("array", TRef or None, exprs)
    ("list", ((spread, expr), ...))             ("fields", exprs): an object initializer
    ("lambda", params, body, is block, is async, ends)
    ("cast", TRef, expr)                        ("default", TRef)
    ("typetest", expr, pattern)                 ("switch", expr, ((pattern, guards, body), ...))
    ("bind", name, TRef or None, value)         ("destructure", names, value)
    ("outvar", name, TRef or None)              ("with", expr, fields)
    ("block", statements)                       ("foreach", name or names, TRef, iterable, body)
    ("return", expr)  ("yield", expr)  ("exit", expr)
    ("query", clauses)                          ("localfn", Member, body)

An argument is ``(name, mode, expr)``. A pattern is ``(name, TRef, parts, exprs)``, a
part ``(property or None, pattern)``. *ends* says how a lambda's block ends: "value",
"never" or None. A query clause is ``(keyword, name, TRef, exprs)``.
"""

from __future__ import annotations

import hashlib
import pickle
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from typing import Any, NamedTuple

TRef = tuple[Any, ...] | None
Expr = tuple[Any, ...] | None

UNREAD: TRef = ("unread",)

#: A body larger than this, before packing, is left out of its file's.
MAX_BODY_BYTES = 8 * 1024 * 1024


#: The mode of a last parameter that takes the rest of the arguments one by one.
REST = "rest"


def segments(ref: tuple[Any, ...]) -> list[tuple[Any, ...]]:
    """The names of the ``("n", ..)`` *ref*, the outermost first."""
    held = [ref]
    while (before := held[-1][3]) is not None:
        held.append(before)
    return held[::-1]


class Param(NamedTuple):
    name: str
    type: TRef = None
    #: :data:`REST`, or how it is passed in the language's own word (``ref``, ``this``).
    mode: str | None = None
    default: Expr = None


class Bound(NamedTuple):
    """One constraint on a type parameter, with the associated types it fixes."""

    param: str
    type: TRef
    assoc: tuple[tuple[str, TRef], ...] = ()


class Member(NamedTuple):
    """A function, constructor, field, property or indexer."""

    name: str
    kind: str
    params: tuple[Param, ...] = ()
    tparams: tuple[str, ...] = ()
    bounds: tuple[Bound, ...] = ()
    ret: TRef = None
    mods: tuple[str, ...] = ()
    #: The type an extension is written for.
    receiver: TRef = None
    symbol_id: str | None = None
    line: int = 0
    #: Which of the file's bodies is this member's.
    body: int | None = None
    decorators: tuple[Expr, ...] = ()
    #: What it holds or hands back, for a language that works it out.
    value: Expr = None
    #: The names of the signatures it implements (Python's ``@overload``), in order.
    overloads: tuple[str, ...] = ()


@lru_cache(4096)
def _expression(held: bytes) -> Expr:
    # Packed by :func:`unpack_header` in this process.
    read: Expr = pickle.loads(held)  # repowise-security-ignore: pickle_loads
    return read


class _HeldMember(Member):
    """A :class:`Member` whose value stays packed until somebody reads it: an index has
    one for every name of every file, and most are never asked what they hold. Only to be
    read: two of them with equal values need not be equal, and ``_replace`` packs none."""

    __slots__ = ()

    @property
    def value(self) -> Expr:  # type: ignore[override]
        held: Any = self[_VALUE]
        return _expression(held) if held is not None else None


_VALUE = Member._fields.index("value")


class TypeDecl(NamedTuple):
    """One declaration of a type. A partial type has several."""

    name: str
    kind: str
    #: The namespace or module path it is declared in, "" for none.
    space: str = ""
    tparams: tuple[str, ...] = ()
    #: ``in``, ``out`` or "" for each type parameter.
    variance: tuple[str, ...] = ()
    bounds: tuple[Bound, ...] = ()
    bases: tuple[TRef, ...] = ()
    #: The index of the type it is nested in, in :attr:`Header.types`.
    outer: int | None = None
    members: tuple[Member, ...] = ()
    mods: tuple[str, ...] = ()
    symbol_id: str | None = None
    line: int = 0
    #: What an ``impl`` extends, or an ``alias`` names.
    target: TRef = None
    decorators: tuple[Expr, ...] = ()


_MEMBERS = TypeDecl._fields.index("members")


class Header(NamedTuple):
    """Everything another file can see."""

    types: tuple[TypeDecl, ...] = ()
    #: Members outside any type, a file's own statements among them.
    members: tuple[Member, ...] = ()


#: The start byte of the name at a site, or ``(symbol id, name)`` for a decorator of a
#: symbol, whose place in the file nobody keeps.
SiteKey = int | tuple[str, str]


class Body(NamedTuple):
    root: Expr
    #: The key and the line of each site.
    sites: tuple[tuple[SiteKey, int], ...] = ()


class FlowFacts(NamedTuple):
    header: Header
    bodies: tuple[Body, ...] = ()


def plain(value: Any) -> Any:
    """*value* with each record as a bare tuple: smaller, and it loads faster.
    A lowering calls this for a record it puts inside an expression."""
    if not isinstance(value, tuple):
        return value
    return tuple([plain(v) if isinstance(v, tuple) else v for v in value])


def _member_row(member: Member) -> tuple[Any, ...]:
    row = member._replace(
        params=tuple(map(tuple, member.params)), bounds=tuple(map(tuple, member.bounds))
    )
    return tuple(row)


def _type_row(decl: TypeDecl) -> tuple[Any, ...]:
    row = decl._replace(
        bounds=tuple(map(tuple, decl.bounds)), members=tuple(map(_member_row, decl.members))
    )
    return tuple(row)


def pack(facts: FlowFacts) -> bytes:
    """*facts* as bytes, the header readable without the bodies. Its records are bare
    tuples there, as :func:`plain` makes them, without a look into every expression."""
    types, members = facts.header
    rows = (tuple(map(_type_row, types)), tuple(map(_member_row, members)))
    header = zlib.compress(pickle.dumps(rows, 5), 1)
    raw = pickle.dumps(tuple(map(tuple, facts.bodies)), 5)
    if len(raw) > MAX_BODY_BYTES:
        kept = [
            b if len(pickle.dumps(tuple(b), 5)) <= MAX_BODY_BYTES else Body(None)
            for b in facts.bodies
        ]
        raw = pickle.dumps(tuple(map(tuple, kept)), 5)
    return len(header).to_bytes(4, "big") + header + zlib.compress(raw, 1)


def _split(packed: bytes) -> tuple[bytes, bytes]:
    end = 4 + int.from_bytes(packed[:4], "big")
    return packed[4:end], packed[end:]


def member_of(row: tuple[Any, ...], kind: type[Member] = Member) -> Member:
    """The :class:`Member` packed as the bare tuple *row*."""
    made = kind(*row)
    if not made.params and not made.bounds:
        return made
    return made._replace(
        params=tuple(Param(*p) for p in made.params), bounds=tuple(Bound(*b) for b in made.bounds)
    )


def _type_of(row: tuple[Any, ...]) -> TypeDecl:
    made = TypeDecl(*row)
    return made._replace(
        bounds=tuple(Bound(*b) for b in made.bounds), members=tuple(map(member_of, made.members))
    )


def _once(value: tuple[Any, ...], known: dict[Any, Any]) -> tuple[Any, ...]:
    """The one held tuple that is equal to *value* in type and all its parts."""
    parts: list[Any] = []
    # ``1`` equals ``True``, so a tuple with one of them inside goes by the ids of its
    # parts. *known* has its own id too, for the tuples around it.
    by_id = False
    for part in value:
        kind = type(part)
        if kind is str or kind is bytes:
            part = known.setdefault(part, part)
        elif kind is tuple:
            part = _once(part, known)
            by_id = by_id or id(part) in known
        elif kind is bool or kind is float:
            by_id = True
        parts.append(part)
    made = tuple(parts)
    held: tuple[Any, ...]
    if not by_id:
        held = known.setdefault(made, made)
    else:
        held = known.setdefault((bool, *map(id, parts)), made)
        known[id(held)] = True
    return held


def _held_member(row: tuple[Any, ...], known: dict[Any, Any]) -> Member:
    parts = list(row)
    if parts[_VALUE] is not None:
        parts[_VALUE] = pickle.dumps(parts[_VALUE], 5)
    return member_of(_once(tuple(parts), known), _HeldMember)


def _held_type(row: tuple[Any, ...], known: dict[Any, Any]) -> TypeDecl:
    parts = list(row)
    members, parts[_MEMBERS] = parts[_MEMBERS], ()
    made = _type_of(_once(tuple(parts), known))
    return made._replace(members=tuple([_held_member(m, known) for m in members]))


#: Sharing costs four times what unpacking does, and saves about 15 KB of memory a file.
#: A patch reads few calls, so there it is most of the work: up to this many files, 75 MB,
#: it does without.
_APART_FILES = 5_000
_patching: ContextVar[bool] = ContextVar("type_engine_patching", default=False)


@contextmanager
def for_patch(patch: bool) -> Iterator[None]:
    """Engines made in here are for the few files of a patch, or for a whole build."""
    token = _patching.set(patch)
    try:
        yield
    finally:
        _patching.reset(token)


def shared_parts(files: int) -> dict[Any, Any] | None:
    """The *known* for the headers of so many files that are held at once."""
    return None if _patching.get() and files <= _APART_FILES else {}


def unpack_header(packed: bytes, known: dict[Any, Any] | None = None) -> Header:
    """The file's header. Those read with one *known*, to be held all at once, share what
    they have in common."""
    # The parse cache's seal is checked before these bytes are read.
    raw = zlib.decompress(_split(packed)[0])
    types, members = pickle.loads(raw)  # repowise-security-ignore: pickle_loads
    if known is None:
        return Header(tuple(map(_type_of, types)), tuple(map(member_of, members)))
    return Header(
        tuple([_held_type(row, known) for row in types]),
        tuple([_held_member(row, known) for row in members]),
    )


def unpack_bodies(packed: bytes) -> tuple[Body, ...]:
    """The file's bodies, one that was too large to keep without root and sites."""
    # The parse cache's seal is checked before these bytes are read.
    raw = zlib.decompress(_split(packed)[1])
    rows = pickle.loads(raw)  # repowise-security-ignore: pickle_loads
    return tuple(Body(*row) for row in rows)


def digest(value: Any) -> str:
    """A hash that two equal values share, which their pickle bytes need not."""
    return hashlib.sha256(repr(plain(value)).encode()).hexdigest()


def visible_digest(packed: bytes) -> str:
    """A hash of what other files see of this one: its header, without where in the
    file each declaration stands."""
    types, members = unpack_header(packed)

    def seen(held: tuple[Member, ...]) -> tuple[Member, ...]:
        return tuple([m._replace(line=0, body=0 if m.body is not None else None) for m in held])

    shown = tuple(t._replace(line=0, members=seen(t.members)) for t in types)
    return digest((shown, seen(members)))
