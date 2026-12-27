"""What a name of a Swift file means outside its bodies: modules and their types.

A file sees every file of its own module and of those it imports. Which declaration of
several with one name it means is its ranking's to say (:data:`Rank`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from ...frontend import LIBRARY, Place
from ...index import Index, MemberInfo, TypeInfo
from .foreign import FOREIGN

#: How directly the first path sees what the second one declares, lowest first, None for
#: not at all.
Rank = Callable[[str, str], int | None]

#: The rank of what a module declares that is not imported, behind the library's own names.
FAR = 20

#: The rank of what another language declares, behind everything of Swift.
_ABROAD = 30

#: The module a file is in, None where nothing says.
ModuleOf = Callable[[str], str | None]

_OF_FILE = frozenset({"private", "fileprivate"})


def names_a_type(name: str) -> bool:
    """Whether *name* is written as those of types are."""
    return name.lstrip("_")[:1].isupper()


def path_of(found: MemberInfo | TypeInfo) -> str:
    return found.fragments[0].path if isinstance(found, TypeInfo) else found.place.path


class Names:
    def __init__(self, rank: Rank, modules: Iterable[str], module_of: ModuleOf) -> None:
        self._rank = rank
        self._module_of = module_of
        self.modules = frozenset(modules)
        self._types: dict[str, list[TypeInfo]] | None = None

    def sees(self, path: str, it: MemberInfo | TypeInfo) -> int | None:
        """How directly the file *path* sees *it*, None where it does not."""
        other = path_of(it)
        if other == path or it.library:
            return 0 if other == path else 9
        if other == FOREIGN:
            return _ABROAD
        mods = it.mods if isinstance(it, TypeInfo) else it.decl.mods
        if isinstance(it, MemberInfo) and it.owner is not None and it.owner.kind == "impl":
            mods = (*mods, *it.owner.mods)
        return self._rank(path, other) if _OF_FILE.isdisjoint(mods) else None

    def is_far(self, path: str, it: MemberInfo) -> bool:
        """Whether *it* is of a module that the file *path* neither is in nor imports."""
        rank = self.sees(path, it)
        return rank is not None and rank >= FAR

    def of_module(self, name: str, module: str, index: Index) -> tuple[TypeInfo, ...]:
        """The types ``module.name``."""
        index.log.ask(("type", name))
        held = self._declared(index).get(name, ())
        return tuple(t for t in held if self._module_of(path_of(t)) == module)

    def types(self, name: str, at: Place, index: Index) -> tuple[TypeInfo, ...]:
        """The types *name* that no other type holds, those the file sees best."""

        def compute() -> tuple[TypeInfo, ...]:
            index.log.ask(("type", name))
            return self._nearest(self._declared(index).get(name, ()), at.path)

        found = index.answer(("sw type", at.path, name), compute, ())
        local = [t for t in found if "local" in t.mods and t.fragments[0].decl.line <= at.line]
        return (local[-1],) if local else tuple(t for t in found if "local" not in t.mods)

    def _nearest(self, held: Iterable[TypeInfo], path: str) -> tuple[TypeInfo, ...]:
        if path.startswith(LIBRARY):
            return tuple(t for t in held if t.library)
        ranked = [(rank, t) for t in held if (rank := self.sees(path, t)) is not None]
        best = min((rank for rank, _ in ranked), default=0)
        return tuple(t for rank, t in ranked if rank == best)

    def _declared(self, index: Index) -> dict[str, list[TypeInfo]]:
        """Every type that stands outside of others, by its name."""
        if self._types is None:
            self._types = {}
            for info in index.types.values():
                if info.outer is None and info.kind not in ("impl", "package"):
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
