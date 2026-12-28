"""What a name of a Kotlin file means outside its bodies: packages, imports and types.

A type or a package's function is found by its full name. Several files can declare one
full name (``expect`` and ``actual``, two modules, a test's copy): which of them a file
means is its ranking's to say (:data:`Rank`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
from typing import Any, NamedTuple

from ...frontend import LIBRARY, Place
from ...index import Index, MemberInfo, TypeInfo
from ...neighbours import NEIGHBOUR
from ...types import Type, substitute
from .known import DEFAULT_SPACES, library_key

#: How directly the first path sees what the second one declares, lowest first, None for
#: not at all. The last argument: it is an ``expect`` declaration.
Rank = Callable[[str, str, bool], int | None]
#: Whether the first path sees what the second one declares at all.
Sees = Callable[[str, str], bool]

#: A script is compiled on its own: nothing but its imports is in its scope. That of a
#: build sees its build logic too.
_SCRIPT = ".kts"
_BUILD_SCRIPT = ".gradle.kts"
#: The highest rank of what stands in the source set of the file itself.
_OWN_SET = 1


class Level(NamedTuple):
    """What one name means in one of a file's scopes."""

    members: tuple[MemberInfo, ...] = ()
    types: tuple[TypeInfo, ...] = ()
    #: The full name an import gives that nothing read declares.
    outside: str | None = None
    #: Whether the name itself is imported.
    explicit: bool = False
    #: Whether an import names it in a type of the repo that does not show it.
    unread: bool = False


def full_name(info: TypeInfo) -> str:
    """``a.b.Outer.Inner``, the same in every file that declares it."""
    return info.key.partition("|")[2]


def is_expect(member: MemberInfo | TypeInfo) -> bool:
    mods = member.mods if isinstance(member, TypeInfo) else member.decl.mods
    owner = member.outer if isinstance(member, TypeInfo) else member.owner
    return "expect" in mods or (owner is not None and is_expect(owner))


def path_of(found: MemberInfo | TypeInfo) -> str:
    return found.fragments[0].path if isinstance(found, TypeInfo) else found.place.path


