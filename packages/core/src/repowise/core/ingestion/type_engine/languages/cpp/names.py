"""What a C++ name means at a place, and what a class has.

A scope (namespace or class) is a table of members, see :mod:`....parser.flow.cpp`. A name
is looked for from the innermost scope outwards, and the first scope that has it hides the
others. What a file does not include it does not see: *reach* says which files it does.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import replace
from pathlib import PurePosixPath
from typing import Any, NamedTuple

from ....languages.specs.cpp import SPEC
from ...facts import Bound, Member, TRef
from ...frontend import LIBRARY, Place
from ...index import Ancestor, Ancestors, Index, MemberInfo, TypeInfo
from ...types import Type, bounded, parameters_in, parts, rebuilt, substitute
from ...values import Hit

GLOBAL = "::"
EXPANDS = "#expands"
STD = "std"
FUNCTIONS = frozenset({"function", "method", "constructor"})
#: The kinds of member that name a type or a scope.
TYPES = frozenset({"type", "alias", "using", "inline"})
VALUES = FUNCTIONS | {"variable", "field", "enumerator", "macro", "using"}

_WIDTHS = {
    "size_t": "unsigned long", "ssize_t": "long", "ptrdiff_t": "long",
    "intptr_t": "long", "uintptr_t": "unsigned long",
    "int8_t": "signed char", "uint8_t": "unsigned char", "int16_t": "short",
    "uint16_t": "unsigned short", "int32_t": "int", "uint32_t": "unsigned int",
    "int64_t": "long", "uint64_t": "unsigned long",
}  # fmt: skip
#: What the compiler supplies under a name of the C library.
_PLAIN = frozenset({"bool", "char", "double", "float", "int", "long", "short", "void"})
_PLAIN |= {"wchar_t", "char8_t", "char16_t", "char32_t"}
#: Names without a ``_`` ahead that compilers and build tools define unasked.
_COMPILERS = frozenset({"WIN32", "WIN64", "NDEBUG", "DEBUG", "linux", "unix"})
_BUILT_IN = frozenset({"va_list", "FILE"})
#: What says how the object of a method has to be.
ON_OBJECT = frozenset({"const", "&", "&&"})
_MAX_ANCESTORS = 60
#: In front of a name that the repo uses and does not declare: of a library, most likely.
#: Two that are written the same are the same, and nothing else is known of them.
_UNSEEN_NAME = "?"
#: A second name that a library gives one type.
_SAME_TYPE = {"QLatin1StringView": "QLatin1String"}
#: The base of a type that each ``#if`` arm says otherwise: ``("p", _EITHER, None, id)``.
_EITHER: Type = ("x", "#if", ())
#: How deep an alias or a base may lead before it is given up.
_MAX_USING = 8


class Shape(NamedTuple):
    """The declaration a class type is made from, and what it fixes the parameters to."""

    info: TypeInfo
    bindings: Mapping[Any, Type]


class Found(NamedTuple):
    hits: tuple[Hit, ...]
    #: Whether a scope that was passed may have the name in a base nobody read.
    unseen: bool = False


_NOTHING = Found(())
_UNSEEN = Found((), True)


def primitive(name: str) -> Type:
    return ("x", _WIDTHS.get(name, name), ())


def bare(t: Type) -> Type:
    """*t* without a reference and without ``const`` on the value itself."""
    while t is not None and t[0] in ("&", "k"):
        t = t[1]
    return t


def is_const(t: Type) -> bool:
    while t is not None and t[0] == "&":
        t = t[1]
    return t is not None and t[0] == "k"


def _with(ref: Any, values: Mapping[str, TRef]) -> Any:
    """*ref* with each name of *values* replaced by what a macro is given for it."""
    if not isinstance(ref, tuple):
        return ref
    if len(ref) == 4 and ref[0] == "n" and ref[2] is None and ref[3] is None and ref[1] in values:
        return values[ref[1]]
    return tuple(_with(part, values) for part in ref)


def _name_of(ref: TRef) -> str:
    return str(ref[1]) if ref is not None and ref[0] == "n" else ""


def _filled_in(macros: Iterable[MemberInfo], given: tuple[TRef, ...]) -> Iterator[Bound]:
    """What *macros* name and hand on where they are *given* these arguments."""
    for macro in macros:
        params = [p.name for p in macro.decl.params]
        if len(params) != len(given):
            continue
        values = dict(zip(params, given, strict=True))
        for bound in macro.decl.bounds:
            if bound.param == "()":
                yield Bound("()", _with(bound.type, values))
            elif bound.param.startswith("typedef "):
                # The macro may be given the name too.
                name = _name_of(_with(("n", bound.param[8:], None, None), values))
                yield Bound(name, _with(bound.type, values))


def is_unseen(t: Type) -> bool:
    """Whether *t* is a type known by its name alone, which may be another one's alias."""
    return t is not None and t[0] == "x" and t[1].startswith(_UNSEEN_NAME)


def element(t: Type) -> Type:
    """What a container that is only known by its name holds: ``List<T>``, ``Map<K, T>``."""
    if t is None or t[0] != "x" or not 0 < len(t[2]) < 3:
        return None
    held = t[2][-1]
    return held if held is None or held[0] != "x" or not held[1].startswith("#") else None


def pointed(t: Type) -> Type:
    """What a pointer or an array *t* holds, None for anything else."""
    t = bare(t)
    return t[1] if t is not None and t[0] == "a" else None


def lvalue(t: Type) -> Type:
    """*t* as a name of it gives it: what a ``T&&`` is called by is no ``&&`` itself."""
    return None if t is None else ("&", t[1] if t[0] == "&" else t, "&")


def around(space: str) -> Iterator[str]:
    """*space* and the namespaces it is in, the global one last."""
    space = space.partition("@")[0]
    while space and space != GLOBAL:
        yield space
        space = space.rpartition("::")[0]
    yield GLOBAL


def _shared(a: str, b: str) -> str:
    """The innermost namespace that *a* and *b* are both in."""
    held = set(around(b))
    return next(space for space in around(a) if space in held)


