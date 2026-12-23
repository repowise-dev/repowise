"""Every declaration of a language, and the only door to other files.

Each question is logged (:mod:`.reads`) before it is answered.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, NamedTuple

from .answers import Answers
from .facts import Bound, Header, Member, TRef, TypeDecl
from .frontend import LIBRARY, FrontEnd, Place
from .neighbours import EITHER
from .reads import ReadLog
from .types import Type, bounded, erase, substitute
from .values import Hit, Value

#: More ancestors than this and the rest count as unseen.
_MAX_ANCESTORS = 200


class Fragment(NamedTuple):
    """One declaration of a type."""

    path: str
    #: The line its file's scope is asked at: the outermost type's.
    line: int
    decl: TypeDecl


@dataclass(slots=True, eq=False)
class TypeInfo:
    """A type with all its declarations."""

    key: str
    name: str
    kind: str
    space: str
    home: str
    outer: TypeInfo | None
    #: Its own type parameters, and those with the outer types' in front.
    params: tuple[Type, ...]
    all_params: tuple[Type, ...]
    fragments: list[Fragment] = field(default_factory=list)
    members: dict[str, list[MemberInfo]] = field(default_factory=dict)
    nested: dict[tuple[str, int], TypeInfo] = field(default_factory=dict)
    mods: frozenset[str] = frozenset()

    @property
    def library(self) -> bool:
        return self.home == LIBRARY

    @property
    def instance(self) -> Type:
        """The type as its own members see it."""
        return ("c", self.key, self.all_params)

    @property
    def symbol_id(self) -> str | None:
        return next((f.decl.symbol_id for f in self.fragments if f.decl.symbol_id), None)

    def bindings(self, t: tuple[Any, ...]) -> Mapping[Any, Type]:
        """What *t*, one of this type's instances, fixes its type parameters to."""
        return dict(zip(self.all_params, t[2], strict=False)) if t[2] else {}


@dataclass(slots=True, eq=False)
class MemberInfo:
    """A member and where it is declared."""

    id: str
    decl: Member
    place: Place
    owner: TypeInfo | None
    #: Bound with the member's own type parameters in scope.
    #: None where its language does not say.
    static: bool | None
    library: bool

    @property
    def name(self) -> str:
        return self.decl.name

    @property
    def is_function(self) -> bool:
        return self.decl.kind in ("method", "function", "local")

    @property
    def extends_type(self) -> bool:
        """Whether it extends the name of a type (``Order.Create()``), not its values."""
        return self.decl.receiver is not None and self.decl.params[0].mode == "type"

    @property
    def is_value(self) -> bool:
        return self.decl.kind in ("field", "property")

    @property
    def params(self) -> tuple[Type, ...]:
        """Its own type parameters."""
        return tuple(("v", self.id, name) for name in self.decl.tparams)


class Signature(NamedTuple):
    params: tuple[Type, ...]
    ret: Type


class Ancestor(NamedTuple):
    type: Type
    info: TypeInfo | None
    depth: int


class Ancestors(NamedTuple):
    """A type and what it derives from, nearest first."""

    chain: tuple[Ancestor, ...]
    #: Whether one of them is a type nobody has read.
    unseen: bool
    #: Whether one of them is written with a name that could not be followed.
    unknown: bool = False


class Members(NamedTuple):
    hits: tuple[Hit, ...]
    #: Whether the type may have others of the name.
    unseen: bool