class Names:
    def __init__(self, rank: Rank, sees: Sees) -> None:
        self._rank = rank
        self._sees = sees
        self._library_names: dict[str, list[Any]] | None = None
        self._spaces: frozenset[str] | None = None
        self._local: dict[str, dict[str, list[TypeInfo]]] = {}

    # -- What a package holds ----------------------------------------------

    def declared(self, name: str, index: Index) -> dict[str, list[Any]]:
        """Every declaration *name* outside a type, by its package."""

        def compute() -> dict[str, list[Any]]:
            index.log.ask(("type", name))
            found: dict[str, list[Any]] = {}
            for info in index.declaring(name):
                if info.kind == "package":
                    found.setdefault(info.space, []).extend(index.own(info, name))
            for info in self._types(index).get(name, ()):
                if info.outer is None and not info.library:
                    found.setdefault(info.space, []).append(info)
            for space, held in self._library(index).get(name, ()):
                found.setdefault(space, []).append(held)
            return found

        return index.answer(("kt top", name), compute, {})

    def _types(self, index: Index) -> dict[str, list[TypeInfo]]:
        """Every type by its simple name, whatever its number of type parameters."""
        held: dict[str, list[TypeInfo]] | None = getattr(self, "_by_name", None)
        if held is None:
            held = self._by_name = {}
            for (name, _), types in index.named.each():
                held.setdefault(name, []).extend(types)
        return held

    def _library(self, index: Index) -> dict[str, list[Any]]:
        """What the bundled signatures declare outside a type: ``(package, it)``."""
        if self._library_names is None:
            held: dict[str, list[Any]] = {}
            for info in index.types.values():
                if not info.library or info.outer is not None:
                    continue
                if info.kind != "package":
                    held.setdefault(info.name, []).append((info.space, info))
                    continue
                for name, members in info.members.each():
                    held.setdefault(name, []).extend((info.space, m) for m in members)
            self._library_names = held
        return self._library_names

    def is_package(self, name: str, index: Index) -> bool:
        """Whether *name* is a package of the repo or the start of one."""
        if self._spaces is None:
            spaces: set[str] = set()
            for info in index.types.values():
                space = info.space
                while space and space not in spaces:
                    spaces.add(space)
                    space = space.rpartition(".")[0]
            self._spaces = frozenset(spaces)
        return name in self._spaces

    # -- What a file sees --------------------------------------------------

    def levels(self, name: str, at: Place, index: Index) -> tuple[Level, ...]:
        """What *name* means outside every type, the nearest scope first."""
        if at.path.startswith(LIBRARY):
            held = tuple(it for _, it in self._library(index).get(name, ()))
            return (_level(held),) if held else ()

        def compute() -> tuple[Level, ...]:
            return tuple(self._levels(name, at.path, at.space, index))

        return index.answer_in(at.path, ("kt scope", at.path, name), compute, ())

    def _levels(self, name: str, path: str, space: str, index: Index) -> Iterator[Level]:
        imports = [m.decl.value[1] for m in index.exported(path, name) if m.decl.value]
        if imports:
            held = [it for full in imports for it in self.named(full, path, index)]
            missing = [f for f in imports if not self.named(f, path, index)]
            unread = any(self._may_have(f.rpartition(".")[0], path, index) for f in missing)
            outside = missing[0] if missing and not unread else None
            yield _level(held, outside=outside, explicit=True)._replace(unread=unread)
        declared = self.declared(name, index)
        near = self._seen(declared.get(space, ()), path, index, imported=False)
        if not space:
            near = [it for it in near if self._is_beside(path, it)]
        if near:
            yield _level(near)
        if held := self._starred(name, path, space, index):
            yield _level(held)
        default = [it for s in DEFAULT_SPACES if s != space for it in declared.get(s, ())]
        if default:
            yield _level(default)

    def _starred(self, name: str, path: str, space: str, index: Index) -> list[Any]:
        """What the ``import a.b.*`` lines of the file *path* give as *name*."""
        declared, held = self.declared(name, index), []
        for star in (m.decl.value[1] for m in index.exported(path, "*") if m.decl.value):
            if star != space and star not in DEFAULT_SPACES:
                held += self._seen(declared.get(star, ()), path, index, imported=True)
                held += self._inside(star, name, path, index)
        return held

    def _seen(self, held: Iterable[Any], path: str, index: Index, *, imported: bool) -> list[Any]:
        """Those of *held*, declared outside types, that the file *path* can mean."""
        seen = []
        for it in held:
            library = it.library
            other = path_of(it)
            if not library and other != path:
                mods = it.mods if isinstance(it, TypeInfo) else it.decl.mods
                if "private" in mods or other.endswith(_SCRIPT):
                    continue
                if path.endswith(_SCRIPT) and not (imported or path.endswith(_BUILD_SCRIPT)):
                    continue
                if not self._sees(path, other):
                    continue
            seen.append(it)
        return self.nearest(seen, path)

    def _is_beside(self, path: str, it: MemberInfo | TypeInfo) -> bool:
        """Whether the file *path* and *it*, both without a package, are one program: the
        folder says so where no build does."""
        other = path_of(it)
        if it.library or path.endswith(_BUILD_SCRIPT):
            return True
        rank = self.rank(path, it)
        beside = other.rpartition("/")[0] == path.rpartition("/")[0]
        return beside or (rank is not None and rank <= _OWN_SET)

    def expected(self, member: MemberInfo, index: Index) -> list[MemberInfo]:
        """The ``expect`` declarations of the function *member*."""
        owner, name = member.owner, member.decl.name
        if owner is None:
            return []
        if owner.kind == "package":
            held = self.declared(name, index).get(owner.space, ())
            return [it for it in held if isinstance(it, MemberInfo) and "expect" in it.decl.mods]
        index.log.ask(("type", owner.name))
        full = full_name(owner)
        return [
            m
            for info in self._types(index).get(owner.name, ())
            if info is not owner and full_name(info) == full
            for m in index.own(info, name)
        ]

    def rank(self, path: str, it: MemberInfo | TypeInfo) -> int | None:
        other = path_of(it)
        return -1 if other == path or it.library else self._rank(path, other, is_expect(it))

    def nearest(self, held: Sequence[Any], path: str) -> list[Any]:
        """*held* with one type per full name, where one is nearer than the others."""
        types: dict[str, list[TypeInfo]] = {}
        for it in held:
            if isinstance(it, TypeInfo):
                types.setdefault(full_name(it), []).append(it)
        if all(len(same) == 1 for same in types.values()):
            return list(held)
        dropped: set[int] = set()
        for same in types.values():
            ranks = [r if (r := self.rank(path, it)) is not None else 99 for it in same]
            dropped.update(id(it) for it, r in zip(same, ranks, strict=True) if r > min(ranks))
        return [it for it in held if id(it) not in dropped]

    def named(self, full: str, path: str, index: Index) -> list[Any]:
        """What the full name *full* means, seen from the file *path*."""

        def compute() -> tuple[Any, ...]:
            space, _, name = full.rpartition(".")
            held = self._seen(self.declared(name, index).get(space, ()), path, index, imported=True)
            return tuple(held or self._inside(space, name, path, index))

        return list(index.answer_in(path, ("kt named", path, full), compute, ()))

    def _may_have(self, full: str, path: str, index: Index) -> bool:
        """Whether *full* is a type of the repo that may have more than was read of it."""
        if full.rpartition(".")[2][:1].islower():
            return False
        for info in self.named(full, path, index) if full else ():
            if isinstance(info, TypeInfo) and not info.library:
                chain = index.ancestors(index.instance(info))
                return chain.unknown or not chain.unseen
        return False

    def _inside(self, space: str, name: str, path: str, index: Index) -> list[Any]:
        """The *name* of the type or the object with the full name *space*."""
        if not space or space == name or space.rpartition(".")[2][:1].islower():
            return []
        held: list[Any] = []
        for around in self.named(space, path, index):
            if not isinstance(around, TypeInfo):
                continue
            index.log.ask(("type", name))
            held += nested(around, name)
            if around.kind in ("object", "companion"):
                held += _all_members(around, name, index)
            else:
                held += [m for m in index.own(around, name) if m.static is not False]
                for companion in companions(around):
                    held += _all_members(companion, name, index)
        return held

    # -- Types -------------------------------------------------------------

    def type(self, name: str, targs: tuple[Type, ...], at: Place, index: Index) -> Type:
        """The type a simple *name* means at *at*."""
        if name in at.params:
            return at.params[name]
        if name.startswith("kotlin."):
            key = library_key(name)
            info = index.types.get(f"{key}`{len(targs)}" if targs else key)
            return applied(info, targs, index) if info is not None else ("x", name, targs)
        around = self._around(name, at, index)
        if around is not None:
            return self.expanded(around, targs, index)
        for level in self.levels(name, at, index):
            if len(level.types) == 1:
                return self.expanded(level.types[0], targs, index)
            if level.types or level.unread:
                return None
            if level.outside is not None:
                return ("x", level.outside, targs)
        if any(not info.library for info in self._types(index).get(name, ())):
            # Declared in the repo, but not where this file looks.
            return None
        return ("x", name, targs)

    def _around(self, name: str, at: Place, index: Index) -> TypeInfo | None:
        """The type *name* that is one of those around *at*, or stands in one."""
        owner = at.owner
        if owner is not None:
            index.log.ask(("type", name))
        while owner is not None:
            if owner.name.partition("<")[0] == name and owner.kind != "package":
                return owner
            found = nested(owner, name) or self._local_types(owner, name, at.line)
            if found:
                return found[0]
            if owner.kind != "package" and any(f.decl.bases for f in owner.fragments):
                for _, info, _ in index.ancestors(index.instance(owner)).chain[1:]:
                    if info is not None and (found := nested(info, name)):
                        return found[0]
            owner = owner.outer
        return None

    def _local_types(self, owner: TypeInfo, name: str, line: int) -> list[TypeInfo]:
        """The class that a body of *owner* declares as *name*. Of several the nearest one
        before *line*, where the local class that asks starts."""
        held = self._local.get(owner.key)
        if held is None:
            held = self._local[owner.key] = {}
            for (inside, _), info in owner.nested.items():
                if "local" in info.mods and not inside.startswith("<"):
                    held.setdefault(inside.partition("<")[0], []).append(info)
        same = held.get(name, [])
        before = [info for info in same if info.fragments[0][1] <= line]
        return before[-1:] or same[:1]

    def expanded(self, info: TypeInfo, targs: tuple[Type, ...], index: Index) -> Type:
        """An instance of *info*, or of what the ``typealias`` *info* stands for."""
        if info.kind != "typealias":
            return applied(info, targs, index)

        def compute() -> Type:
            index.log.ask(info.asked)
            path, line, decl = info.fragments[0]
            params = {p[2]: p for p in info.params if p is not None}
            return index.resolve(decl.target, Place(path, line, info.space, info.outer, params))

        target: Type = index.answer(("kt alias", info.key), compute, None)
        given = targs if len(targs) == len(info.params) else (None,) * len(info.params)
        return substitute(target, dict(zip(info.params, given, strict=True)))

    def qualified(self, ref: tuple[Any, ...], targs: Any, at: Place, index: Index) -> Type:
        """The type ``a.b.Outer.Inner`` means."""
        _, name, _, before = ref
        parts = [name]
        while before is not None and before[0] == "n":
            parts.append(before[1])
            before = before[3]
        parts.reverse()
        # The first part is a type in scope, or the whole starts with a package.
        if parts[0][:1].isupper() or not self.is_package(parts[0], index):
            around = self.type(parts[0], (), at, index)
            for part in parts[1:]:
                info = index.info(around)
                if info is None:
                    full = ".".join(parts)
                    return ("x", full, targs) if around is not None and around[0] == "x" else None
                index.log.ask(("type", part))
                inside = nested(info, part)
                if not inside:
                    return None
                last = part is parts[-1]
                around = self.expanded(inside[0], targs if last else (), index)
            return around
        held = [t for t in self.named(".".join(parts), at.path, index) if isinstance(t, TypeInfo)]
        if len(held) == 1:
            return self.expanded(held[0], targs, index)
        return None if held else ("x", ".".join(parts), targs)