class Names:
    def __init__(
        self, index: Index, reach: Callable[[str], frozenset[str]],
        linked: Callable[[str], str | None], flag: Callable[[str], bool | None],
        apart: Callable[[str, str], bool], together: Callable[[str, str], bool],
        included: Callable[[str], Sequence[str]],
    ) -> None:  # fmt: skip
        self.index = index
        self._reached = reach
        #: Whether every known build defines a name from outside, None where none says so.
        self._flag = flag
        #: Whether the second file is a test, a mock or the like that the first is not built with.
        self._apart = apart
        self._joined = together
        #: The files that the includes of a file name, in the order they are written in.
        self._included = included
        #: The body that a declaration in a header is paired with, by its symbol.
        self.linked = linked
        #: What evaluates an expression outside any body (``decltype``, ``auto x = ..``).
        self.evaluate: Callable[[Any, Place, Mapping[str, Type]], Type] = lambda _e, _p, _v: None

    def _reach(self, path: str) -> frozenset[str]:
        """The files that the includes of *path* lead to."""
        self.index.log.ask(("reach", path))
        return self._reached(path)

    def sees(self, path: str, other: str) -> bool:
        return other == path or other.startswith(LIBRARY) or other in self._reach(path)

    def strange(self, path: str, member: MemberInfo) -> bool:
        """Whether *member* is of a test or a mock that the shipped file *path* does not include."""
        other = member.place.path
        return self._apart(path, other) and not self._together(path, other)

    def mixed(self, paths: Collection[str]) -> bool:
        """Whether some of *paths* are shipped and some stand in for them in tests."""
        return any(self._apart(a, b) for a in paths for b in paths)

    def _together(self, path: str, other: str) -> bool:
        """Whether *path*, or a file that includes it, includes *other*."""
        self.index.log.ask(("with", path))
        return self._joined(path, other)

    # -- Namespaces --------------------------------------------------------------

    def _spaced(self, name: str) -> dict[str, tuple[TypeInfo, ...]]:
        """The namespaces that declare *name*, by their full name."""

        def compute() -> dict[str, tuple[TypeInfo, ...]]:
            found: dict[str, list[TypeInfo]] = {}
            for info in self.index.declaring(name):
                if info.kind == "namespace":
                    found.setdefault(info.name, []).append(info)
            return {space: tuple(infos) for space, infos in found.items()}

        return self.index.answer(("spaced", name), compute, {})

    def in_space(self, space: str, name: str, path: str) -> tuple[MemberInfo, ...]:
        """What the namespace *space* holds as *name*, seen from the file *path*."""

        def compute() -> tuple[MemberInfo, ...]:
            library = self.index.types.get(f"{LIBRARY}|{space}")
            infos = self._spaced(name).get(space, ())
            reach = self._reach(path) if infos else frozenset()
            seen = [i for i in infos if i.fragments[0].path in reach or i.fragments[0].path == path]
            seen += [library] if library is not None else []
            return tuple(m for info in seen for m in self.index.own(info, name))

        return self.index.answer_in(path, ("in", path, space, name), compute, ())

    def is_space(self, space: str) -> bool:
        """Whether a namespace of that full name is opened anywhere."""
        return space in (GLOBAL, STD) or any(
            info.kind == "namespace" for info in self.index.declared(space, 0)
        )

    def _first_space(self, spaces: Sequence[str], path: str) -> str | None:
        """The first of *spaces* that there is, before all one that *path* sees opened."""
        held = [space for space in spaces if self.is_space(space)]
        for space in held if len(held) > 1 else ():
            infos = self.index.declared(space, 0)
            if space == GLOBAL or any(
                i.kind == "namespace" and self.sees(path, i.fragments[0].path) for i in infos
            ):
                return space
        return held[0] if held else None

    def macros(self, name: str, path: str, line: int | None = None) -> tuple[MemberInfo, ...]:
        """The macros *name* that stand at *line* of *path*, at its end where none is given."""
        said = [m for m in self.in_space(GLOBAL, name, path) if m.decl.kind in ("macro", "undef")]
        here = [m for m in said if m.place.path == path and (line is None or m.decl.line <= line)]
        if here:
            return self._standing(here)
        # What is included stands before the call.
        files = dict.fromkeys(m.place.path for m in said if m.place.path != path)
        left = {}
        for f in files:
            held = [m for m in said if m.place.path == f]
            # ``#define X .. / #include "table.h" / #undef X``: the table reads the macro.
            within = path != f and self.sees(f, path)
            left[f] = tuple(m for m in held if m.decl.kind == "macro") if within else self._standing(held)
        gone = [f for f in files if not left[f]]
        return tuple(m for f in files for m in left[f] if not self._taken_back(path, f, gone))

    def _taken_back(self, path: str, defining: str, gone: Sequence[str]) -> bool:
        """Whether one of the files *gone*, which take a macro back, comes after the file
        *defining* it for *path*: as *path* includes them, or by what they include."""
        order = self._included(path) if gone else ()
        return any(
            order.index(g) > order.index(defining)
            if g in order and defining in order
            else self.sees(g, defining)
            for g in gone
        )

    @staticmethod
    def _standing(said: Sequence[MemberInfo]) -> tuple[MemberInfo, ...]:
        """What is left of the ``#define`` and ``#undef`` lines *said* of one file."""
        last = max((m.decl.line for m in said if m.decl.kind == "undef"), default=-1)
        return tuple(m for m in said if m.decl.kind == "macro" and m.decl.line > last)

    def pasted(self, member: MemberInfo) -> tuple[int, int] | None:
        """Which parameter of *member* is a macro that stands for any number of them, and
        the fewest arguments it takes."""

        def compute() -> tuple[int, int] | None:
            for i, param in enumerate(member.decl.params):
                ref = param.type
                if param.name or ref is None or ref[0] != "n" or ref[2] is not None or ref[3] is not None:
                    continue
                macros = self.macros(ref[1], member.place.path)
                if any("object" in m.decl.mods for m in macros):
                    return i, int(any("many" in m.decl.mods for m in macros))
            return None

        if all(p.name for p in member.decl.params):
            return None
        return self.index.answer(("pasted", member.id), compute, None)

    def _from_space(
        self, space: str, name: str, at: Place, kinds: frozenset[str], depth: int = 0
    ) -> tuple[Hit, ...]:
        """What *name* means in *space*, names it brings in included."""
        found = list(self._own(space, name, at, kinds, depth))
        if found or depth > _MAX_USING:
            return tuple(found)
        all_opened = self._opened(space, at.path)
        # Hundreds may be open: only those that have the name or open more are asked.
        having = (self._spaced(name), self._spaced("*")) if all_opened else ()
        for opened in all_opened:
            if any(opened in held for held in having) or f"{LIBRARY}|{opened}" in self.index.types:
                found += self._from_space(opened, name, at, kinds, depth + 1)
        return _once(found)

    def _own(
        self, space: str, name: str, at: Place, kinds: frozenset[str], depth: int = 0
    ) -> tuple[Hit, ...]:
        """What *space* itself has as *name*, brought in by a ``using a::b;`` or not."""
        found: list[Hit] = []
        for member in self.in_space(space, name, at.path):
            if "hidden" in member.decl.mods:
                continue
            if member.decl.kind == "using" and member.decl.kind in kinds:
                found += self._brought(member, kinds, depth)
            elif member.decl.kind in kinds:
                found.append(Hit(member, {}, 0))
        return tuple(found)

    def _opened(self, space: str, path: str) -> tuple[str, ...]:
        """The namespaces that ``using namespace`` opens in *space* for the file *path*."""

        def compute() -> tuple[str, ...]:
            found: dict[str, None] = {}
            for member in self.in_space(space, "*", path):
                opened = self._written_space(member.decl.ret, space, tuple(found), path)
                if opened is not None and opened != space:
                    found[opened] = None
            return tuple(found)

        return self.index.answer_in(path, ("opened", path, space), compute, ())

    def _levels(self, at: Place) -> tuple[tuple[str, tuple[str, ...]], ...]:
        """The namespaces around *at*, innermost first, each with the opened ones whose
        names read as its own: those it is the innermost namespace around both of."""
        spaces = tuple(self.spaces(at))

        def compute() -> tuple[tuple[str, tuple[str, ...]], ...]:
            found: dict[str, dict[str, None]] = {space: {} for space in spaces}
            pending = [(spaces[0], t[1]) for t in at.receivers if t is not None]
            pending += [(space, o) for space in spaces for o in self._opened(space, at.path)]
            seen = set(pending)
            for space, opened in pending:
                found.setdefault(_shared(space, opened), {})[opened] = None
                more = [(space, o) for o in self._opened(opened, at.path) if (space, o) not in seen]
                seen.update(more)
                pending += more
            return tuple((space, tuple(o for o in found[space] if o != space)) for space in spaces)

        plain = tuple((space, ()) for space in spaces)
        return self.index.answer_in(at.path, ("levels", at.path, spaces, at.receivers), compute, plain)

    def _brings(self, spaces: Sequence[str], name: str) -> Iterator[str]:
        """Those of *spaces* that may have *name*: hundreds can be open."""
        held = self._spaced(name) if spaces else ()
        for space in spaces:
            if space in held or f"{LIBRARY}|{space}" in self.index.types:
                yield space

    def _written_space(self, ref: TRef, space: str, opened: tuple[str, ...], path: str) -> str | None:
        """The namespace *ref* names in *space*, where *opened* are open already."""
        names: list[str] = []
        while ref is not None and ref[0] == "n":
            names.append(ref[1])
            ref = ref[3]
        written = "::".join(reversed(names))
        inside = [written if outer == GLOBAL else f"{outer}::{written}" for outer in (*around(space), *opened)]
        return self._first_space(inside, path) or (written if written.startswith("std::") else None)

    def _brought(self, member: MemberInfo, kinds: frozenset[str], depth: int) -> tuple[Hit, ...]:
        """What ``using a::b;`` brings in."""
        ref = member.decl.ret
        if ref is None or ref[0] != "n" or depth > _MAX_USING:
            return ()
        at = self.outside(member)
        if member.owner is not None and member.owner.kind != "namespace":
            at = member.place
        scope = self.entity(ref[3], at) if ref[3] is not None else ("ns", GLOBAL)
        return self.of_scope(scope, ref[1], at, kinds, depth + 1).hits

    def of_scope(
        self, scope: Type, name: str, at: Place, kinds: frozenset[str], depth: int = 0,
        written: TRef = None,
    ) -> Found:  # fmt: skip
        """What ``scope::name`` can mean. *written*: the scope as the code has it."""
        if scope is None or is_unseen(scope):
            return Found(self._from_ending(written, name, at, kinds), True)
        if scope[0] != "ns":
            found = self.members(scope, name)
            return Found(tuple(h for h in found.hits if h.member.decl.kind in kinds), found.unseen)
        hits = self._from_space(scope[1], name, at, kinds, depth)
        if not hits and scope[1] not in (STD, GLOBAL) and not scope[1].startswith("std::"):
            # A namespace that a macro opens is no node: what is in it reads as global.
            hits = self._from_space(GLOBAL, name, at, kinds, depth)
        if not hits and kinds is TYPES:
            hits = self._defined((scope[1],), name, at) if self._ahead((scope[1],), name, at) else ()
        elif not hits and scope[1] != GLOBAL:
            hits = self._by_header((scope[1],), name, at)
        return Found(hits)

    def _from_ending(self, scope: TRef, name: str, at: Place, kinds: frozenset[str]) -> tuple[Hit, ...]:
        """What *name* is in the one namespace in reach whose full name ends in *scope*: a
        macro may have opened the ones around it."""
        if scope is None or scope[0] != "n" or scope[3] is not None:
            return ()
        ending = f"::{scope[1]}"
        spaces = [s for s in self._spaced(name) if s.endswith(ending) and self.in_space(s, name, at.path)]
        return self._from_space(spaces[0], name, at, kinds) if len(spaces) == 1 else ()

    @staticmethod
    def outside(member: MemberInfo) -> Place:
        """The place of *member* of a namespace."""
        info = member.owner
        if info is None or info.kind != "namespace":
            return member.place
        return replace(member.place, owner=None, space=info.name)

    # -- Names ---------------------------------------------------------------------

    def classes(self, at: Place) -> Iterator[Type]:
        """The classes around *at* as their members see them, innermost first."""
        info = at.owner
        while info is not None and info.kind != "namespace":
            t = self.target(info) if info.kind == "impl" else self.index.instance(info)
            if info.kind == "impl":
                info = self.index.info(t) if t is not None and t[0] == "c" else None
                if info is not None:
                    yield t
                    info = info.outer
                continue
            yield t
            info = info.outer

    def spaces(self, at: Place) -> Iterator[str]:
        """The namespaces around *at*, innermost first."""
        seen: set[str] = set()
        info = at.owner
        if info is not None and info.kind == "namespace":
            starts = [info.name]
        elif info is not None and info.kind == "impl":
            t = self.target(info)
            held = self.index.info(t) if t is not None and t[0] == "c" else None
            starts = [held.space if held is not None else t[1] if t is not None and t[0] == "ns" else GLOBAL]
            starts.append(info.space)
        else:
            starts = [at.space]
        for start in starts:
            for space in around(start):
                if space not in seen and space != GLOBAL:
                    seen.add(space)
                    yield space
        yield GLOBAL

    def target(self, info: TypeInfo) -> Type:
        """The class or namespace an ``impl`` belongs to."""

        def compute() -> Type:
            path, line, decl = info.fragments[0]
            params = {p[2]: p for p in info.all_params if p is not None}
            return self.entity(decl.target, Place(path, line, decl.space, None, params))

        return self.index.answer(("target", info.key), compute, None)

    def lookup(self, name: str, at: Place, kinds: frozenset[str]) -> Found:
        """What the free *name* means at *at*."""
        owner = at.owner.key if at.owner is not None else None
        key = ("lookup", at.path, owner, at.space, name, kinds is TYPES, at.receivers)

        def compute() -> Found:
            unseen = False
            for t in self.classes(at):
                found = self.members(t, name)
                hits = tuple(h for h in found.hits if h.member.decl.kind in kinds)
                if hits and not self._in_open_base(t, hits[0]):
                    return Found(hits)
                unseen = unseen or found.unseen
            for space, opened in self._levels(at):
                hits = self._own(space, name, at, kinds)
                if all(h.member.decl.kind in FUNCTIONS for h in hits):
                    # Functions of one name compete, wherever each is brought in from.
                    more = [h for o in self._brings(opened, name) for h in self._from_space(o, name, at, kinds)]
                    functions = [h for h in more if h.member.decl.kind in FUNCTIONS]
                    hits = _once((*hits, *(functions if hits else more)))
                if hits:
                    return Found(hits, unseen)
            return Found(self._astray(name, at, kinds), unseen)

        return self.index.answer_in(at.path, key, compute, _NOTHING)

    def _in_open_base(self, t: Type, hit: Hit) -> bool:
        """Whether *hit* is in a base of *t* that depends on a type parameter, where a name
        written alone is not looked for."""
        if not hit.depth:
            return False
        bases = self.index.ancestors(t).chain
        return any(b.info is hit.member.owner and is_loose(b.type) for b in bases)

    def _astray(self, name: str, at: Place, kinds: frozenset[str]) -> tuple[Hit, ...]:
        """What the one namespace in reach that declares *name* holds: a macro may have
        opened it around *at*, too. A type may be declared where only its users look."""
        if kinds is not TYPES and name in SPEC.builtin_calls:
            return ()
        held = self._spaced(name)
        if held and kinds is TYPES and self._space(name, at) is not None:
            return ()
        in_reach = ([m for m in self.in_space(s, name, at.path) if m.decl.kind in kinds] for s in held)
        found = list(filter(None, in_reach))
        if len(found) == 1:
            return tuple(Hit(m, {}, 0) for m in found[0] if m.decl.kind != "using")
        if found:
            return ()
        if kinds is not TYPES:
            return self._by_header(self.spaces(at), name, at) or self._by_includer(held, name, at)
        if not self._ahead(held, name, at):
            return ()
        around_it = (self._defined((space,), name, at) for space in self.spaces(at))
        return next(filter(None, around_it), ()) or self._defined(held, name, at)

    def _by_header(self, spaces: Iterable[str], name: str, at: Place) -> tuple[Hit, ...]:
        """The function *name* that a source file defines whose header *at* includes, where
        that header declares it in a way nobody could read."""
        for space in spaces:
            held = [
                m
                for info in self._spaced(name).get(space, ())
                for m in self.index.own(info, name)
                if m.decl.kind == "function" and "static" not in m.decl.mods and not self.strange(at.path, m)
            ]
            files = {m.place.path for m in held}
            if len(files) == 1 and self._shares_header(files.pop(), at.path):
                return tuple(Hit(m, {}, 0) for m in held)
        return ()

    def _by_includer(self, spaces: Iterable[str], name: str, at: Place) -> tuple[Hit, ...]:
        """The macro or function *name* of the one file that has it and includes *at*, as the
        user of a table of macro calls does. A header counts on what is included before it:
        there it may also be the header beside it, where a file includes both."""
        held = [m for s in spaces for i in self._spaced(name).get(s, ()) for m in self.index.own(i, name)]
        held = [m for m in held if m.decl.kind in ("macro", "function") and not self.strange(at.path, m)]
        found = [m for m in held if self.sees(m.place.path, at.path)]
        if not found and _is_header(at.path) and len({m.place.path for m in held}) == 1:
            beside = PurePosixPath(at.path).parent
            found = [
                m for m in held if _is_header(m.place.path) and PurePosixPath(m.place.path).parent == beside
            ]
        # That a file uses a type of another is no include.
        found = [m for m in found if self._together(at.path, m.place.path)]
        return tuple(Hit(m, {}, 0) for m in found) if len({m.place.path for m in found}) == 1 else ()

    def _shares_header(self, source: str, path: str) -> bool:
        stem = PurePosixPath(source).stem
        both = self._reach(source) & self._reach(path)
        return any(PurePosixPath(p).stem == stem for p in both if p != source)

    def _only_special(self, spaces: Iterable[str], name: str, args: Any, at: Place) -> Type:
        """The specialisation ``name<args>`` of a template that is declared, but not defined."""
        if args is None:
            return None

        def compute(space: str) -> dict[tuple[Type, ...], str]:
            found: dict[tuple[Type, ...], str] = {}
            for member in self.in_space(space, name, at.path):
                if member.decl.kind != "special" or member.decl.value is None or member.owner is None:
                    continue
                info = self.index.types.get(f"{member.owner.key}.{member.decl.value[0]}")
                if info is None or info.all_params:
                    continue
                path, line, decl = info.fragments[0]
                if decl.target is not None:
                    given = self._arguments(decl.target[2], self.index._inside(info, path, line))
                    found.setdefault(given, info.key)
            return found

        for space in spaces:
            key = ("only", at.path, space, name)
            held = self.index.answer_in(at.path, key, lambda space=space: compute(space), {})
            if held and (made := held.get(self._arguments(args, at))) is not None:
                return ("c", made, ())
        return None

    def _ahead(self, spaces: Iterable[str], name: str, at: Place) -> bool:
        """Whether *at* sees ``class name;`` in one of *spaces*, without what defines it."""
        return any(m.decl.kind == "forward" for s in spaces for m in self.in_space(s, name, at.path))

    def is_ahead(self, name: str, at: Place) -> bool:
        """Whether *name* is a class that *at* only sees declared."""
        return self._ahead(self.spaces(at), name, at)

    def _defined(self, spaces: Iterable[str], name: str, at: Place) -> tuple[Hit, ...]:
        """The one type *name* that *spaces* hold in any file."""
        infos = [i for space in spaces for i in self._spaced(name).get(space, ())]
        held = [m for i in infos for m in self.index.own(i, name) if m.decl.kind in ("type", "alias")]
        held = [m for m in held if not self.strange(at.path, m)]
        if len(held) > 1 and at.owner is not None:
            # Two programs have one each: the one that the bodies of the class around see.
            users = {i.fragments[0].path for i in self.index.impls(at.owner.name)}
            users = {u for u in users if self.sees(u, at.path)}
            held = [m for m in held if any(self.sees(u, m.place.path) for u in users)]
        return (Hit(held[0], {}, 0),) if len(held) == 1 else ()

    # -- Types ---------------------------------------------------------------------

    def read(self, ref: TRef, at: Place) -> Type:
        """The type *ref* writes, read at *at*."""
        if ref is None:
            return None
        kind = ref[0]
        if kind == "n":
            t = self.entity(ref, at)
            return None if t is not None and t[0] == "ns" else t
        if kind == "prim":
            return primitive(ref[1])
        if kind == "arr":
            return ("a", self.read(ref[1], at))
        if kind == "const":
            t = self.read(ref[1], at)
            return t if t is None or t[0] in ("k", "&") else ("k", t)
        if kind == "ref":
            t = self.read(ref[1], at)
            return t if t is None else ("&", t[1], "&") if t[0] == "&" else ("&", t, ref[2])
        if kind == "fn":
            return ("f", tuple(self.read(p, at) for p in ref[1]), self.read(ref[2], at), False, None)
        if kind == "val":
            return ("x", f"#{ref[1]}", ())
        if kind == "local":
            return self._instance(f"{at.path}|{ref[2]}.{ref[1]}" + (f"`{ref[3]}" if ref[3] else ""), None, at)
        if kind == "decltype":
            return self.evaluate(ref[1], at, {})
        if kind == "pack":
            return self.read(ref[1], at)
        return None

    def entity(self, ref: TRef, at: Place) -> Type:
        """The type a name writes, or ``("ns", path)`` for a namespace."""
        if ref is None:
            return None
        if ref[0] == "root":
            return ("ns", GLOBAL)
        if ref[0] != "n":
            return self.read(ref, at)
        _, name, args, qualifier = ref
        if qualifier is None:
            return self._plain_entity(name, args, at)
        scope = self.entity(qualifier, at)
        if scope is None:
            return None
        if scope[0] in ("v", "p"):
            return ("p", scope, None, name)
        if scope[0] == "x":
            return ("x", f"{scope[1]}::{name}", self._arguments(args, at))
        t = bounded(self._meant(self.of_scope(scope, name, at, TYPES).hits, name, args, at))
        if scope[0] == "ns":
            return t or self._space_entity(scope, name, args, at)
        return ("p", scope, None, name) if t is None and is_loose(scope) else t

    def _plain_entity(self, name: str, args: Any, at: Place) -> Type:
        """The same for a *name* with nothing in front of it."""
        if name in at.params:
            # None for a name the body gives to a type nobody knows.
            return at.params[name]
        t = bounded(self._meant(self.lookup(name, at, TYPES).hits, name, args, at))
        t = t or self._only_special(self.spaces(at), name, args, at) or self._space(name, at)
        if t is not None:
            return t
        return ("x", name, ()) if name in _BUILT_IN else self._unseen(name, args, at)

    def _space_entity(self, scope: tuple[Any, ...], name: str, args: Any, at: Place) -> Type:
        """What *name* is in the namespace *scope* where no type of it has that name."""
        t = self._only_special((scope[1],), name, args, at)
        if t is not None:
            return t
        if any(m.decl.kind == "inline" for m in self.in_space(scope[1], name, at.path)):
            return scope
        inner = name if scope[1] == GLOBAL else f"{scope[1]}::{name}"
        if self.is_space(inner):
            return ("ns", inner)
        if not inner.startswith("std::"):
            return None
        # Known by its name alone.
        return ("x", name, ()) if name in _BUILT_IN else ("x", inner, self._arguments(args, at))

    def is_declared(self, name: str) -> bool:
        """Whether the repo declares *name* anywhere, in reach or not."""

        def compute() -> bool:
            held = (m for i in self.index.declaring(name) for m in self.index.own(i, name))
            # What a ``using a::b;`` brings in is declared where it comes from.
            return any(m.decl.kind not in ("forward", "using") for m in held)

        return self.index.answer(("is declared", name), compute, True)

    def _unseen(self, name: str, args: Any, at: Place) -> Type:
        if name in _PLAIN:
            # A macro in front of it made it look like a class.
            return primitive(name)
        # A lone letter is a type parameter the parser lost.
        if len(name) == 1 or self.is_declared(name):
            return None
        return ("x", _UNSEEN_NAME + _SAME_TYPE.get(name, name), self._arguments(args, at))

    def _space(self, name: str, at: Place) -> Type:
        """The namespace the free *name* means."""
        inner: list[str] = []
        for space, opened in self._levels(at):
            if any(m.decl.kind == "inline" for m in self.in_space(space, name, at.path)):
                return ("ns", self._first_space(inner, at.path) or space)
            inner += [name if outer == GLOBAL else f"{outer}::{name}" for outer in (space, *opened)]
        found = self._first_space(inner, at.path)
        return ("ns", found) if found is not None else None

    def _arguments(self, args: Any, at: Place) -> tuple[Type, ...]:
        return tuple(self.read(a, at) for a in args or ())

    def _meant(self, hits: tuple[Hit, ...], name: str, args: Any, at: Place) -> Type:
        """The one type among *hits*."""
        if len(hits) < 2 or args is not None or any(h.bindings for h in hits):
            return self._picked(hits, name, args, at)
        owner = at.owner.key if at.owner is not None else None
        key = ("meant", at.path, owner, tuple(h.member.id for h in hits))
        # ``False`` stands for none: an answer of None would be worked out again.
        found = self.index.answer_in(at.path, key, lambda: self._picked(hits, name, None, at) or False, False)
        return found or None

    def _picked(self, hits: tuple[Hit, ...], name: str, args: Any, at: Place) -> Type:
        if len(hits) > 1:
            own = [h for h in hits if h.member.place.path == at.path]
            hits = tuple(own) or hits
        # Each ``#if`` arm may name another one: only a build tells which.
        found = {self.typed(hit, args, at) for hit in hits}
        if len(found) > 1 and (read := tuple(h for h in hits if self._is_read(h.member))):
            hits, found = read, {self.typed(hit, args, at) for hit in read}
        if len(found) == 1:
            return found.pop()
        return _of_arms(hits, found) if len({h.member.place.path for h in hits}) == 1 else None

    def _is_read(self, member: MemberInfo, usual: bool = False) -> bool:
        """Whether a build can read the ``#if`` arm that *member* is in. *usual*: a build
        that defines no name but those the repo does."""
        for mod in member.decl.mods:
            if mod.startswith("if "):
                name = mod[3:].lstrip("!")
                given = self._flag(name)
                if given is None and usual and not name.startswith("_") and name not in _COMPILERS:
                    given = False
                if given is False and any(
                    m.decl.kind == "macro" for i in self.index.declaring(name) for m in self.index.own(i, name)
                ):
                    given = None
                if given is not None and given is mod.startswith("if !"):
                    return False
        return True

    def typed(self, hit: Hit, args: Any, at: Place) -> Type:
        """The type a member of a scope names, with the written template arguments *args*."""
        member = hit.member
        decl = member.decl
        if decl.kind == "type":
            assert member.owner is not None and decl.value is not None
            inner, arity = decl.value
            key = f"{member.owner.key}.{inner}" + (f"`{arity}" if arity else "")
            t = self._instance(key, args, at)
            info = self.index.types.get(key)
            outer = info.outer if info is not None else None
            if t is not None and outer is not None and outer.all_params and hit.bindings:
                count = len(outer.all_params)
                fixed = tuple(substitute(p, hit.bindings) for p in outer.all_params)
                t = ("c", key, fixed + t[2][count:])
            return t
        if decl.kind == "inline":
            return None
        if decl.kind != "alias":
            return None
        t = self._aliased(member)
        if t is None or t[0] == "ns":
            return t
        t = self.applied(t, hit.bindings)
        if decl.tparams:
            given = self._filled(member.params, decl.bounds, self._arguments(args, at), args, member.place)
            t = self.applied(t, given)
        return t

    def _aliased(self, member: MemberInfo) -> Type:
        def compute() -> Type:
            at = member.place
            if member.owner is not None and member.owner.kind == "namespace":
                at = self.outside(member)
            ref = member.decl.ret
            return bounded(self.entity(ref, at) if ref is not None and ref[0] == "n" else self.read(ref, at))

        return self.index.answer(("aliased", member.id), compute, None)

    def _instance(self, key: str, args: Any, at: Place) -> Type:
        """The class *key* with the written arguments *args*, None where none are."""
        info = self.index.types.get(key)
        if info is None:
            return None
        self.index.log.ask(info.asked)
        if not info.all_params:
            return ("c", key, ())
        outer = info.all_params[: len(info.all_params) - len(info.params)]
        if args is None:
            for t in self.classes(at):
                if t is not None and t[1] == key:
                    return t
            if not info.params:
                return ("c", key, outer)
        decl = info.fragments[0].decl
        place = self.index._inside(info, *info.fragments[0][:2])
        given = self._filled(
            info.params, decl.bounds, self._arguments(args, at), args, place, known=args is not None
        )
        return ("c", key, outer + tuple(given.get(p) for p in info.params))

    def _filled(
        self, params: tuple[Type, ...], bounds: Any, args: tuple[Type, ...], written: Any,
        place: Place, known: bool = True,
    ) -> dict[Any, Type]:  # fmt: skip
        """What the template arguments *args* fix *params* to, defaults included."""
        packs, defaults = marked(bounds, "..."), marked(bounds, "=")
        open_ended = any(a is not None and a[0] == "pack" for a in written or ())
        given: dict[Any, Type] = {}
        for i, param in enumerate(params):
            assert param is not None
            if param[2] in packs:
                rest = args[i:]
                whole = len(rest) == 1 and open_ended
                given[param] = rest[0] if whole else None if open_ended else ("t", rest, ())
                break
            if i < len(args) and not (open_ended and i == len(args) - 1):
                given[param] = args[i]
            elif known and param[2] in defaults and not open_ended:
                given[param] = self.applied(self.read(defaults[param[2]], place), given)
            else:
                given[param] = None
        return given

    # -- Substitution ----------------------------------------------------------------

    def applied(self, t: Type, bindings: Mapping[Any, Type]) -> Type:
        """*t* with *bindings* put in, and the members of what they are looked up."""
        if t is None or not bindings:
            return t
        return self._settled(substitute(t, bindings))

    def _settled(self, t: Type) -> Type:
        if t is None or not _depends(t):
            return t
        if t[0] == "p":
            return t if t[1] == _EITHER else self._settled_part(t)
        made = rebuilt(t, self._settled)
        if made is None or made[0] not in ("&", "k") or made[1] is None:
            return made
        inner = made[1]
        if made[0] == "&" and inner[0] == "&":
            both = made[2] == "&&" and inner[2] == "&&"
            return ("&", inner[1], "&&" if both else "&")
        return inner if made[0] == "k" and inner[0] in ("&", "k") else made

    def _settled_part(self, t: tuple[Any, ...]) -> Type:
        """The type that ``T::name`` is, once what stands for ``T`` is known."""
        _, of, _, name = t
        base = bare(self._settled(of))
        if base is None:
            return None
        if base[0] in ("v", "p"):
            return ("p", base, None, name)
        if base[0] == "x":
            return ("x", f"{base[1]}::{name}", ())
        if base[0] != "c":
            return None
        if is_loose(base) and self.shape(base) is None:
            return ("p", base, None, name)
        info = self.index.types.get(base[1])
        assert info is not None
        path, line, _ = info.fragments[0]
        hits = self.of_scope(base, name, self.index._inside(info, path, line), TYPES).hits
        return self._meant(hits, name, None, Place(path, line, info.space))

    # -- Classes -----------------------------------------------------------------------

    def shape(self, t: Type) -> Shape | None:
        """What a class type is made from: the template or the specialisation that fits.
        None where that depends on an argument nobody knows."""
        if t is None or t[0] != "c":
            return None
        info = self.index.info(t)
        if info is None:
            return None
        if not t[2]:
            return Shape(info, {})
        special = self._specials(info)
        if special and t[2] != info.all_params and not _outside_its_class(t[2]):
            found = self.index.answer(("fitting", t), lambda: self._fitting(t, special), None)
            if found is not None:
                return found if found[0] is not None else None
        return Shape(info, dict(zip(info.all_params, t[2], strict=False)))

    def _specials(self, info: TypeInfo) -> tuple[TypeInfo, ...]:
        """The specialisations of the class template *info*."""

        def compute() -> tuple[TypeInfo, ...]:
            found = []
            plain = info.name
            holders = [info.outer] if info.outer is not None else []
            if info.outer is None:
                library = self.index.types.get(f"{LIBRARY}|{info.space}")
                holders += self._spaced(plain).get(info.space, ())
                holders += [library] if library is not None else []
            for holder in holders:
                for member in self.index.own(holder, plain):
                    if member.decl.kind == "special" and member.decl.value is not None:
                        if not info.library and not self.sees(member.place.path, info.fragments[0].path):
                            # One of a template of the same name in another program.
                            continue
                        name, arity = member.decl.value
                        made = self.index.types.get(f"{holder.key}.{name}" + (f"`{arity}" if arity else ""))
                        found += [made] if made is not None else []
            return tuple(found)

        return self.index.answer(("specials", info.key), compute, ()) if info.params else ()

    def _whole(self, info: TypeInfo, special: tuple[TypeInfo, ...]) -> dict[tuple[Type, ...], TypeInfo]:
        """The ones of *special* without a parameter of their own, by what they are for."""
        found: dict[tuple[Type, ...], TypeInfo] = {}
        for one in special:
            if not one.all_params:
                wanted = self._wanted(info, one)
                found.setdefault(tuple(wanted.get(p) for p in info.params), one)
        return found

    def _wanted(self, info: TypeInfo, one: TypeInfo) -> dict[Any, Type]:
        """What the specialisation *one* stands for in the place of the parameters of *info*."""
        path, line, decl = one.fragments[0]
        at = self.index._inside(one, path, line)
        assert decl.target is not None
        written = decl.target[2]
        return self._filled(info.params, info.fragments[0].decl.bounds, self._arguments(written, at), written, at)

    def _fitting(self, t: tuple[Any, ...], special: tuple[TypeInfo, ...]) -> Any:
        best: tuple[int, Shape] | None = None
        info = self.index.types[t[1]]
        given = t[2][len(info.all_params) - len(info.params) :]
        whole = self.index.answer(("whole", info.key), lambda: self._whole(info, special), {}).get(given)
        if whole is not None and None not in given:
            return Shape(whole, {})
        for one in special:
            wanted = self._wanted(info, one)
            bindings: dict[Any, Type] = {}
            fits: bool | None = True
            weight = 0
            for param, arg in zip(info.params, given, strict=False):
                pattern = wanted.get(param)
                same = self.unify(pattern, arg, bindings, one.key, exact=True)
                if same is False:
                    fits = False
                    break
                fits = fits if same else None
                weight += _weight(pattern, one.key)
            if fits is False:
                continue
            if fits is None:
                return (None,)
            if best is None or weight > best[0]:
                best = weight, Shape(one, bindings)
        return best[1] if best is not None else None

    def unify(
        self, wanted: Type, t: Type, bindings: dict[Any, Type], owner: str, exact: bool = False
    ) -> bool | None:
        """Whether *t* is a *wanted*, fixing the parameters of *owner* in *bindings*. None
        where that is not known."""
        if wanted is None:
            return None
        if wanted[0] == "v" and wanted[1] == owner:
            return _fix(wanted, t, bindings)
        if t is None:
            return None
        if wanted == t:
            return True
        if wanted[0] == "k" and not exact:
            return self.unify(wanted[1], t[1] if t[0] == "k" else t, bindings, owner)
        if wanted[0] == "p" or t[0] in ("v", "p"):
            return None
        if t[0] == "k" and not exact:
            return self.unify(wanted, t[1], bindings, owner)
        return self._unify_parts(wanted, t, bindings, owner, exact)

    def _unify_parts(
        self, wanted: tuple[Any, ...], t: tuple[Any, ...], bindings: dict[Any, Type], owner: str, exact: bool
    ) -> bool | None:
        if wanted[:2] != t[:2] and (is_unseen(wanted) or is_unseen(t)):
            return None
        if _differ(wanted, t):
            return False
        if wanted[0] == "f" and (wanted[1] is None or t[1] is None):
            return None
        mine, theirs = tuple(parts(wanted)), tuple(parts(t))
        if len(mine) != len(theirs):
            return False
        result: bool | None = True
        for a, b in zip(mine, theirs, strict=True):
            one = self.unify(a, b, bindings, owner, exact)
            if one is False:
                return False
            result = result if one else None
        return result

    def ancestors(self, t: Type) -> Ancestors:
        """*t* and its bases, level by level."""
        chain: list[Ancestor] = []
        seen: set[Any] = set()
        level: list[Type] = [t]
        depth, unseen = 0, False
        while level and len(chain) < _MAX_ANCESTORS:
            above: list[Type] = []
            for one in level:
                if one in seen:
                    continue
                seen.add(one)
                shape = self.shape(one)
                if shape is None:
                    unseen = True
                    continue
                chain.append(Ancestor(one, shape.info, depth))
                above += [self.applied(b, shape.bindings) for b in self._bases(shape.info)]
            level = above
            depth += 1
        return Ancestors(tuple(chain), unseen or bool(level))

    def _bases(self, info: TypeInfo) -> tuple[Type, ...]:
        def compute() -> tuple[Type, ...]:
            path, line, decl = info.fragments[0]
            at = replace(self.index._inside(info, path, line), owner=info.outer)
            return tuple(None if b is not None and b[0] == "pack" else bare(self.read(b, at)) for b in decl.bases)

        if not info.fragments[0].decl.bases:
            return ()
        return self.index.answer(("bases", info.key), compute, (None,))

    def members(self, t: Type, name: str) -> Found:
        """What the class *t* has as *name*: the first of itself and its bases hides the rest."""
        if t is None or t[0] != "c":
            return _UNSEEN if t is None or t[0] in ("v", "p", "x") else _NOTHING

        def compute() -> Found:
            chain = self.index.ancestors(t)
            hits: list[Hit] = []
            level = -1
            for found, info, depth in chain.chain:
                if hits and depth > level:
                    break
                if info is None:
                    return _UNSEEN
                held = self.index.own(info, name) or self._by_macro(info, name)
                if not held:
                    continue
                shape = self.shape(found)
                if shape is None:
                    return _UNSEEN
                for member in held:
                    if member.decl.kind == "using":
                        hits += self._inherited(member, shape, name)
                    elif member.decl.kind == "forward":
                        hits += self._defined_outside(info, name)
                    elif member.decl.kind != "special":
                        hits.append(Hit(member, shape.bindings, depth))
                level = depth
            return Found(_once(hits), chain.unseen or any(i is not None and i.library for _, i, _ in chain.chain))

        return self.index.answer(("members", t, name), compute, _UNSEEN)

    def _by_macro(self, info: TypeInfo, name: str) -> Sequence[MemberInfo]:
        """The types *name* that the macros in the class *info* declare."""
        expanded = self.index.own(info, EXPANDS)
        if not expanded:
            return ()

        def compute() -> dict[str, tuple[MemberInfo, ...]]:
            found: dict[str, dict[TRef, MemberInfo]] = {}
            for call in expanded:
                for named, ref in self._expanded(call):
                    known = found.setdefault(named, {})
                    if ref not in known:
                        alias = Member(named, "alias", ret=ref, line=call.decl.line)
                        id_ = f"{info.key}::{named}#macro{len(known)}"
                        known[ref] = replace(call, decl=alias, known_id=id_)
            return {named: tuple(known.values()) for named, known in found.items()}

        return self.index.answer(("by macro", info.key), compute, {}).get(name, ())

    def _expanded(self, call: MemberInfo) -> Iterator[tuple[str, TRef]]:
        """The types that the macro *call* names, and those the macros in it do."""
        pending = [(str(_name_of(call.decl.ret)), tuple(p.type for p in call.decl.params), 0)]
        for macro_name, given, depth in pending:
            macros = self.macros(macro_name, call.place.path, call.decl.line)
            for bound in _filled_in(macros, given):
                name = _name_of(bound.type)
                if bound.param != "()":
                    yield bound.param, bound.type
                elif name and bound.type is not None and depth < _MAX_USING:
                    pending.append((name, bound.type[2], depth + 1))

    def _defined_outside(self, owner: TypeInfo, name: str) -> tuple[Hit, ...]:
        """The nested type ``struct A::B { };`` that *owner* only declares."""
        found = []
        for info in self.index.impls(owner.name):
            t = self.target(info)
            if t is not None and t[1] == owner.key:
                found += [Hit(m, {}, 0) for m in self.index.own(info, name) if m.decl.kind == "type"]
        return tuple(found) if len(found) == 1 else ()

    def _inherited(self, member: MemberInfo, shape: Shape, name: str) -> tuple[Hit, ...]:
        ref = member.decl.ret
        if ref is None or ref[3] is None:
            return ()
        base = self.applied(self.entity(ref[3], member.place), shape.bindings)
        return self.members(bare(base), name).hits

    # -- Values and signatures --------------------------------------------------------------

    def signature(self, member: MemberInfo) -> tuple[tuple[Type, ...], Type]:
        """The parameter types and the return type of *member*."""

        def compute() -> tuple[tuple[Type, ...], Type]:
            decl = member.decl
            at = self.outside(member)
            params = tuple(self.read(p.type, at) for p in decl.params)
            ret = self.read(decl.ret, at)
            if decl.value is not None and decl.kind in FUNCTIONS:
                named = {p.name: t for p, t in zip(decl.params, params, strict=True) if p.name}
                ret = deduced(decl.ret, self.evaluate(decl.value, at, named))
            return params, ret

        unknown = ((None,) * len(member.decl.params), None)
        return self.index.answer(("sig", member.id), compute, unknown)

    def held(self, hits: Sequence[Hit]) -> Type:
        """The type of the variable, field or enumerator that *hits* declare, once in each
        ``#if`` arm."""
        found = {self._held(hit) for hit in hits}
        return found.pop() if len(found) == 1 else None

    def _held(self, hit: Hit) -> Type:
        member = hit.member

        def compute() -> Type:
            at = self.outside(member)
            if member.decl.value is not None:
                return deduced(member.decl.ret, self.evaluate(member.decl.value, at, {}))
            return bounded(self.read(member.decl.ret, at))

        t = self.index.answer(("held", member.id), compute, None)
        return self.applied(t, hit.bindings)

    def takes_the_same(self, a: MemberInfo, b: MemberInfo) -> bool:
        """Whether *a* and *b* have the same parameters. A type nobody knows is the same
        where it is written the same."""
        types = zip(self.signature(a)[0], self.signature(b)[0], a.decl.params, b.decl.params, strict=True)
        return all(_is_one_type(p, q, x.type, y.type) for p, q, x, y in types)

    # -- Bodies ------------------------------------------------------------------------------

    def body(self, member: MemberInfo, path: str) -> tuple[MemberInfo, ...]:
        """The definitions of a function that *member* only declares, itself where it is one,
        for a call in the file *path*. A mock stands in for the body in its own program only."""
        if "declared" not in member.decl.mods:
            return (member,)
        bodies = self.index.answer(("body", member.id), lambda: self._bodies(member), ())
        if self._apart(path, member.place.path):
            return bodies
        return tuple(m for m in bodies if not self._apart(path, m.place.path))

    def _bodies(self, member: MemberInfo) -> tuple[MemberInfo, ...]:
        owner = member.owner
        assert owner is not None
        found = self._same_parameters(owner, member)
        if len(found) > 1 and len({m.place.path for m in found}) == 1:
            # One for each ``#if`` arm, as a stub for a build without the feature.
            found = tuple(m for m in found if self._is_read(m, usual=True)) or found
        return self._linked(found, member.place.path) if owner.kind == "namespace" else found

    def _same_parameters(self, owner: TypeInfo, member: MemberInfo) -> tuple[MemberInfo, ...]:
        """The bodies whose parameters are those of *member*, the general one of a template."""
        same = self._alike(owner, member)
        # One of two that are declared may have no body, as a pure virtual one.
        if len(same) > 1 or (same and (owner.kind == "namespace" or self._has_twin(owner, member))):
            params, _ = self.signature(member)
            same = [(m, fixed) for m, fixed in same if self._agrees(params, m, fixed)]
        if len(same) > 1:
            same = [(m, fixed) for m, fixed in same if self.takes_the_same(member, m) or fixed] or same
            # ``template <> void A<int>::f()`` stands in for the body for one argument only.
            same = [(m, f) for m, f in same if all(t and t[0] == "v" for t in f.values())] or same
        return tuple(m for m, _ in same)

    def _alike(self, owner: TypeInfo, member: MemberInfo) -> list[tuple[MemberInfo, dict[Any, Type]]]:
        """The functions with a body, written outside *owner*, that may be its *member*."""
        on = ON_OBJECT.intersection(member.decl.mods)
        return [
            (m, fixed)
            for m, fixed in self._written_apart(owner, member.name)
            if m.decl.kind in ("function", member.decl.kind)
            and "declared" not in m.decl.mods
            and len(m.decl.params) == len(member.decl.params)
            and ON_OBJECT.intersection(m.decl.mods) == on
        ]

    def _has_twin(self, owner: TypeInfo, member: MemberInfo) -> bool:
        """Whether *owner* declares two of the name of *member* with as many parameters."""
        count = len(member.decl.params)
        return sum(len(m.decl.params) == count for m in self.index.own(owner, member.name)) > 1

    def _agrees(self, params: tuple[Type, ...], member: MemberInfo, fixed: dict[Any, Type]) -> bool:
        """Whether *member*, for the class with the parameters *fixed*, may take *params*."""
        others = self.signature(member)[0]
        return all(agrees_apart(substitute(p, fixed), q) for p, q in zip(params, others, strict=True))

    def _linked(self, members: tuple[MemberInfo, ...], path: str) -> tuple[MemberInfo, ...]:
        """Those functions of a namespace that a declaration in *path* may mean."""
        return tuple(
            m
            for m in members
            if self.sees(m.place.path, path) and (m.place.path == path or "static" not in m.decl.mods)
        )

    def _written_apart(self, owner: TypeInfo, name: str) -> list[tuple[MemberInfo, Mapping[Any, Type]]]:
        """The functions *name* defined for *owner* apart from it, and what their
        ``template <..>`` calls its parameters."""
        found: list[tuple[MemberInfo, Mapping[Any, Type]]] = []
        if owner.kind == "namespace":
            for info in self._spaced(name).get(owner.name, ()):
                found += [(m, {}) for m in self.index.own(info, name)]
            for info in self.index.impls(owner.name.rpartition("::")[2]):
                if self.target(info) == ("ns", owner.name):
                    found += [(m, {}) for m in self.index.own(info, name)]
            return found
        plain = owner.fragments[0].decl
        head = plain.target[1] if plain.target is not None and "special" in owner.mods else owner.name
        for info in self.index.impls(head):
            t = self.target(info)
            shape = self.shape(t)
            held = self.index.info(t) if shape is None else shape.info
            if held is owner and t is not None:
                fixed = shape.bindings if shape is not None else {}
                found += [(m, fixed) for m in self.index.own(info, name)]
        return found


