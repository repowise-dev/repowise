"""The types Rust source writes: names, paths, ``dyn``, associated types."""

from __future__ import annotations

from typing import Any

from ...facts import TRef
from ...frontend import Place
from ...index import Index, TypeInfo
from ...types import NULL, Type, substitute
from .modules import PRIMITIVES, TYPES, Item, Modules
from .traits import Traits

#: Among the arguments of a type: those left out are inferred, not the defaults.
OPEN = ("open",)
_NAMED = ("assoc", "open")


class Written:
    def __init__(self, index: Index, modules: Modules, traits: Traits) -> None:
        self._index = index
        self._modules = modules
        self._traits = traits

    def read(self, ref: TRef, at: Place) -> Type:
        """The type *ref* writes, in a form only Rust has."""
        assert ref is not None
        match ref[0]:
            case "fn":
                params = tuple(self._index.resolve(p, at) for p in ref[1])
                return ("f", params, self._index.resolve(ref[2], at), False, None)
            case "never":
                return NULL
            case "as":
                return self._index.resolve(ref[1], at)
            case "dyn":
                read = (self._index.resolve(r, at) for r in ref[1])
                return next((t for t in read if t is not None), None)
        return None

    def named(self, ref: Any, at: Place) -> Type:
        """The type a name or a path means."""
        _, name, args, before = ref
        if before is None:
            if name in at.params and not self._is_associated(at.params[name]):
                return at.params[name]
            if name == "Self":
                return self._self(at.owner)
            if name in PRIMITIVES:
                return ("x", name, ())
        path: list[str] = [name]
        while before is not None and before[0] == "n":
            path.append(before[1])
            last, before = before, before[3]
        path.reverse()
        if before is not None:
            # ``<T as Trait>::Name``
            base = self._index.resolve(before[1], at)
            trait = self._index.resolve(before[2], at)
            return self._traits.project(base, trait, name) if len(path) == 1 else None
        if len(path) == 2 and (path[0] == "Self" or path[0] in at.params):
            return self._associated(self.named(last, at), name)
        return self.of_item(
            self._modules.path(tuple(path), self._modules.scope_of(at), TYPES), args, at
        )

    def _is_associated(self, param: Type) -> bool:
        """Whether *param* is an associated type of a trait, which only ``Self::`` names."""
        info = self._index.types.get(param[1]) if param is not None else None
        if param is None or info is None or info.kind != "trait":
            return False
        return any(m.decl.kind == "assoc" for m in self._index.own(info, param[2]))

    def _associated(self, base: Type, name: str) -> Type:
        if base is not None and base[0] == "v" and base[2] == "Self":
            # Inside a trait, its own associated types are its type parameters.
            info = self._index.types.get(base[1])
            if info is not None:
                own = next((p for p in info.params if p is not None and p[2] == name), None)
                if own is not None:
                    return own
        return self._traits.project(base, None, name)

    def _self(self, owner: TypeInfo | None) -> Type:
        if owner is None or owner.kind == "module":
            return None
        if owner.kind == "trait":
            return ("v", owner.key, "Self")
        return self._index.target(owner) if owner.kind == "impl" else self._index.instance(owner)

    def of_item(self, item: Item, args: tuple[TRef, ...], at: Place) -> Type:
        """The type *item* is when it is given *args*, None for one that is no type."""
        if item is None:
            return None
        if item[0] == "outside":
            given = tuple(self._index.resolve(a, at) for a in args if a and a[0] not in _NAMED)
            if item[1].endswith("::Result"):
                # What a crate calls so is the standard one with its own error.
                return ("c", self._traits.std("Result"), (*given, None, None)[:2])
            return ("x", item[1], given)
        if item[0] == "type":
            info = self._index.types[item[1]]
            self._index.log.ask(info.asked)
            return ("c", info.key, self._arguments(info.params, args, at))
        if item[0] != "alias":
            return None
        member = self._index.member(item[1])
        if member is None:
            return None
        target = self._index.written_return(member)
        if not member.decl.tparams:
            return target
        given = self._arguments(member.params, args, at)
        return self._traits.settled(
            substitute(target, dict(zip(member.params, given, strict=True)))
        )

    def _arguments(
        self, params: tuple[Type, ...], args: tuple[TRef, ...], at: Place
    ) -> tuple[Type, ...]:
        """*args* in the order of the type parameters *params*, the default for one left
        out, None where there is none."""
        own = [p for p in params if p is not None]
        given: dict[Any, Type] = {}
        named = {arg[1]: arg[2] for arg in args if arg is not None and arg[0] == "assoc"}
        written = [arg for arg in args if arg is None or arg[0] not in _NAMED]
        for place, param in enumerate(own):
            if place < len(written):
                given[param] = self._index.resolve(written[place], at)
            elif param[2] in named:
                given[param] = self._index.resolve(named[param[2]], at)
            elif OPEN not in args:
                default = self._index.bounds((*param[:2], f"={param[2]}"))
                # ``Rhs = Self`` is what the trait is asked of, which is not known here.
                if default and default[0] != (*param[:2], "Self"):
                    given[param] = substitute(default[0], given)
        return tuple(given.get(param) for param in own)
