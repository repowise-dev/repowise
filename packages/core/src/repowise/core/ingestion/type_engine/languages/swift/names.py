"""What a name of a Swift file means outside its bodies: modules and their types.

A file sees every file of its own module and of those it imports. Which declaration of
several with one name it means is its ranking's to say (:data:`Rank`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any, Protocol

from ....parser.flow.swift import IN_BLOCK, LOCAL
from ...frontend import LIBRARY, Place
from ...index import Index, MemberInfo, TypeInfo
from .foreign import FOREIGN

#: How directly the first path sees what the second one declares, lowest first, None for
#: not at all.
Rank = Callable[[str, str], int | None]

#: The rank of what the file's own module declares, and of what one declares that it imports.
OWN, IMPORTED = 1, 2
#: The rank of what a module declares that is not imported, behind the library's own names.
FAR = 20

#: The rank of a file nobody knows the target of, and of what another language declares:
#: that a bridging header or the like hands to the file, and that an import brings.
NEAR, BRIDGED, ABROAD = 3, 10, 30


class Modules(Protocol):
    #: The names of the repo's modules and of all that are imported.
    names: frozenset[str]

    def is_of(self, path: str, name: str) -> bool:
        """Whether a file is in a module *name*."""

    def is_shown(self, importer: str, candidate: str, mods: Iterable[str]) -> bool:
        """Whether the module of the file *candidate* shows *importer* what it declares
        with the modifiers *mods*."""


_OF_FILE = frozenset({"private", "fileprivate"})
_ACCESS = _OF_FILE | {"internal", "package", "public", "open"}


def names_a_type(name: str) -> bool:
    """Whether *name* is written as those of types are."""
    return name.lstrip("_")[:1].isupper()


def shared_folders(one: str, other: str) -> int:
    """How many folders two paths start with together."""
    count = 0
    for a, b in zip(one.split("/"), other.split("/"), strict=False):
        if a != b:
            break
        count += 1
    return count


def path_of(found: MemberInfo | TypeInfo) -> str:
    return found.fragments[0].path if isinstance(found, TypeInfo) else found.place.path


def _access(it: MemberInfo) -> Iterable[str]:
    """The modifiers that say who sees the member *it*."""
    owner = it.owner
    if owner is None:
        return it.decl.mods
    if owner.kind == "impl":
        # What an extension says is for the members that do not say it themselves.
        return it.decl.mods if not _ACCESS.isdisjoint(it.decl.mods) else (*it.decl.mods, *owner.mods)
    if owner.kind == "protocol" or "case" in (it.decl.kind, *it.decl.mods):
        # As open as the type itself.
        return owner.mods
    return it.decl.mods


class Names:
    def __init__(self, rank: Rank, modules: Modules) -> None:
        self._rank = rank
        self._modules = modules
        self.modules = modules.names
        self._types: dict[str, list[TypeInfo]] | None = None
        #: The types declared in bodies, by file and name, then by the mark of the body.
        self._locals: dict[tuple[str, str], dict[str, list[TypeInfo]]] = {}

    def sees(self, path: str, it: MemberInfo | TypeInfo) -> int | None:
        """How directly the file *path* sees *it*, None where it does not."""
        other = path_of(it)
        if other == path or it.library:
            return 0 if other == path else 9
        rank = self._rank(path, other)
        if rank is None:
            return None
        mods = it.mods if isinstance(it, TypeInfo) else _access(it)
        if not _OF_FILE.isdisjoint(mods):
            return None
        return rank if self._modules.is_shown(path, other, mods) else None

    def is_far(self, path: str, it: MemberInfo | TypeInfo) -> bool:
        """Whether *it* is of a module that the file *path* neither is in nor imports."""
        other = path_of(it)
        if other == path or it.library:
            return False
        rank = self._rank(path, other)
        return rank is not None and rank >= FAR

    def hides_library(self, path: str, it: TypeInfo) -> bool:
        """Whether *it* stands for the name even where a library the file *path* imports has
        such a type: as one of its own module, as far as anybody can tell."""
        return self.sees(path, it) != IMPORTED and not self.is_far(path, it)

    def of_module(self, name: str, module: str, path: str, index: Index) -> tuple[TypeInfo, ...]:
        """The types ``module.name`` as the file *path* writes it."""
        index.log.ask(("type", name))
        held = self._declared(index).get(name, ())
        return self._nearest((t for t in held if self._modules.is_of(path_of(t), module)), path)

    def types(self, name: str, at: Place, index: Index) -> tuple[TypeInfo, ...]:
        """The types *name* that no other type holds, those the file sees best."""

        def compute() -> tuple[TypeInfo, ...]:
            index.log.ask(("type", name))
            return self._nearest(self._declared(index).get(name, ()), at.path)

        near, hides = self._local(name, at, index) if at.space.startswith(LOCAL) else ((), False)
        return near if hides else (*near, *index.answer(("sw type", at.path, name), compute, ()))

    def _local(self, name: str, at: Place, index: Index) -> tuple[tuple[TypeInfo, ...], bool]:
        """The types *name* of the bodies around *at*, up to one that hides all others. One
        in a block of its body does not: *at* may be behind the block."""
        self._declared(index)
        scope = at.space.partition("#")[0]
        held = self._locals.get((at.path, name), {}) if self._locals else {}
        found: list[TypeInfo] = []
        while scope:
            found += held.get(scope, ())
            if any(IN_BLOCK not in t.mods for t in held.get(scope, ())):
                return tuple(found), True
            scope = scope.rpartition("/")[0]
        return tuple(found), False

    def _nearest(self, held: Iterable[TypeInfo], path: str) -> tuple[TypeInfo, ...]:
        if path.startswith(LIBRARY):
            return tuple(t for t in held if t.library)
        ranked = [(rank, t) for t in held if (rank := self.sees(path, t)) is not None]
        best = min((rank for rank, _ in ranked), default=0)
        if best == NEAR:
            # A class a header hands over from beside the file, or one of Swift further off.
            near = [(shared_folders(path, path_of(t).removeprefix(f"{FOREIGN}/")), t) for r, t in ranked if r in (NEAR, BRIDGED)]
            most = max(shared for shared, _ in near)
            if all(r == BRIDGED for r, t in ranked if (most, t) in near):
                best = BRIDGED
        nearest = [t for rank, t in ranked if rank == best]
        if len(nearest) > 1 and best == NEAR:
            # Of the file's own module there is one for each target or platform.
            shared = [shared_folders(path, path_of(t).removeprefix(f"{FOREIGN}/")) for t in nearest]
            nearest = [t for t, count in zip(nearest, shared, strict=True) if count == max(shared)]
        return tuple(nearest)

    def _declared(self, index: Index) -> dict[str, list[TypeInfo]]:
        """Every type that stands outside of others and of bodies, by its name."""
        if self._types is None:
            self._types = {}
            for info in index.types.values():
                if info.outer is not None or info.kind in ("impl", "package"):
                    continue
                if info.space:
                    at = self._locals.setdefault((path_of(info), info.name), {})
                    at.setdefault(info.space.partition("#")[0], []).append(info)
                else:
                    self._types.setdefault(info.name, []).append(info)
        return self._types

    def members(self, name: str, path: str, index: Index) -> tuple[tuple[int, MemberInfo], ...]:
        """The functions and variables *name* outside any type, with how directly the file
        *path* sees each."""

        def compute() -> tuple[tuple[int, MemberInfo], ...]:
            held: list[Any] = []
            for info in (*index.declaring(name), *self._of_library(name, index)):
                if info.kind == "package":
                    held += index.own(info, name)
            ranked = [(rank, m) for m in held if (rank := self.sees(path, m)) is not None]
            return tuple(sorted(ranked, key=lambda one: one[0]))

        return index.answer(("sw free", path, name), compute, ())

    @staticmethod
    def _of_library(name: str, index: Index) -> Iterable[TypeInfo]:
        info = index.types.get(f"{LIBRARY}|<file>")
        return (info,) if info is not None and name in info.members else ()