def _is_header(path: str) -> bool:
    return PurePosixPath(path).suffix.lower().startswith((".h", ".i", ".t"))


def _is_one_type(a: Type, b: Type, written: TRef, other: TRef) -> bool:
    """Whether the parameters *a* and *b*, so written, are the same. Two pointers to types
    nobody knows are no more alike than the types."""
    (around, mine), (outside, theirs) = _unwrapped(a), _unwrapped(b)
    if is_unseen(mine) and is_unseen(theirs):
        return around == outside and _is_one_unseen(mine, theirs)
    if any(t is None or is_unseen(t) for t in (mine, theirs)):
        return unscoped(_not_const(written)) == unscoped(_not_const(other))
    return agrees_apart(a, b)


def _is_one_unseen(a: Any, b: Any) -> bool:
    """The same for two types known by their names, which may leave namespaces out."""
    short, long = sorted((a[1][1:].split("::"), b[1][1:].split("::")), key=len)
    same = long[-len(short) :] == short and len(a[2]) == len(b[2])
    return same and all(map(agrees_apart, a[2], b[2]))


def _unwrapped(t: Type) -> tuple[tuple[str, ...], Type]:
    """The pointers and references around a type, and the type."""
    around = []
    t = t[1] if t is not None and t[0] == "k" else t
    while t is not None and t[0] in ("&", "k", "a"):
        around.append(t[2] if t[0] == "&" else t[0])
        t = t[1]
    return tuple(around), t


