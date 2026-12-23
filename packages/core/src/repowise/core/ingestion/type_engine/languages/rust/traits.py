"""Which ``impl`` a type has, and what its traits say of it.

The arguments of a trait are its type parameters and then its associated types, so an
``impl`` fixes both the same way. A type may hold variables of the body that is read
(:mod:`.inference`): they fit anything here and are bound there.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import NamedTuple

from ....parser.flow.rust import ALIAS
from ...index import Index, MemberInfo, TypeInfo
from ...types import Type, parts, rebuilt, substitute
from .modules import TYPES, Modules, Scope

Bindings = dict[Type, Type]

#: How deep one question about a trait may lead to others.
_MAX_DEPTH = 12
_MAX_STEPS = 8
#: Traits of the standard library that no ``derive`` and no blanket rule adds to a type,
#: so the ``impl`` declarations that are there tell whether one has them.
_CLOSED = frozenset(
    {"Deref", "FromIterator", "FromStr", "Future", "Index", "IntoIterator", "Iterator", "Read"}
    | {"Write", "BufRead", "Error"}
)


class Impl(NamedTuple):
    info: TypeInfo
    target: Type
    #: The trait with what the impl gives its associated types, None for an inherent one.
    trait: Type

    @property
    def is_blanket(self) -> bool:
        return self.target is not None and self.target[0] == "v"


class Pick(NamedTuple):
    """An item of a type or a trait that a name may mean."""

    member: MemberInfo
    #: What the type parameters of the impl and of the trait are, ``Self`` among them.
    bindings: Bindings
    trait: Type
    #: The type it was found on: the receiver, or what that points to.
    on: Type


def is_variable(t: Type) -> bool:
    """Whether *t* is a variable of the body that is read."""
    return t is not None and t[0] == "v" and t[1] == "?"


def _taking_self(members: tuple[MemberInfo, ...]) -> tuple[MemberInfo, ...]:
    return tuple(m for m in members if "self" in m.decl.mods)


class Traits:
    def __init__(self, index: Index, modules: Modules) -> None:
        self._index = index
        self._modules = modules
        self._std: dict[str, str] = {}
        self._depth = 0
        self._asking: set[tuple[Type, str]] = set()

    def std(self, name: str) -> str:
        """The key of a type or trait of the bundled signatures."""
        known = self._std.get(name)
        if known is None:
            item = self._modules.path(("::", "std", name), ("~", None), TYPES)
            known = self._std[name] = item[1] if item is not None and item[0] == "type" else ""
        return known

    # -- Impls -------------------------------------------------------------

    def trait_of(self, impl: TypeInfo) -> Type:
        """The trait of *impl* with its associated types filled in."""

        def compute() -> Type:
            written = self._index.bases(impl)
            trait = written[0] if written else None
            info = self._index.info(trait)
            if trait is None or info is None:
                return trait
            given = list(trait[2])
            for at, param in enumerate(info.params):
                if given[at] is None and param is not None:
                    held = [m for m in self._index.own(impl, param[2]) if m.decl.kind == "assoc"]
                    given[at] = self._index.written_return(held[0]) if held else None
            return ("c", info.key, tuple(given))

        return self._index.answer(("trait_of", impl.key), compute, None)

    def _impls(self, t: Type) -> tuple[Impl, ...]:
        """The impls that may be of *t*, whatever its arguments: its own, then blankets."""
        assert t is not None
        kind = _kind(t)

        def compute() -> tuple[Impl, ...]:
            names = self._names(t)
            own: list[Impl] = []
            blanket: list[Impl] = []
            for info in (i for name in (*names, "*") for i in self._index.impls(name)):
                target = self._index.target(info)
                if target is None:
                    continue
                traited = any(f.decl.bases for f in info.fragments)
                trait = self.trait_of(info) if traited else None
                if traited and trait is None:
                    continue
                if target[0] == "v":
                    blanket.append(Impl(info, target, trait))
                elif target[: len(kind)] == kind:
                    own.append(Impl(info, target, trait))
            return (*own, *blanket)

        return self._index.answer(("impls_of", *kind), compute, ())

    def _names(self, t: Type) -> list[str]:
        """The names an ``impl`` of *t* may be written on, those of its aliases too."""
        assert t is not None
        if t[0] == "a":
            return ["[]"]
        if t[0] not in ("c", "x"):
            return []
        names = [self._index.types[t[1]].name if t[0] == "c" else t[1].rpartition("::")[2]]
        for name in names:
            aliases = (i.name for i in self._index.derived(name) if i.kind == ALIAS)
            names += [alias for alias in aliases if alias not in names]
        return names

    def _declaring(self, t: Type, name: str) -> tuple[tuple[Impl, tuple[MemberInfo, ...]], ...]:
        """The impls that may be of *t* and give it a *name*, with what they or their
        trait declare under it."""
        kind = _kind(t)

        def compute() -> tuple[tuple[Impl, tuple[MemberInfo, ...]], ...]:
            found = []
            for impl in self._impls(t):
                held = self._named(impl.info, name)
                if not held and (info := self._index.info(impl.trait)) is not None:
                    held = self._named(info, name)
                if held:
                    found.append((impl, held))
            return tuple(found)

        return self._index.answer(("declaring", *kind, name), compute, ())

    def _named(self, info: TypeInfo, name: str) -> tuple[MemberInfo, ...]:
        return tuple(m for m in self._index.own(info, name) if m.decl.kind != "assoc")

    def _having(self, t: Type, trait: str) -> tuple[Impl, ...]:
        """The impls of *trait* that may be of *t*."""

        def compute() -> tuple[Impl, ...]:
            return tuple(i for i in self._impls(t) if i.trait and i.trait[:2] == ("c", trait))

        return self._index.answer(("having", *_kind(t), trait), compute, ())

    def _fits(self, impl: Impl, t: Type) -> Bindings | None:
        """What *impl*'s type parameters are for *t*, None where it is of another type."""
        found: Bindings = {}
        if not self.match(impl.target, t, impl.info.key, found):
            return None
        if impl.is_blanket and not self._bounds_hold(impl, t):
            return None
        return found

    def _bounds_hold(self, impl: Impl, t: Type) -> bool:
        for bound in self._index.bounds(impl.target or ()):
            if bound[0] == "f":
                if t is None or t[0] != "f":
                    return False
                continue
            info = self._index.info(bound)
            if info is None or (info.library and info.name not in _CLOSED):
                continue
            if self.implements(t, bound[1]) is None:
                return False
        return True

    def match(self, pattern: Type, t: Type, owner: str, found: Bindings) -> bool:
        """Whether *t* can be *pattern*, whose type parameters of *owner* go to *found*.
        What is not known on either side fits."""
        if pattern is None or t is None:
            return True
        if pattern[0] == "v" and pattern[1] == owner:
            held = found.get(pattern)
            if held is None or is_variable(held):
                found[pattern] = t
                return True
            return self.match(held, t, "", found)
        if is_variable(pattern) or is_variable(t) or pattern[0] == "p" or t[0] == "p":
            return True
        if pattern[0] != t[0]:
            return False
        if pattern[0] in ("c", "x", "v") and pattern[1] != t[1]:
            return False
        if pattern[0] == "v":
            return bool(pattern == t)
        left, right = tuple(parts(pattern)), tuple(parts(t))
        if len(left) != len(right):
            return pattern[0] in ("c", "x")
        return all(self.match(a, b, owner, found) for a, b in zip(left, right, strict=True))

    # -- Traits ------------------------------------------------------------

    def _above(self, trait: Type, on: Type) -> Iterator[Type]:
        """*trait* of *on* and the traits it requires, unwritten associated types as what
        *on* has."""
        pending, seen = [trait], set()
        while pending:
            at = pending.pop(0)
            info = self._index.info(at)
            if at is None or info is None or info.key in seen:
                if at is not None and info is None:
                    yield at
                continue
            seen.add(info.key)
            at = self._completed(at, info, on)
            yield at
            fixed = self._bindings(info, at, on)
            pending += [substitute(base, fixed) for base in self._index.bases(info)]

    def _completed(self, trait: Type, info: TypeInfo, on: Type) -> Type:
        assert trait is not None
        if on is None or on[0] not in ("v", "p") or None not in trait[2]:
            return trait
        own = on == ("v", info.key, "Self")
        given = [
            held if held is not None or p is None else (p if own else ("p", on, None, p[2]))
            for held, p in zip(trait[2], info.params, strict=True)
        ]
        return ("c", info.key, tuple(given))

    @staticmethod
    def _bindings(info: TypeInfo, trait: Type, on: Type) -> Bindings:
        assert trait is not None
        return {**dict(zip(info.params, trait[2], strict=True)), ("v", info.key, "Self"): on}

    def declared_bounds(self, t: Type) -> tuple[Type, ...]:
        """The traits a type parameter or an open associated type is declared to have."""
        assert t is not None
        if t[0] == "v":
            info = self._index.types.get(t[1])
            if t[2] == "Self" and info is not None:
                return (("c", info.key, info.params),)
            return self._index.bounds(t)
        _, base, trait, name = t
        found: list[Type] = []
        if base is not None and base[0] == "v":
            # ``where I::Item: Trait``
            found += self._index.bounds(("v", base[1], f"{base[2]}::{name}"))
        for above in self._traits_of(base, trait):
            info = self._index.info(above)
            if info is not None and info.library is False:
                fixed = self._bindings(info, above, base)
                bounds = self._index.bounds(("v", info.key, name))
                found += [substitute(bound, fixed) for bound in bounds]
        return tuple(found)

    def _traits_of(self, t: Type, trait: Type = None) -> Iterator[Type]:
        """The traits *t* is known by: those of a parameter, or of a trait object."""
        if t is None or is_variable(t):
            return
        if t[0] in ("v", "p"):
            if trait is not None:
                yield from self._above(trait, t)
            for bound in self.declared_bounds(t):
                if bound is not None and bound[0] == "c":
                    yield from self._above(bound, t)
        elif t[0] == "c":
            info = self._index.info(t)
            if info is not None and info.kind == "trait":
                yield from self._above(t, t)

    def implements(self, t: Type, key: str) -> Type:
        """The trait *key* as *t* has it, None where it does not or nothing tells."""
        if t is None or is_variable(t) or not key:
            return None
        asked = (t, key)
        if asked in self._asking or self._depth >= _MAX_DEPTH:
            return None
        self._asking.add(asked)
        self._depth += 1
        try:
            for trait in self._traits_of(t):
                if trait is not None and trait[0] == "c" and trait[1] == key:
                    return trait
            for impl, fixed in self.ways(t, key):
                return self.settled(substitute(impl.trait, fixed))
            return None
        finally:
            self._depth -= 1
            self._asking.discard(asked)

    def ways(self, t: Type, key: str) -> Iterator[tuple[Impl, Bindings]]:
        """The impls that give *t* the trait *key*, with what their type parameters are."""
        for impl in self._having(t, key):
            fixed = self._fits(impl, t)
            if fixed is not None:
                yield impl, fixed

    # -- Associated types --------------------------------------------------

    def project(self, base: Type, trait: Type, name: str) -> Type:
        """The associated type *name* that *base* has."""
        if base is None:
            return None
        if is_variable(base):
            return ("p", base, trait, name)
        key = trait[1] if trait is not None and trait[0] == "c" else None
        for held in self._traits_of(base):
            found = self._associated(held, key, name)
            if found is not None:
                return found
        if base[0] in ("v", "p"):
            return ("p", base, trait, name)
        if key is not None:
            return self._associated(self.implements(base, key), key, name)
        for impl in self._impls(base):
            info = self._index.info(impl.trait)
            if info is not None and any(p is not None and p[2] == name for p in info.params):
                found = self._associated(self.implements(base, info.key), info.key, name)
                if found is not None:
                    return found
        return None

    def _associated(self, trait: Type, key: str | None, name: str) -> Type:
        info = self._index.info(trait)
        if trait is None or info is None or (key is not None and info.key != key):
            return None
        for param, held in zip(info.params, trait[2], strict=True):
            if param is not None and param[2] == name:
                return held
        return None

    def settled(self, t: Type) -> Type:
        """*t* with the associated types worked out whose own type is known by now."""
        if not _has_projection(t):
            return t
        assert t is not None
        t = rebuilt(t, self.settled)
        if t is None or t[0] != "p" or self._depth >= _MAX_DEPTH:
            return t
        self._depth += 1
        try:
            found = self.project(t[1], t[2], t[3])
            return found if found is None or found == t else self.settled(found)
        finally:
            self._depth -= 1

    # -- Items by name -----------------------------------------------------

    def steps(self, t: Type) -> Iterator[Type]:
        """*t*, what it points to, what that points to."""
        seen: list[Type] = []
        while t is not None and not is_variable(t) and t not in seen and len(seen) < _MAX_STEPS:
            seen.append(t)
            yield t
            t = self._associated(self.implements(t, self.std("Deref")), None, "Target")
        if t is not None and is_variable(t):
            yield t

    def items(self, t: Type, name: str, method: bool = False) -> tuple[Pick, ...]:
        """What ``t::name`` may mean: what is declared for the type itself, else what its
        traits give it, an impl for just this type before one for any. As a *method*, only
        what takes ``self``."""
        if t is None or is_variable(t):
            return ()
        inherent, specific, blanket = self._from_impls(t, name, method)
        if inherent:
            return tuple(inherent)
        bounded = self._from_bounds(t, name, method)
        if bounded:
            return bounded
        if specific and self._is_outside(t):
            # The library has impls of the same trait that nobody has read.
            traits = {p.trait[:2] for p in specific if p.trait is not None and any(p.trait[2])}
            specific += [p for p in blanket if p.trait is not None and p.trait[:2] in traits]
        return tuple(specific or blanket)

    def _from_bounds(self, t: Type, name: str, method: bool) -> tuple[Pick, ...]:
        """The *name* a trait declares that *t* is only known by: ``T: Trait``, ``dyn Trait``."""
        for trait in self._traits_of(t):
            info = self._index.info(trait)
            held = self._named(info, name) if info is not None else ()
            held = _taking_self(held) if method else held
            if held and info is not None:
                fixed = self._bindings(info, trait, t)
                return tuple(Pick(m, fixed, trait, t) for m in held)
        return ()

    def _from_impls(
        self, t: Type, name: str, method: bool
    ) -> tuple[list[Pick], list[Pick], list[Pick]]:
        """The *name* of *t*'s own impls, of trait impls for it, and of those for any type."""
        inherent: list[Pick] = []
        specific: list[Pick] = []
        blanket: list[Pick] = []
        for impl, held in self._declaring(t, name):
            held = _taking_self(held) if method else held
            if not held:
                continue
            fixed = self._fits(impl, t)
            if fixed is None:
                continue
            info = self._index.info(impl.trait)
            trait = self.settled(substitute(impl.trait, fixed))
            if info is not None:
                fixed = {**fixed, **self._bindings(info, trait, t)}
            picks = [Pick(m, fixed, trait, t) for m in held]
            into = inherent if impl.trait is None else blanket if impl.is_blanket else specific
            into += picks
        return inherent, specific, blanket

    def _is_outside(self, t: Type) -> bool:
        info = self._index.info(t)
        return info.library if info is not None else t is not None and t[0] in ("x", "a", "t")

    def methods(self, t: Type, name: str) -> tuple[tuple[Pick, ...], bool]:
        """What ``value.name()`` may run, and whether the type is known to its end: where
        nothing is found, another trait then has it."""
        last: Type = None
        for last in self.steps(t):
            found = self.items(last, name, method=True)
            if found:
                return found, True
        if last is None or is_variable(last) or last[0] == "p":
            return (), False
        # A pointer of a package nobody has read may lead to what it holds.
        held = last[2] if last[0] == "x" else ()
        return (), not any(self.methods(arg, name)[0] for arg in held)

    def in_scope(self, picks: tuple[Pick, ...], scope: Scope) -> tuple[Pick, ...]:
        """Those of *picks* whose trait has a name in *scope*, all where none has."""

        def visible(pick: Pick) -> bool:
            info = self._index.info(pick.trait)
            if info is None:
                return True
            return self._modules.named(scope, info.name, TYPES) == ("type", info.key)

        return tuple(filter(visible, picks)) or picks


def _kind(t: Type) -> tuple[str, ...]:
    """What the impls of *t* are kept by: the type without its arguments, or its form."""
    assert t is not None
    return t[:2] if t[0] in ("c", "x") else (t[0],)


def _has_projection(t: Type) -> bool:
    if t is None or t[0] == "v" or (t[0] in ("c", "x") and not t[2]):
        return False
    return t[0] == "p" or any(map(_has_projection, parts(t)))