def applied(info: TypeInfo, targs: tuple[Type, ...], index: Index) -> Type:
    """An instance of *info* with the type arguments *targs*, unknown ones where they
    are not written."""
    params = index.parameters(info)
    if len(targs) != len(params):
        targs = (None,) * (len(params) - len(targs)) + targs if len(targs) < len(params) else ()
        targs = targs if len(targs) == len(params) else (None,) * len(params)
    return ("c", info.key, targs)


def nested(info: TypeInfo, name: str) -> list[TypeInfo]:
    """The type *name* that *info* itself holds."""
    if not info.nested:
        return []
    return [t for arity in range(6) if (t := info.nested.get((name, arity))) is not None]


def companions(info: TypeInfo) -> list[TypeInfo]:
    return [t for t in info.nested.values() if t.kind == "companion"] if info.nested else []


def _all_members(info: TypeInfo, name: str, index: Index) -> list[MemberInfo]:
    """The members *name* of the object *info*, those it inherits included."""
    return [hit.member for hit in index.members(index.instance(info), name).hits]


def _level(held: Iterable[Any], outside: str | None = None, explicit: bool = False) -> Level:
    held = list(dict.fromkeys(held))
    return Level(
        tuple(it for it in held if isinstance(it, MemberInfo)),
        tuple(it for it in held if isinstance(it, TypeInfo)),
        outside,
        explicit,
    )


def is_neighbour(info: TypeInfo) -> bool:
    """Whether *info* is declared in another language, known by name alone."""
    return NEIGHBOUR in info.mods