def _not_const(ref: TRef) -> TRef:
    """*ref* without ``const`` on the value itself, which makes no other function."""
    return ref[1] if ref is not None and ref[0] == "const" else ref


def unscoped(ref: TRef) -> TRef:
    """*ref* without the scopes in front of its names: they depend on where it stands."""
    if ref is None or not isinstance(ref, tuple):
        return ref
    if ref[0] == "n":
        return ("n", ref[1], ref[2] and tuple(map(unscoped, ref[2])), None)
    return tuple(unscoped(part) if isinstance(part, tuple) and part[:1] != () else part for part in ref)


def deduced(written: TRef, value: Type) -> Type:
    """What a type written with ``auto`` is for a *value*."""
    if written is None or written[0] == "auto":
        return bare(value)
    if written[0] == "const":
        t = deduced(written[1], value)
        return t if t is None or t[0] == "k" else ("k", t)
    if written[0] == "ref":
        if value is None:
            return None
        inner = value[1] if value[0] == "&" else value
        if written[1] is not None and written[1][0] == "const" and inner is not None and inner[0] != "k":
            inner = ("k", inner)
        return ("&", inner, "&")
    if written[0] == "arr":
        return bare(value)
    return None


def _outside_its_class(args: tuple[Type, ...]) -> bool:
    """Whether *args* are the parameters that a member defined outside the class gives it."""
    return all(a is not None and a[0] == "v" and ".impl#" in a[1] for a in args)


