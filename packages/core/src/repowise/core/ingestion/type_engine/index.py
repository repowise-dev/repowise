"""Every declaration of a language, and the only door to other files.

Each question is logged (:mod:`.reads`) before it is answered.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, NamedTuple, TypeVar

from .answers import Answers
from .facts import Bound, Header, Member, TRef, TypeDecl
from .frontend import LIBRARY, NO_PARAMS, FrontEnd, Place
from .listed import Listed
from .neighbours import EITHER
from .reads import Key, ReadLog
from .types import Type, bounded, erase, substitute
from .values import Hit, Value

T = TypeVar("T")

#: More ancestors than this and the rest count as unseen.
_MAX_ANCESTORS = 200
#: When the kept lines of ancestors hold more than this, they are let go after a file.
_KEPT_ANCESTORS = 20_000
#: In a line of up to so many, a member is asked of each one.
_FEW_ANCESTORS = 8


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
    members: Listed[str, MemberInfo] = field(default_factory=Listed)
    nested: dict[tuple[str, int], TypeInfo] = field(default_factory=dict)
    mods: frozenset[str] = frozenset()
    library: bool = field(init=False)
    #: The read of its declaration, see :mod:`.reads`.
    asked: tuple[str, str] = field(init=False)

    def __post_init__(self) -> None:
        self.library = self.home.startswith(LIBRARY)
        self.asked = ("type", self.name)

    @property
    def symbol_id(self) -> str | None:
        return next((f.decl.symbol_id for f in self.fragments if f.decl.symbol_id), None)


@dataclass(slots=True, eq=False)
class MemberInfo:
    """A member and where it is declared."""

    decl: Member
    place: Place
    owner: TypeInfo | None
    #: Bound with the member's own type parameters in scope.
    #: None where its language does not say.
    static: bool | None
    library: bool
    #: Its place among the members of its name that the type or file declares.
    nth: int = 0
    #: :attr:`id` once somebody asked for it. Most members are never asked.
    known_id: str | None = None

    @property
    def id(self) -> str:
        if self.known_id is None:
            around = self.owner.key if self.owner is not None else self.place.path
            self.known_id = f"{around}::{self.decl.name}#{self.nth}"
        return self.known_id

    @property
    def name(self) -> str:
        return self.decl.name

    @property
    def is_function(self) -> bool:
        return self.decl.kind in _FUNCTIONS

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
    #: Where in :attr:`chain` the first one that is not fully read stands. A member
    #: found before it is certain. None when all are read.
    gap: int | None = None


class Members(NamedTuple):
    hits: tuple[Hit, ...]
    #: Whether the type may have others of the name.
    unseen: bool
    #: How many of :attr:`hits` nothing unread can come before.
    sure: int = 0


#: Where an expression that stands for a type (a base in Python) has its last name, and
#: where the expression it only wraps.
_LAST_NAME = {"global": 1, "class": 1, "attr": 2, "import": 2}
_FUNCTIONS = ("method", "function", "local")
_WRAPPED = {"item": 1, "quoted": 1, "decorated": 1}


def _core(ref: TRef) -> TRef:
    """*ref* without what only wraps it, a name of the slice it is in followed."""
    defs: Sequence[TRef] = ()
    while ref is not None:
        if ref[0] in _WRAPPED:
            ref = ref[_WRAPPED[ref[0]]]
        elif ref[0] == "slice":
            defs, ref = ref[1], ref[2]
        elif ref[0] == "use":
            first = ref[1][0] if ref[1] and defs else 0
            ref, defs = defs[first] if ref[1] and defs else None, defs[:first]
        else:
            break
    return ref


def head(ref: TRef, tparams: Sequence[str] = ()) -> str:
    """The name a written type is found by: its own, ``[]`` for an array, ``*`` for one of
    *tparams* and for a form that names no type."""
    ref = _core(ref)
    if ref is None:
        return "*"
    if ref[0] in _LAST_NAME:
        return str(ref[_LAST_NAME[ref[0]]]).rpartition(".")[2]
    if ref[0] == "n" and ref[1] not in tparams:
        return str(ref[1])
    return "[]" if ref[0] == "arr" else "*"


def _static(member: Member) -> bool | None:
    return None if EITHER in member.mods else "static" in member.mods


class Index:
    def __init__(self, lang: FrontEnd, log: ReadLog) -> None:
        self.lang = lang
        self.log = log
        self.types: dict[str, TypeInfo] = {}
        #: Every type of a simple name and arity, nested ones too.
        self.named: Listed[tuple[str, int], TypeInfo] = Listed()
        self._library_names: set[str] | None = None
        #: By :func:`head` of what each extends, made when first asked for.
        self._impls: Listed[str, TypeInfo] | None = None
        self._derived: Listed[str, TypeInfo] | None = None
        self._declaring: Listed[str, TypeInfo] | None = None
        self._exporting: Listed[str, str] | None = None
        self._callable: frozenset[str] | None = None
        self._aliases: dict[tuple[str, str], set[TypeDecl]] = {}
        self._extensions: Listed[str, MemberInfo] = Listed()
        #: The members outside any type, by file.
        self._modules: dict[str, Listed[str, MemberInfo]] = {}
        self._bounded: dict[str, tuple[tuple[tuple[Bound, ...], Place], ...]] = {}
        self._answers = Answers(log)
        self._settled = self._answers.settled
        #: The keys of :meth:`answer_in`, by file.
        self._in_file: dict[str, list[Key]] = {}
        #: The keys of :meth:`ancestors` that are kept, and how many ancestors they hold.
        self._lines: list[Key] = []
        self._held_ancestors = 0

    # -- Building ----------------------------------------------------------

    def add_file(self, path: str, header: Header, home: str) -> list[MemberInfo]:
        """Every member the file declares, those with a body in source order. All files go
        in before the first question: the answers to it are kept."""
        #: By position in the header, where an alias has a place too.
        held: dict[int, tuple[TypeInfo, int]] = {}
        added: list[MemberInfo] = []
        for position, decl in enumerate(header.types):
            if decl.kind == "alias":
                self._aliases.setdefault((path, decl.name), set()).add(decl)
                continue
            outer, line = held[decl.outer] if decl.outer is not None else (None, decl.line)
            info = self._declare(decl, outer, home)
            held[position] = (info, line)
            info.fragments.append(Fragment(path, line, decl))
            if decl.mods:
                info.mods |= frozenset(decl.mods)
            place = self._inside(info, path, line)
            if decl.bounds:
                self._bounded[info.key] = (*self._bounded.get(info.key, ()), (decl.bounds, place))
            for member in decl.members:
                made = self._add_member(member, info, place, home)
                added.append(made)
        outside = Place(path)
        for member in header.members:
            added.append(self._add_member(member, None, outside, home))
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
            self.named.add((decl.name, arity), info)
            if outer is not None:
                outer.nested[decl.name, arity] = info
        return info

    @staticmethod
    def _inside(info: TypeInfo, path: str, line: int) -> Place:
        params = {p[2]: p for p in info.all_params if p is not None} or NO_PARAMS
        return Place(path, line, info.space, info, params)

    def _add_member(
        self, member: Member, owner: TypeInfo | None, place: Place, home: str
    ) -> MemberInfo:
        beside = owner.members if owner is not None else self._modules.get(place.path)
        if beside is None:
            beside = self._modules[place.path] = Listed()
        nth = len(beside.of(member.name))
        library = home.startswith(LIBRARY)
        made = MemberInfo(member, place, owner, _static(member), library, nth)
        if member.tparams or member.bounds:
            made.place = self._entered(made.id, member, place)
        beside.add(member.name, made)
        if member.receiver is not None:
            self._extensions.add(member.name, made)
        return made

    def member_at(
        self, id_: str, member: Member, owner: TypeInfo | None, place: Place, home: str
    ) -> MemberInfo:
        """*member* read at *place*, with its own type parameters in scope."""
        place = self._entered(id_, member, place)
        library = home.startswith(LIBRARY)
        return MemberInfo(member, place, owner, _static(member), library, known_id=id_)

    def _entered(self, id_: str, member: Member, place: Place) -> Place:
        """*place* with the type parameters of *member* in scope."""
        if member.tparams:
            own = {name: ("v", id_, name) for name in member.tparams}
            place = replace(place, params={**place.params, **own})
        if member.bounds:
            self._bounded[id_] = ((member.bounds, place),)
        return place

    # -- Types -------------------------------------------------------------

    def resolve(self, ref: TRef, at: Place) -> Type:
        """The type *ref* writes, read at *at*. None where it cannot be told."""
        return bounded(self._resolved(ref, at)) if ref is not None else None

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
                return self.instance(at.owner) if at.owner is not None else None
        return self.lang.type_of(ref, at, self)

    def alias(self, path: str, name: str) -> Value:
        """What the alias *name* of one file stands for, None where it has several."""
        self.log.ask(("scope", path))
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

    # -- Reading -----------------------------------------------------------

    def answer(self, key: Key, compute: Callable[[], T], unknown: T) -> T:
        """The answer called *key*, computed once and logged with what it asked. It is
        *unknown* where it needs itself. The first item of *key* names the question."""
        known: T | None = self._settled.get(key)
        if known is None:
            return self._answers.get(key, compute, unknown)
        self.log.ask(key)
        return known

    def known(self, key: Key) -> Any:
        """The answer called *key*, None where nobody has it yet."""
        return self._answers.held(key)

    def answer_in(self, path: str, key: Key, compute: Callable[[], T], unknown: T) -> T:
        """:meth:`answer` for what code of the file *path* means by a name. Hardly anybody
        asks once the bodies of the file are read, so it is kept until :meth:`leave`."""
        known: T | None = self._answers.held(key)
        if known is not None:
            return known
        self._in_file.setdefault(path, []).append(key)
        return self._answers.get(key, compute, unknown)

    def leave(self, path: str) -> None:
        """The bodies of the file *path* are read."""
        for key in self._in_file.pop(path, ()):
            self._answers.drop(key)
        if self._held_ancestors > _KEPT_ANCESTORS:
            # Most are of types that only the files read so far have built.
            for key in self._lines:
                self._answers.drop(key)
            self._lines.clear()
            self._held_ancestors = 0

    def unlink(self) -> None:
        """Let everything go at once. Types, members and the language point at each other,
        and nothing but a collection of the whole heap would free them."""
        for info in self.types.values():
            info.members.clear()
            info.nested.clear()
        vars(self.lang).clear()
        vars(self).clear()

    def info(self, t: Type) -> TypeInfo | None:
        """The type *t* is an instance of. Its members are asked with :meth:`own`."""
        info = self.types.get(t[1]) if t is not None and t[0] in ("c", "o") else None
        if info is not None:
            # Its kind, modifiers, parameters and variance are in its declaration.
            self.log.ask(info.asked)
        return info

    def own(self, info: TypeInfo, name: str) -> Sequence[MemberInfo]:
        """The members *name* that *info* itself declares."""
        self.log.ask(("member", info.key, name))
        return info.members.of(name)

    def names(self, info: TypeInfo) -> Iterable[str]:
        """The names of all members that *info* itself declares."""
        self.log.ask(("names", info.key))
        return info.members.keys()

    def declaring(self, name: str) -> Sequence[TypeInfo]:
        """The types of the repo that declare a member *name* themselves."""
        self.log.ask(("declaring", name))
        if self._declaring is None:
            self._declaring = Listed()
            for info in self.types.values():
                for member in () if info.library else info.members:
                    self._declaring.add(member, info)
        return self._declaring.of(name)

    def below(self, t: Any, written: str) -> tuple[Type, ...]:
        """The types of the repo that derive from *t*, whose name is *written* in code."""

        def compute() -> tuple[Type, ...]:
            found: dict[Type, None] = {}
            pending, seen = [written], {written}
            while pending:
                for info in self.derived(pending.pop()):
                    one = self.instance(info)
                    if all(a.type is None or a.type[:2] != t[:2] for a in self.ancestors(one).chain):
                        continue
                    found[one] = None
                    name = self.lang.spelled(info)
                    if name not in seen:
                        seen.add(name)
                        pending.append(name)
            return tuple(found)

        return self.answer(("below", t[:2]), compute, ())

    def declared_below(self, t: Any, written: str, name: str, after: str | None = None) -> bool:
        """Whether a type of :meth:`below` has a member *name* that the repo declares, in
        itself or beside *t* in its line. With *after*, only behind that type in the line."""
        declaring = {info.key for info in self.declaring(name)}
        for below in self.below(t, written) if declaring else ():
            line = [a.info.key for a in self.ancestors(below).chain if a.info is not None]
            if after is not None:
                line = line[line.index(after) + 1 :] if after in line else []
            if not declaring.isdisjoint(line):
                return True
        return False

    def runs_own(self, name: str) -> bool:
        """Whether code of the repo has the name a call writes."""
        self.log.ask(("callable", name))
        if self._callable is None:
            self._callable = self.own_names()
        return name in self._callable

    def own_names(self) -> frozenset[str]:
        """The names of what the repo's own code can call, as a call writes them."""
        own = [info for info in self.types.values() if not info.library]
        names = {info.name for info in own}
        # No Python call per member: at a stack depth where the next frame needs new memory,
        # CPython takes and frees that memory for each call, many times the work itself.
        for table in (*(info.members for info in own), *self._modules.values()):
            for name, held in table.items():
                first = held[0] if type(held) is list else held
                if first.decl.kind in _FUNCTIONS and not first.library:
                    names.add(name)
        return frozenset(self.lang.called(names))

    def exported(self, path: str, name: str) -> Sequence[MemberInfo]:
        """What the file *path* declares as *name* outside any type, in source order. A
        lowering keeps ``import *`` as members too, under the name ``*``."""
        self.log.ask(("export", path, name))
        held = self._modules.get(path)
        return held.of(name) if held is not None else ()

    def exporting(self, name: str) -> Sequence[str]:
        """The files that declare something as *name* outside any type. One question for
        what would be one per file."""
        self.log.ask(("exporting", name))
        if self._exporting is None:
            self._exporting = Listed()
            for path, held in self._modules.items():
                for exported in held:
                    self._exporting.add(exported, path)
        return self._exporting.of(name)

    def member(self, id_: str) -> MemberInfo | None:
        """The member a function value (``("b", id, ...)``) names. Whoever holds the id
        has asked for its owner's members already."""
        written, _, nth = id_.rpartition("#")
        if not nth.isdecimal():
            return None
        # A type's key and a name may both have ``::`` inside.
        end = written.rfind("::")
        while end >= 0:
            around, name = written[:end], written[end + 2 :]
            info = self.types.get(around)
            beside = info.members if info is not None else self._modules.get(around)
            held = beside.of(name) if beside is not None else ()
            if int(nth) < len(held):
                return held[int(nth)]
            end = written.rfind("::", 0, end)
        return None

    def parameters(self, info: TypeInfo) -> tuple[Type, ...]:
        """The type parameters of *info*, those of the types around it in front."""
        return self.lang.type_parameters(info, self)

    def instance(self, info: TypeInfo) -> Type:
        """The type as its own members see it."""
        return ("c", info.key, self.parameters(info))

    def bindings(self, info: TypeInfo, t: tuple[Any, ...]) -> Mapping[Any, Type]:
        """What *t*, an instance of *info*, fixes its type parameters to."""
        return dict(zip(self.parameters(info), t[2], strict=False)) if t[2] else {}

    def declared(self, name: str, arity: int) -> Sequence[TypeInfo]:
        """Every type of that name, for the front end to choose from."""
        self.log.ask(("type", name))
        return self.named.of((name, arity))

    def impls(self, name: str) -> Sequence[TypeInfo]:
        """The ``impl`` declarations whose target has the :func:`head` *name*, as written:
        the front end resolves the target to know which type it is."""
        self.log.ask(("impl", name))
        if self._impls is None:
            self._impls = self._by_head(lambda decl: (decl.target,) if decl.kind == "impl" else ())
        return self._impls.of(name)

    def target(self, info: TypeInfo) -> Type:
        """The type the ``impl`` *info* extends, its own type parameters left open."""

        def compute() -> Type:
            self.log.ask(info.asked)
            path, line, decl = info.fragments[0]
            return self.resolve(decl.target, self._inside(info, path, line))

        return self._answers.get(("target", info.key), compute, None)

    def derived(self, name: str) -> Sequence[TypeInfo]:
        """The types with a base that has the :func:`head` *name*, as written. An ``alias``
        is one file's name for its target and has no base. A language whose aliases are
        declarations (Rust's ``type Short = Base``) lowers them as types with one."""
        self.log.ask(("derived", name))
        if self._derived is None:
            self._derived = self._by_head(lambda decl: decl.bases)
        return self._derived.of(name)

    def _by_head(self, refs: Callable[[TypeDecl], Iterable[TRef]]) -> Listed[str, TypeInfo]:
        found: Listed[str, TypeInfo] = Listed()
        for info in self.types.values():
            heads = {head(ref, f.decl.tparams) for f in info.fragments for ref in refs(f.decl)}
            for name in heads:
                found.add(name, info)
        return found

    def library_has(self, name: str) -> bool:
        """Whether the library has a type *name*, with any number of parameters."""
        if self._library_names is None:
            self._library_names = {t.name for t in self.types.values() if t.library}
        return name in self._library_names

    def bases(self, info: TypeInfo) -> tuple[Type, ...]:
        def compute() -> tuple[Type, ...]:
            self.log.ask(info.asked)
            read: list[Type] = []
            for path, line, decl in info.fragments:
                # A base is written outside the type, where its parameters are known.
                at = replace(self._inside(info, path, line), owner=info.outer)
                read += [self.resolve(base, at) for base in decl.bases]
            return tuple(dict.fromkeys(read))

        return self._answers.get(("bases", info.key), compute, (None,))

    def bounds(self, parameter: tuple[Any, ...]) -> tuple[Type, ...]:
        """What the type parameter is declared to derive from."""
        _, owner, name = parameter
        written = [
            (bound.type, at)
            for bounds, at in self._bounded.get(owner, ())
            for bound in bounds
            if bound.param == name
        ]
        if not written:
            return ()

        def compute() -> tuple[Type, ...]:
            read = (self.resolve(ref, at) for ref, at in written)
            return tuple(t for t in read if t is not None)

        # Each on its own: that of one may name another (``S: Service, F: Fn(S::Error)``).
        return self._answers.get(("bounds", owner, name), compute, ())

    def ancestors(self, t: Type) -> Ancestors:
        """*t* and everything it derives from, its type arguments carried along."""
        if t is None:
            return Ancestors((), True, gap=0)
        key = ("supers", t)
        known: Ancestors | None = self._answers.held(key)
        if known is not None:
            return known

        def compute() -> Ancestors:
            line = self.lang.ancestors(t, self) or self._by_level(t)
            self._lines.append(key)
            self._held_ancestors += len(line.chain)
            return line

        return self._answers.get(key, compute, Ancestors((Ancestor(t, None, 0),), True, gap=0))

    def _by_level(self, t: Type) -> Ancestors:
        """*t*, then what it is written to derive from, then what those are."""
        chain: list[Ancestor] = []
        seen: set[Any] = set()
        unknown = False
        gap: int | None = None
        level: list[Type] = [t]
        depth = 0
        while level and len(chain) < _MAX_ANCESTORS:
            above: list[Type] = []
            for at in level:
                if at in seen:
                    continue
                seen.add(at)
                parents = self._parents(at)
                if at is None:
                    unknown = True
                elif at[0] != "v":
                    chain.append(Ancestor(at, self.info(at), depth))
                if parents is None and gap is None:
                    gap = len(chain) - (at is not None)
                above += parents or ()
            level = above
            depth += 1
        if level and gap is None:
            gap = len(chain)
        return Ancestors(tuple(chain), gap is not None, unknown, gap)

    def _parents(self, t: Type) -> Iterable[Type] | None:
        """What *t* directly derives from, None where nobody has read that."""
        if t is None:
            return None
        if t[0] == "v":
            return self.bounds(t)
        if t[0] == "a":
            return self.lang.array_bases(t[1])
        info = self.info(t)
        if info is not None:
            fixed = self.bindings(info, t)
            return [substitute(base, fixed) for base in self.bases(info)]
        return None if t[0] in ("c", "x") else ()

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
            chain, unseen, _, gap = self.ancestors(t)
            sure = 0
            for place in self._places(t, chain, name):
                found, info, depth = chain[place]
                if info is None or found is None:
                    continue
                held = self.own(info, name)
                if held:
                    fixed = self.bindings(info, found)
                    hits += [Hit(member, fixed, depth) for member in held]
                    if gap is None or place < gap:
                        sure = len(hits)
                # The stubs hold what is common, not all a library type has.
                if info.library and found != self.lang.root:
                    unseen = True
                    gap = place if gap is None else min(gap, place)
            return Members(tuple(hits), unseen, sure)

        return self._answers.get(key, compute, Members((), True))

    def _places(self, t: Type, chain: tuple[Ancestor, ...], name: str) -> Iterable[int]:
        """Where in *chain*, the line of *t*, a member *name* may be: everywhere in a short
        one, and where it is declared in a longer one. One with thousands of extensions is not
        walked for every name."""
        if len(chain) <= _FEW_ANCESTORS:
            return range(len(chain))
        if len(chain) <= _MAX_ANCESTORS:
            having = self.answer(
                ("having", name), lambda: frozenset(self.declaring(name)), frozenset()
            )
            return [
                place
                for place, (_, info, _) in enumerate(chain)
                if info is not None and (info.library or info in having)
            ]

        def compute() -> tuple[dict[TypeInfo, list[int]], tuple[int, ...]]:
            own: dict[TypeInfo, list[int]] = {}
            library: list[int] = []
            for place, (_, info, _) in enumerate(chain):
                if info is not None and info.library:
                    library.append(place)
                elif info is not None:
                    own.setdefault(info, []).append(place)
            return own, tuple(library)

        own, library = self._answers.get(("places", t), compute, ({}, ()))
        held = [place for info in self.declaring(name) for place in own.get(info, ())]
        return sorted((*held, *library))

    def signature(self, member: MemberInfo) -> Signature:
        """The parameter types and the written return type of *member*."""
        key = ("sig", member.id)
        known: Signature | None = self._answers.held(key)
        if known is not None:
            return known

        def compute() -> Signature:
            decl, at = member.decl, member.place
            params = tuple(self._parameter(member, i) for i in range(len(decl.params)))
            return Signature(params, self.resolve(decl.ret, at))

        unknown = Signature((None,) * len(member.decl.params), None)
        return self._answers.get(key, compute, unknown)

    def _parameter(self, member: MemberInfo, position: int) -> Type:
        written = member.decl.params[position].type
        if written is not None:
            return self.resolve(written, member.place)
        return self.lang.parameter_type(member, position, self)

    def parameter(self, member: MemberInfo, position: int) -> Type:
        """One parameter's type, an answer of its own: where types are worked out from
        values, one that needs itself leaves the rest of the signature known."""
        key = ("param", member.id, position)
        return self.answer(key, lambda: self._parameter(member, position), None)

    def written_return(self, member: MemberInfo) -> Type:
        """The return type *member* writes, an answer of its own like a parameter's."""
        key = ("written", member.id)
        return self.answer(key, lambda: self.resolve(member.decl.ret, member.place), None)

    def value_of(self, hit: Hit) -> Type:
        """The type of a field or property, or what a function returns."""
        return substitute(self.signature(hit.member).ret, hit.bindings)

    def extensions(self, name: str, at: Place) -> tuple[MemberInfo, ...]:
        """The extensions *name* that are imported at *at*."""
        self.log.ask(("ext", name))
        return tuple(m for m in self._extensions.of(name) if self.lang.visible(m, at, self))

    def function_type(self, t: Type) -> tuple[Any, ...] | None:
        """The function type *t* is or wraps, None when a value of it is not called."""
        t = self.lang.unwrapped(t)
        if t is None or t[0] == "f":
            return t
        info = self.info(t)
        invoked = self.lang.callable_member(info, self) if info is not None else None
        if info is None or invoked is None:
            return None
        params, ret = self.signature(invoked)
        fixed = self.bindings(info, t)
        given = tuple(substitute(p, fixed) for p in params)
        return ("f", given, substitute(ret, fixed), False, None)

    def open_return(self, member: MemberInfo) -> Type:
        """What *member* returns with its own type parameters unknown."""
        return erase(self.signature(member).ret, member.id)