class Index:
    def __init__(self, lang: FrontEnd, log: ReadLog) -> None:
        self.lang = lang
        self.log = log
        self.types: dict[str, TypeInfo] = {}
        #: Every type of a simple name and arity, nested ones too.
        self.named: dict[tuple[str, int], list[TypeInfo]] = {}
        self._library_names: set[str] | None = None
        self._aliases: dict[tuple[str, str], set[TypeDecl]] = {}
        self._extensions: dict[str, list[MemberInfo]] = {}
        self._bounded: dict[str, tuple[tuple[tuple[Bound, ...], Place], ...]] = {}
        self._answers = Answers(log)

    # -- Building ----------------------------------------------------------

    def add_file(self, path: str, header: Header, home: str) -> list[MemberInfo]:
        """Every member the file declares, those with a body in source order."""
        held: list[TypeInfo] = []
        lines: list[int] = []
        added: list[MemberInfo] = []
        for decl in header.types:
            if decl.kind == "alias":
                self._aliases.setdefault((path, decl.name), set()).add(decl)
                continue
            outer = held[decl.outer] if decl.outer is not None else None
            lines.append(lines[decl.outer] if decl.outer is not None else decl.line)
            info = self._declare(decl, outer, home)
            held.append(info)
            info.fragments.append(Fragment(path, lines[-1], decl))
            info.mods |= frozenset(decl.mods)
            place = self._inside(info, path, lines[-1])
            if decl.bounds:
                self._bounded[info.key] = (*self._bounded.get(info.key, ()), (decl.bounds, place))
            for member in decl.members:
                made = self._add_member(member, info, place, home)
                added.append(made)
                info.members.setdefault(member.name, []).append(made)
        for member in header.members:
            added.append(self._add_member(member, None, Place(path), home))
        return added

    def _declare(self, decl: TypeDecl, outer: TypeInfo | None, home: str) -> TypeInfo:
        arity = len(decl.tparams)
        inside = outer.key if outer is not None else f"{home}|{decl.space}"
        dot = "" if inside.endswith("|") else "."
        key = f"{inside}{dot}{decl.name}" + (f"`{arity}" if arity else "")
        info = self.types.get(key)
        if info is None:
            params = tuple(("v", key, name) for name in decl.tparams)
            around = outer.all_params if outer is not None else ()
            info = TypeInfo(
                key, decl.name, decl.kind, decl.space, home, outer, params, around + params
            )
            self.types[key] = info
            self.named.setdefault((decl.name, arity), []).append(info)
            if outer is not None:
                outer.nested[decl.name, arity] = info
        return info

    @staticmethod
    def _inside(info: TypeInfo, path: str, line: int) -> Place:
        params = {p[2]: p for p in info.all_params if p is not None}
        return Place(path, line, info.space, info, params)

    def _add_member(
        self, member: Member, owner: TypeInfo | None, place: Place, home: str
    ) -> MemberInfo:
        around = owner.key if owner is not None else place.path
        before = len(owner.members.get(member.name, ())) if owner is not None else 0
        made = self.member_at(f"{around}::{member.name}#{before}", member, owner, place, home)
        if member.receiver is not None:
            self._extensions.setdefault(member.name, []).append(made)
        return made

    def member_at(
        self, id_: str, member: Member, owner: TypeInfo | None, place: Place, home: str
    ) -> MemberInfo:
        """*member* read at *place*, with its own type parameters in scope."""
        if member.tparams:
            own = {name: ("v", id_, name) for name in member.tparams}
            place = replace(place, params={**place.params, **own})
        if member.bounds:
            self._bounded[id_] = ((member.bounds, place),)
        static = None if EITHER in member.mods else "static" in member.mods
        return MemberInfo(id_, member, place, owner, static, home == LIBRARY)

    # -- Types -------------------------------------------------------------

    def resolve(self, ref: TRef, at: Place) -> Type:
        """The type *ref* writes, read at *at*. None where it cannot be told."""
        return bounded(self._resolved(ref, at))

    def _resolved(self, ref: TRef, at: Place) -> Type:
        if ref is None:
            return None
        match ref[0]:
            case "n":
                return self.lang.type_named(ref, at, self)
            case "opt":
                return self.lang.optional(self.resolve(ref[1], at), self)
            case "arr":
                return ("a", self.resolve(ref[1], at))
            case "tup":
                return ("t", tuple(self.resolve(r, at) for r in ref[1]), ref[2])
            case "self":
                return at.owner.instance if at.owner is not None else None
        return None

    def alias(self, path: str, name: str) -> Value:
        """What the alias *name* of one file stands for, None where it has several."""
        held = self._aliases.get((path, name), ())
        if len(held) != 1:
            return None
        (decl,) = held
        target = decl.target
        if target is None:
            return None

        def compute() -> Value:
            return self.lang.aliased(target, Place(path, decl.line, decl.space), self)

        return self._answers.get(("alias", path, name), compute, None)

    def info(self, t: Type) -> TypeInfo | None:
        return self.types.get(t[1]) if t is not None and t[0] in ("c", "o") else None

    def declared(self, name: str, arity: int) -> list[TypeInfo]:
        """Every type of that name, for the front end to choose from."""
        self.log.ask(("type", name))
        return self.named.get((name, arity), [])

    def library_has(self, name: str) -> bool:
        """Whether the library has a type *name*, with any number of parameters."""
        if self._library_names is None:
            self._library_names = {t.name for t in self.types.values() if t.library}
        return name in self._library_names

    def bases(self, info: TypeInfo) -> tuple[Type, ...]:
        def compute() -> tuple[Type, ...]:
            read: list[Type] = []
            for path, line, decl in info.fragments:
                # A base is written outside the type, where its parameters are known.
                at = replace(self._inside(info, path, line), owner=info.outer)
                read += [self.resolve(base, at) for base in decl.bases]
            return tuple(dict.fromkeys(read))

        return self._answers.get(("bases", info.key), compute, (None,))

    def bounds(self, parameter: tuple[Any, ...]) -> tuple[Type, ...]:
        """What the type parameter is declared to derive from."""
        owner = parameter[1]
        if owner not in self._bounded:
            return ()

        def compute() -> tuple[tuple[str, Type], ...]:
            return tuple(
                (bound.param, self.resolve(bound.type, at))
                for bounds, at in self._bounded[owner]
                for bound in bounds
            )

        none: tuple[tuple[str, Type], ...] = ()
        held = self._answers.get(("bounds", owner), compute, none)
        return tuple(t for name, t in held if name == parameter[2] and t is not None)

    def ancestors(self, t: Type) -> Ancestors:
        """*t* and everything it derives from, its type arguments carried along."""
        if t is None:
            return Ancestors((), True)
        key = ("supers", t)
        known: Ancestors | None = self._answers.held(key)
        if known is not None:
            return known

        def compute() -> Ancestors:
            chain: list[Ancestor] = []
            seen: set[Any] = set()
            unseen = unknown = False
            level: list[Type] = [t]
            depth = 0
            while level and len(chain) < _MAX_ANCESTORS:
                above: list[Type] = []
                for at in level:
                    if at is None:
                        unseen = unknown = True
                        continue
                    if at in seen:
                        continue
                    seen.add(at)
                    info = self.info(at)
                    if at[0] == "v":
                        above += self.bounds(at)
                        continue
                    chain.append(Ancestor(at, info, depth))
                    if at[0] == "a":
                        above += self.lang.array_bases(at[1])
                    elif info is not None:
                        fixed = info.bindings(at)
                        above += [substitute(base, fixed) for base in self.bases(info)]
                    elif at[0] in ("c", "x"):
                        unseen = True
                level = above
                depth += 1
            return Ancestors(tuple(chain), unseen or bool(level), unknown)

        return self._answers.get(key, compute, Ancestors((Ancestor(t, None, 0),), True))

    def as_ancestor(self, t: Type, key: str) -> tuple[Type, int] | None:
        """*t* seen as the type *key* it is or derives from, and how far up that is. An
        argument is unknown where *t* is one with several (``IHandle<A>, IHandle<B>``)."""
        held = [
            (found, depth)
            for found, _, depth in self.ancestors(t).chain
            if found is not None and found[0] == "c" and found[1] == key
        ]
        if len(held) < 2:
            return held[0] if held else None
        given = zip(*(found[2] for found, _ in held), strict=True)
        return ("c", key, tuple(g[0] if len(set(g)) == 1 else None for g in given)), held[0][1]

    def nested(self, t: Type, name: str, arity: int) -> tuple[TypeInfo, tuple[Type, ...]] | None:
        """The type *name* nested in *t* or an ancestor, and the outer type's arguments."""
        self.log.ask(("type", name))
        # Its own come first and need no base, which may be written with one of them.
        own = self.info(t)
        if own is not None and t is not None and (name, arity) in own.nested:
            return own.nested[name, arity], t[2]
        for found, info, _ in self.ancestors(t).chain:
            if info is not None and (inner := info.nested.get((name, arity))) is not None:
                return inner, found[2] if found is not None else ()
        return None

    # -- Members -----------------------------------------------------------

    def members(self, t: Type, name: str) -> Members:
        """The members *name* of *t* and its ancestors, nearest first."""
        if t is None or t[0] in ("n", "t", "f"):
            return Members((), t is None)
        key = ("members", t, name)
        known: Members | None = self._answers.held(key)
        if known is not None:
            return known

        def compute() -> Members:
            hits: list[Hit] = []
            chain, unseen, _ = self.ancestors(t)
            for found, info, depth in chain:
                if info is None or found is None:
                    continue
                self.log.ask(("member", info.key, name))
                held = info.members.get(name)
                if held:
                    fixed = info.bindings(found)
                    hits += [Hit(member, fixed, depth) for member in held]
                # The stubs hold what is common, not all a library type has.
                unseen = unseen or (info.library and found != self.lang.root)
            return Members(tuple(hits), unseen)

        return self._answers.get(key, compute, Members((), True))

    def signature(self, member: MemberInfo) -> Signature:
        """The parameter types and the written return type of *member*."""
        key = ("sig", member.id)
        known: Signature | None = self._answers.held(key)
        if known is not None:
            return known

        def compute() -> Signature:
            decl, at = member.decl, member.place
            params = tuple(self.resolve(p.type, at) for p in decl.params)
            return Signature(params, self.resolve(decl.ret, at))

        unknown = Signature((None,) * len(member.decl.params), None)
        return self._answers.get(key, compute, unknown)

    def value_of(self, hit: Hit) -> Type:
        """The type of a field or property, or what a function returns."""
        return substitute(self.signature(hit.member).ret, hit.bindings)

    def extensions(self, name: str, at: Place) -> tuple[MemberInfo, ...]:
        """The extensions *name* that are imported at *at*."""
        self.log.ask(("ext", name))
        held: Iterable[MemberInfo] = self._extensions.get(name, ())
        return tuple(m for m in held if self.lang.visible(m, at, self))

    def function_type(self, t: Type) -> tuple[Any, ...] | None:
        """The function type *t* is or wraps, None when a value of it is not called."""
        t = self.lang.unwrapped(t)
        if t is None or t[0] == "f":
            return t
        info = self.info(t)
        invoked = self.lang.callable_member(info) if info is not None else None
        if info is None or invoked is None:
            return None
        params, ret = self.signature(invoked)
        fixed = info.bindings(t)
        given = tuple(substitute(p, fixed) for p in params)
        return ("f", given, substitute(ret, fixed), False, None)

    def open_return(self, member: MemberInfo) -> Type:
        """What *member* returns with its own type parameters unknown."""
        return erase(self.signature(member).ret, member.id)