def _once(hits: Iterable[Hit]) -> tuple[Hit, ...]:
    """*hits* with each member once."""
    found: dict[str, Hit] = {}
    for hit in hits:
        found.setdefault(hit.member.id, hit)
    return tuple(found.values())


def _depends(t: Type) -> bool:
    """Whether *t* has a part that :meth:`Names._settled` changes."""
    if t is None:
        return False
    if t[0] == "p":
        return True
    if t[0] in ("&", "k") and t[1] is not None and t[1][0] in ("&", "k"):
        return True
    return any(map(_depends, parts(t)))


def is_loose(t: Type) -> bool:
    """Whether *t* has a part that depends on a type parameter."""
    return any(True for _ in parameters_in(t))


def _weight(t: Type, owner: str) -> int:
    """How special a pattern is: how many of its parts are written out."""
    if t is None or (t[0] == "v" and t[1] == owner):
        return 0
    return 1 + sum(_weight(part, owner) for part in parts(t))


def _of_arms(hits: tuple[Hit, ...], found: set[Type]) -> Type:
    """The type of a name that the ``#if`` arms of one file give to all of *found*."""
    ours = {t for t in found if t is not None and t[0] == "c" and not t[1].startswith(LIBRARY)}
    if len(ours) == 1:
        # The others are no class of the repo: a call on one leads out of it.
        return ours.pop()
    plain = {bare(t) for t in found}
    if len(plain) == 1 and (t := plain.pop()) is not None:
        # By value here, by reference there: both take the same.
        return ("&", ("k", t), "&")
    # One and the same type wherever it is written, and not known more than that.
    return ("p", _EITHER, None, hits[0].member.id)


def marked(bounds: Iterable[Bound], mark: str) -> dict[str, TRef]:
    """What the *bounds* with *mark* in front of the parameter say of it."""
    return {b.param[len(mark) :]: b.type for b in bounds if b.param.startswith(mark)}


def _fix(param: tuple[Any, ...], t: Type, bindings: dict[Any, Type]) -> bool | None:
    """Fix *param* to *t* in *bindings*, or say whether *t* is what it is fixed to."""
    known = bindings.get(param)
    if known is None:
        bindings[param] = t
    if t is None:
        return None
    return known is None or known == t


def _differ(a: tuple[Any, ...], b: tuple[Any, ...]) -> bool:
    """Whether two types cannot be the same, whatever their parts are."""
    if a[0] != b[0]:
        return True
    return (a[0] in ("c", "x") and a[1] != b[1]) or (a[0] == "&" and a[2] != b[2])


def agrees_apart(a: Type, b: Type) -> bool:
    """Whether the parameters *a* and *b* can be the same, whatever their own parameters
    are called."""
    a, b = (t[1] if t is not None and t[0] == "k" else t for t in (a, b))
    if a is None or b is None or a == b or is_unseen(a) or is_unseen(b):
        return True
    if a[0] in ("v", "p") or b[0] in ("v", "p"):
        return a[0] in ("v", "p") and b[0] in ("v", "p")
    if _differ(a, b):
        return False
    left, right = tuple(parts(a)), tuple(parts(b))
    return len(left) == len(right) and all(map(agrees_apart, left, right))

