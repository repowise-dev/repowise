"""What the types of a Swift program are: extensions, protocols and associated types.

An extension is a declaration of its own whose type parameters stand for those of the
type it extends, so that its ``where`` clause holds for them alone. A protocol has
``Self`` and its associated types as type parameters: seen from a type that conforms,
each is ``("p", type, None, name)`` until :meth:`Program.reduced` says what that is.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
from functools import cached_property
from typing import TYPE_CHECKING, Any

from ....parser.flow.swift import EQUAL
from ...frontend import Place
from ...index import Ancestor, Ancestors, Index, MemberInfo, TypeInfo
from ...relate import Relations
from ...types import Type, parameters_in, parts, rebuilt, substitute
from .known import ABOVE, is_optional, is_unsure
from .names import Names
from .relations import meets_extension_bound

if TYPE_CHECKING:
    from ...values import Hit
    from .reading import SwiftReader

_NOTHING = Ancestors((), False)
#: How often one associated type may lead to another.
_MAX_STEPS = 12
#: How many types above one are looked at, and how many values are read to know one. No
#: written code comes near either: behind them nothing is known.
_MAX_ABOVE = 100
_MAX_VALUES = 32


def is_part(t: Type) -> bool:
    """Whether *t* holds an associated type or a literal."""
    if t is None:
        return False
    if t[0] in ("p", "l"):
        return True
    held = t[2] if t[0] == "c" else parts(t)
    return any(part is not None and is_part(part) for part in held) if held else False


class Program:
    def __init__(
        self, index: Index, names: Names, reader: Callable[[MemberInfo], SwiftReader]
    ) -> None:
        self.index = index
        self.names = names
        self._reader = reader
        self._steps = 0
        self._values = 0

    # -- Extensions --------------------------------------------------------

    def extended(self, info: TypeInfo) -> Type:
        """The type the extension *info* is written for."""

        def compute() -> Type:
            self.index.log.ask(info.asked)
            path, line, decl = info.fragments[0]
            return self.index.resolve(decl.target, Place(path, line, "", info.outer))

        return self.index.answer(("sw extended", info.key), compute, None)

    def sharing(self, info: TypeInfo) -> tuple[TypeInfo, ...]:
        """The types that the extension *info* is written for where several files declare one
        of the name, as for two targets, and none is nearer than the others."""

        def compute() -> tuple[TypeInfo, ...]:
            path, line, decl = info.fragments[0]
            ref = decl.target
            if self.extended(info) is not None or ref is None or ref[0] != "n" or ref[3] is not None:
                return ()
            held = self.names.types(ref[1], Place(path, line), self.index)
            return held if all(one.kind != "typealias" for one in held) else ()

        return self.index.answer(("sw sharing", info.key), compute, ())

    def is_shared(self, t: Type) -> bool:
        """Whether *t* is what ``self`` is in an extension of several types."""
        if t is None or t[0] != "v" or t[2] != "Self":
            return False
        info = self.index.types.get(t[1])
        return info is not None and info.kind == "impl" and bool(self.sharing(info))

    def _shared_line(self, t: Any) -> Ancestors:
        """The types that share the extension *t* is ``self`` in, each with what it derives
        from, and every extension once."""
        held = self.sharing(self.index.types[t[1]])
        line = self._line([(self.index.instance(one), 0) for one in held], t)
        chain = {id(at.info) if at.info is not None else at: at for at in line.chain}
        return Ancestors(tuple(chain.values()), line.unseen, line.unknown, 0)

    def _extensions(self, name: str, fits: Callable[[Type], bool]) -> list[TypeInfo]:
        """The extensions of a type called *name*, or of an alias of it."""
        names = [name]
        for info in self.index.derived(name):
            if info.kind == "typealias" and info.name not in names:
                names.append(info.name)
        held = (info for one in names for info in self.index.impls(one))
        return [info for info in held if fits(self.extended(info))]

    def extensions(self, info: TypeInfo) -> Sequence[TypeInfo]:
        def compute() -> tuple[TypeInfo, ...]:
            key = info.key
            own = self._extensions(info.name, lambda t: t is not None and t[1] == key)
            shared = [e for e in self.index.impls(info.name) if info in self.sharing(e)]
            return (*own, *shared)

        return self.index.answer(("sw extensions", info.key), compute, ())

    def _of_outside(self, name: str) -> Sequence[TypeInfo]:
        """The extensions of a type nobody read."""
        last = name.rpartition(".")[2]

        def fits(t: Type) -> bool:
            return t is not None and t[0] == "x" and t[1].rpartition(".")[2] == last

        return self.index.answer(
            ("sw outside", last), lambda: tuple(self._extensions(last, fits)), ()
        )

    def parameters(self, info: TypeInfo) -> tuple[Type, ...]:
        """The type parameters of *info*, those of the types around it in front."""
        if info.kind == "impl":
            target = self.index.info(self.extended(info))
            held = self.index.parameters(target) if target is not None else ()
            return tuple(("v", info.key, p[2]) for p in held if p is not None)
        if info.outer is None:
            return info.params
        return self.index.parameters(info.outer) + info.params

    def itself(self, owner: TypeInfo | None) -> Type:
        """What ``self`` is in a member of *owner*."""
        if owner is None or owner.kind == "package":
            return None

        def compute() -> Type:
            if owner.kind == "protocol":
                return ("v", owner.key, "Self")
            if owner.kind != "impl":
                return self.index.instance(owner)
            target = self.extended(owner)
            info = self.index.info(target)
            if target is None and self.sharing(owner):
                return ("v", owner.key, "Self")
            if target is None or info is None:
                return target
            if info.kind == "protocol":
                return ("v", owner.key, "Self")
            own = self.index.parameters(owner)
            return ("c", info.key, tuple(self._fixed(p) or p for p in own))

        return self.index.answer(("sw self", owner.key), compute, None)

    def _fixed(self, parameter: Type) -> Type:
        """What a ``where`` clause sets *parameter* equal to."""
        if parameter is None:
            return None
        _, owner, name = parameter
        held = self.index.bounds(("v", owner, EQUAL + name))
        return held[0] if held else None

    def protocol_of(self, owner: str) -> TypeInfo | None:
        """The protocol whose own body or extension has the key *owner*."""
        info = self.index.types.get(owner)
        if info is not None and info.kind == "impl":
            info = self.index.info(self.extended(info))
        return info if info is not None and info.kind == "protocol" else None

    # -- Names of types ----------------------------------------------------

    def named(self, ref: tuple[Any, ...], at: Place) -> Type:
        _, name, written, before = ref
        targs = tuple([self.index.resolve(arg, at) for arg in written]) if written else ()
        if before is None:
            return self.simple(name, targs, at)
        if before[0] == "n" and before[3] is None and self._is_module(before[1], at):
            held = self.names.of_module(name, before[1], at.path, self.index)
            if len(held) == 1:
                return self.expanded(held[0], targs, None)
            return self._top(name, targs, at)
        around = self.index.resolve(before, at)
        if around is None:
            return None
        found = self.inside(around, name, targs)
        if found is not None:
            return found
        info = self.index.info(around)
        if info is not None and info.library:
            # The stubs leave out most of what the library's types hold.
            return ("x", f"{info.name}.{name}", targs)
        if around[0] == "x":
            return ("x", f"{around[1]}.{name}", targs)
        # The bound that has it may be one nobody wrote here.
        return self.associated(around, name) if around[0] in ("v", "p") else None

    def _is_module(self, name: str, at: Place) -> bool:
        """Whether *name* in front of a dot means a module: a type of the name comes first."""
        if name != "Swift" and name not in self.names.modules:
            return False
        t = self.simple(name, (), at)
        return t is None or t[0] == "x"

    def simple(self, name: str, targs: tuple[Type, ...], at: Place) -> Type:
        """The type a *name* without a dot means at *at*."""
        if name in at.params:
            held = at.params[name]
            return self._fixed(held) or held
        if name == "Self":
            return self.itself(at.owner)
        owner = at.owner
        while owner is not None and owner.kind != "package":
            found, t = self._around(owner, name, targs)
            if found:
                return t
            owner = owner.outer
        return self._top(name, targs, at)

    def _around(self, owner: TypeInfo, name: str, targs: tuple[Type, ...]) -> tuple[bool, Type]:
        """Whether *name* is a type parameter of *owner*, itself, or a type inside it."""
        for p in self.index.parameters(owner):
            if p is not None and p[2] == name:
                return True, self._fixed(p) or p
        target = self.index.info(self.extended(owner)) if owner.kind == "impl" else owner
        if target is None:
            return self._around_shared(owner, name, targs)
        if target.name == name and target.kind != "protocol":
            return True, self.applied(target, targs) if targs else self.itself(owner)
        own = self._nested(target, name)
        if own is not None:
            return True, self.expanded(own, targs, self.itself(owner))
        if name not in self._inner_names or not self._holds_type(target, name):
            return False, None
        held = self.inside(self.itself(owner), name, targs, own=False)
        return held is not None, held

    def _around_shared(
        self, owner: TypeInfo, name: str, targs: tuple[Type, ...]
    ) -> tuple[bool, Type]:
        """:meth:`_around` for an extension of a type that several files declare."""
        around = [self.index.instance(one) for one in self.sharing(owner)] or [self.itself(owner)]
        found = {t for one in around if (t := self.inside(one, name, targs)) is not None}
        return bool(found), found.pop() if len(found) == 1 else None

    @cached_property
    def _inner_names(self) -> frozenset[str]:
        """The names of every type inside another one, and of every type parameter."""
        types = self.index.types.values()
        nested = {name for info in types for name, _ in info.nested}
        return frozenset(nested | {p[2] for info in types for p in info.params if p is not None})

    def _holds_type(self, info: TypeInfo, name: str) -> bool:
        """Whether *info* or a type above it has a type *name*. What ``Self`` is in an
        extension cannot be asked here: its ``where`` clause may be what is being read."""
        return any(
            above is not None
            and (
                any(p is not None and p[2] == name for p in above.params)
                or any(held == name for held, _ in above.nested)
            )
            for _, above, _ in self.index.ancestors(self.index.instance(info)).chain
        )

    def _nested(self, info: TypeInfo, name: str) -> TypeInfo | None:
        """The type *name* that *info* or an extension of it declares."""
        return self._held_by((info, *self.extensions(info)), name)

    def _held_by(self, held: Iterable[TypeInfo], name: str) -> TypeInfo | None:
        self.index.log.ask(("type", name))
        for around in held:
            # Of the hundreds of extensions a type may have, few hold a type.
            if around.nested and (found := _nested_in(around, name, 4)) is not None:
                return found
        return None

    def inside(self, t: Type, name: str, targs: tuple[Type, ...], *, own: bool = True) -> Type:
        """The type ``t.name``: one *t* or what it derives from declares, or an associated
        type."""
        info = self.index.info(t)
        if t is not None and t[0] == "x":
            found = self._held_by(self._of_outside(t[1]), name)
            return self.expanded(found, targs, None) if found is not None else None
        found = self._nested(info, name) if info is not None and own else None
        if found is not None:
            return self.expanded(found, targs, t)
        for at, above, _ in self.index.ancestors(t).chain:
            if above is None:
                continue
            if above.kind == "protocol" and any(p is not None and p[2] == name for p in above.params):
                return self.associated(t, name)
            if above.nested and (held := _nested_in(above, name, 4)) is not None:
                return self.expanded(held, targs, at)
        return None

    def _top(self, name: str, targs: tuple[Type, ...], at: Place) -> Type:
        held = self.names.types(name, at, self.index)
        if len(held) == 1:
            return self.expanded(held[0], targs, None)
        return None if held else ("x", name, targs)

    def expanded(self, info: TypeInfo, targs: tuple[Type, ...], around: Type) -> Type:
        """*info* with the type arguments *targs*, or what the ``typealias`` stands for.
        *around* is the type it was found in."""
        if info.kind != "typealias":
            return self.applied(info, targs, around)

        def compute() -> Type:
            self.index.log.ask(info.asked)
            path, line, decl = info.fragments[0]
            params = {p[2]: p for p in info.params if p is not None}
            return self.index.resolve(decl.target, Place(path, line, info.space, info.outer, params))

        target: Type = self.index.answer(("sw alias", info.key), compute, None)
        fixed = dict(zip(info.params, targs or (None,) * len(info.params), strict=False))
        return self.reduced(substitute(target, {**fixed, **self._bindings(info.outer, around)}))

    def _bindings(self, outer: TypeInfo | None, around: Type) -> dict[Any, Type]:
        if outer is None or around is None:
            return {}
        if around[0] in ("v", "p") and self.protocol_of(outer.key) is not None:
            return {
                p: around if p[2] == "Self" else ("p", around, None, p[2])
                for p in self.index.parameters(outer)
                if p is not None
            }
        return dict(zip(self.index.parameters(outer), around[2], strict=False)) if around[0] == "c" else {}

    def applied(self, info: TypeInfo, targs: tuple[Type, ...], around: Type = None) -> Type:
        params = self.index.parameters(info)
        if info.kind == "protocol":
            # The associated types it is written with; ``Self`` is not one of them.
            given: tuple[Type, ...] = (None, *targs)[: len(params)]
            return ("c", info.key, given + (None,) * (len(params) - len(given)))
        outer = len(params) - len(info.params)
        before = tuple(around[2][:outer]) if around is not None and around[0] == "c" else ()
        before = before if len(before) == outer else params[:outer]
        own = targs if len(targs) == len(info.params) else (None,) * len(info.params)
        return ("c", info.key, before + own)

    # -- What a type derives from ------------------------------------------

    def conforming(self, protocol: Type, on: Type) -> Type:
        """*protocol* as *on* conforms to it."""
        info = self.index.info(protocol)
        if protocol is None or info is None:
            return protocol
        given = [
            held if held is not None or p is None else ("p", on, None, p[2])
            for held, p in zip(protocol[2], info.params, strict=False)
        ]
        return ("c", info.key, (on, *given[1:]))

    def limits(self, t: Any) -> tuple[Type, ...]:
        """What the type parameter or the associated type *t* is declared to be."""
        if t[0] == "v":
            _, owner, name = t
            held = self.index.bounds(t)
            info = self.index.types.get(owner)
            if info is not None and info.kind == "impl":
                info = self.index.info(self.extended(info))
                while info is not None:
                    held += self.index.bounds(("v", info.key, name))
                    if any(p is not None and p[2] == name for p in info.params):
                        break
                    info = info.outer
            return held
        base, name = t[1], t[3]
        if base is not None and base[0] == "v":
            held = self.index.bounds(("v", base[1], f"{base[2]}.{name}"))
        else:
            held = ()
        for _, info, _ in self.index.ancestors(base).chain:
            if info is not None and info.kind == "protocol":
                held += tuple(
                    substitute(limit, {p: self._seen_as(p, base) for p in info.params})
                    for limit in self.index.bounds(("v", info.key, name))
                )
        return tuple(dict.fromkeys(held))

    @staticmethod
    def _seen_as(p: Any, on: Type) -> Type:
        return on if p[2] == "Self" else ("p", on, None, p[2])

    def ancestors(self, t: Type) -> Ancestors | None:
        if t is None:
            return None
        match t[0]:
            case "c":
                info = self.index.info(t)
                if info is not None and info.kind == "impl":
                    return self.index.ancestors(self.itself(info))
                return self._line([(t, 0)], t)
            case "v" if self.is_shared(t):
                return self._shared_line(t)
            case "v" | "p":
                start: list[tuple[Type, int]] = [(limit, 0) for limit in self.limits(t)]
                own = self.protocol_of(t[1]) if t[0] == "v" and t[2] == "Self" else None
                if own is not None:
                    given = tuple(
                        t if p[2] == "Self" else self._fixed(q := ("v", t[1], p[2])) or q
                        for p in own.params
                        if p is not None
                    )
                    start.insert(0, (("c", own.key, given), 0))
                return self._line(start, t)
            case "i":
                return self._line([(part, 0) for part in t[1]], t)
            case "x":
                return self._line([(t, 0)], t)
            case "l":
                return self.index.ancestors(t[1])
        return _NOTHING

    def _line(self, level: list[tuple[Type, int]], on: Type) -> Ancestors:
        """The types of *level* and what they derive from, each with its extensions:
        classes first, then protocols, the nearest first."""
        concrete = on is not None and on[0] in ("c", "x") and not self._is_protocol(on)
        chain: list[Ancestor] = []
        protocols: list[tuple[Type, int]] = []
        seen: set[Any] = set()
        unseen = unknown = False
        while level or protocols:
            if not level:
                level = [protocols.pop(0)]
            t, depth = level.pop(0)
            if t is not None and t[0] == "i":
                level[:0] = [(part, depth) for part in t[1]]
                continue
            if t is None or t[0] not in ("c", "x"):
                unseen |= t is None
                unknown |= t is None
                continue
            if t[1] in seen:
                continue
            if len(seen) == _MAX_ABOVE:
                return Ancestors(tuple(chain), True, True, 0)
            seen.add(t[1])
            info = self.index.info(t)
            if info is None:
                unseen = True
                chain += self._line_outside(t, depth, level, protocols)
                continue
            behind = 0
            if self._is_protocol(t):
                t, behind = self.conforming(t, on), 1
            found = self._parts(t, info, depth, behind, concrete)
            chain += found
            unseen |= self._climb(found, depth + 1 + behind, level, protocols)
        return Ancestors(tuple(chain), unseen, unknown, 0 if unseen else None)

    def _parts(
        self, t: Type, info: TypeInfo, depth: int, behind: int, concrete: bool
    ) -> list[Ancestor]:
        """The type *t* and its extensions. *behind*: 1 for a protocol."""
        if behind and concrete:
            # What a protocol gives a type runs, never what it only requires.
            given = [Ancestor(t, e, depth) for e in self.extensions(info)]
            return [*given, Ancestor(t, info, depth + 1)]
        given = [Ancestor(t, e, depth + behind) for e in self.extensions(info)]
        return [Ancestor(t, info, depth), *given]

    def _line_outside(
        self, t: Any, depth: int, level: list[Any], protocols: list[Any]
    ) -> list[Ancestor]:
        """The outside type *t* and the extensions of it. The class it is known to derive
        from goes to *level*, the protocols the repo makes it one of to *protocols*."""
        extensions = self._of_outside(t[1])
        above = [(base, depth + 1) for e in extensions for base in self.index.bases(e)]
        protocols += [a for a in above if self._is_protocol(a[0])]
        if t[1] in ABOVE:
            level.append((("x", ABOVE[t[1]], ()), depth + 1))
        return [Ancestor(t, None, depth), *(Ancestor(t, e, depth) for e in extensions)]

    def _climb(
        self, parts: Iterable[Ancestor], depth: int, level: list[Any], protocols: list[Any]
    ) -> bool:
        """Adds what *parts* derive from to *level* and *protocols*. Whether one of them
        has a raw type nobody knows."""
        unseen = False
        for t, info, _ in parts:
            assert info is not None
            bases = self._bases(info)
            fixed = self.index.bindings(info, t) if bases and t is not None else {}
            for base, is_protocol in bases:
                if is_protocol:
                    protocols.append((substitute(base, fixed), depth))
                elif info.kind != "enum":
                    level.append((substitute(base, fixed), depth))
                else:
                    unseen = unseen or base is None or base[0] == "x"
        return unseen

    def _bases(self, info: TypeInfo) -> tuple[tuple[Type, bool], ...]:
        """What *info* is written to derive from, one by one, and whether that is a
        protocol."""

        def compute() -> tuple[tuple[Type, bool], ...]:
            held = self.index.bases(info)
            each = [b for t in held for b in (t[1] if t is not None and t[0] == "i" else (t,))]
            return tuple([(base, self._is_protocol(base)) for base in each])

        return self.index.answer(("sw bases", info.key), compute, ((None, False),))

    def _is_protocol(self, t: Type) -> bool:
        info = self.index.types.get(t[1]) if t is not None and t[0] == "c" else None
        return info is not None and info.kind == "protocol"

    # -- Associated types --------------------------------------------------

    def reduced(self, t: Type) -> Type:
        """*t* with every associated type in it that can be told, and every literal as the
        type it has by itself."""
        if not is_part(t):
            return t
        assert t is not None
        if t[0] == "l" and not is_unsure(t):
            return self.reduced(t[1])
        if t[0] == "p":
            return self.associated(self.reduced(t[1]), t[3])
        return rebuilt(t, self.reduced)

    def associated(self, on: Type, name: str) -> Type:
        """The associated type *name* of *on*."""
        if on is None or on[0] in ("x", "t", "f", "n", "y"):
            return None
        if self._steps > _MAX_STEPS:
            return None
        self._steps += 1
        try:
            return self.index.answer(
                ("sw associated", on, name), lambda: self._associated(on, name), None
            )
        finally:
            self._steps -= 1

    def _associated(self, on: Any, name: str) -> Type:
        if on[0] == "v":
            return self._of_parameter(on, name)
        if on[0] in ("p", "i"):
            return self._said_above(on, name) or ("p", on, None, name)
        info = self.index.info(on)
        if info is None:
            return None
        if info.kind == "protocol":
            names = [p[2] if p is not None else None for p in info.params]
            return on[2][names.index(name)] if name in names else None
        generic = self.index.instance(info)
        held = self.index.answer(
            ("sw witness", info.key, name), lambda: self._witness(generic, info, name), None
        )
        return self.reduced(substitute(held, self.index.bindings(info, on)))

    def _of_parameter(self, on: Any, name: str) -> Type:
        """The associated type *name* of a type parameter."""
        _, owner, own = on
        protocol = self.protocol_of(owner) if own == "Self" else None
        if protocol is not None and any(p is not None and p[2] == name for p in protocol.params):
            p: Type = ("v", owner, name)
            return self._fixed(p) or p
        path = name if own == "Self" else f"{own}.{name}"
        fixed = self.index.bounds(("v", owner, EQUAL + path))
        return fixed[0] if fixed else self._said_above(on, name) or ("p", on, None, name)

    def _said_above(self, on: Type, name: str) -> Type:
        """What a protocol above *on* fixes the associated type *name* to."""
        for t, info, _ in self.index.ancestors(on).chain:
            if info is None or t is None or info.kind != "protocol":
                continue
            held = self.index.bounds(("v", info.key, EQUAL + name))
            if held:
                found = self.reduced(substitute(held[0], self.index.bindings(info, t)))
                if found != ("p", on, None, name):
                    return found
        return None

    def _witness(self, t: Type, info: TypeInfo, name: str) -> Type:
        """What the declarations of *info* make the associated type *name*."""
        own = self._nested(info, name)
        if own is not None:
            return self.expanded(own, (), t)
        for p in self.index.parameters(info):
            if p is not None and p[2] == name:
                return p
        chain = self.index.ancestors(t).chain
        for at, above, _ in chain:
            held = _nested_in(above, name, 2) if above is not None else None
            if held is not None:
                return self.expanded(held, (), at)
        return self._said_above(t, name) or self._inferred(t, chain, name)

    def _inferred(self, t: Type, chain: Iterable[Ancestor], name: str) -> Type:
        """The associated type *name* of *t* where no declaration has the name."""
        protocols = [
            (at, above)
            for at, above, _ in chain
            if above is not None and above.kind == "protocol"
            if any(p is not None and p[2] == name for p in above.params)
        ]
        for ask in (self._by_member, self._by_equation, self._by_default):
            for at, above in protocols:
                found = ask(t, at, above, name)
                if found is not None:
                    return found
        return None

    def _by_member(self, t: Type, _at: Type, protocol: TypeInfo, name: str) -> Type:
        """From the member that does what *protocol* requires with it."""
        wanted: Type = ("v", protocol.key, name)
        relations = Relations(self.index, ())
        for required in self._mentioning(protocol, wanted):
            for hit in self.index.members(t, required.name).hits:
                made = hit.member
                if made.owner is None or self.protocol_of(made.owner.key) is not None:
                    continue
                if [p.name for p in made.decl.params] != [p.name for p in required.decl.params]:
                    continue
                found = self._matched(required, hit, protocol, relations).get(wanted)
                if found is not None:
                    return found
        return None

    def _matched(
        self, required: MemberInfo, hit: Hit, protocol: TypeInfo, relations: Relations
    ) -> dict[Any, Type]:
        """What the parameters of *protocol* are where *hit* does what *required* asks."""
        bound: dict[Any, Type] = {}
        asked, given = self.index.signature(required), self.index.signature(hit.member)
        pairs = [*zip(asked.params, given.params, strict=True)]
        pairs.append((asked.ret, substitute(self.returned(hit.member), hit.bindings)))
        for one, other in pairs:
            if one is not None and is_optional(one) and not is_optional(other):
                one = one[2][0]
            relations.unify(one, other, protocol.key, bound)
        return bound

    def _mentioning(self, protocol: TypeInfo, wanted: Type) -> Iterator[MemberInfo]:
        for name in protocol.members:
            for member in self.index.own(protocol, name):
                asked = self.index.signature(member)
                if any(wanted in parameters_in(p) for p in (*asked.params, asked.ret)):
                    yield member

    def _by_equation(self, t: Type, at: Type, protocol: TypeInfo, name: str) -> Type:
        """From ``where Iterator.Element == Element`` on *protocol*."""
        for fragment in protocol.fragments:
            for bound in fragment.decl.bounds:
                if not bound.param.startswith(EQUAL) or bound.type != ("n", name, (), None):
                    continue
                found = t
                for part in bound.param[1:].split("."):
                    found = self.associated(found, part)
                if found is not None and found != ("p", t, None, name):
                    return found
        return None

    def _by_default(self, t: Type, at: Type, protocol: TypeInfo, name: str) -> Type:
        held = self.index.bounds(("v", protocol.key, f"?{name}"))
        return substitute(held[0], self.index.bindings(protocol, at)) if held and at else None

    def element(self, t: Type) -> Type:
        """What a loop over a *t* gives."""
        return self.associated(t, "Element")

    # -- What members hold -------------------------------------------------

    def returned(self, member: MemberInfo) -> Type:
        """What a function gives or a property holds, read from its value where no type is
        written."""
        if member.decl.ret is not None or member.decl.value is None:
            return self.index.signature(member).ret

        def compute() -> Type:
            if self._values == _MAX_VALUES:
                return None
            self._values += 1
            try:
                return self._reader(member).inferred()
            finally:
                self._values -= 1

        return self.index.answer(("sw value", member.id), compute, None)

    def keeps(self, info: TypeInfo, t: Type, relations: Relations) -> bool:
        """Whether *t* is what the ``where`` clause of the extension *info* asks for."""
        if t is None or info.kind != "impl":
            return True
        fixed = self.index.bindings(info, t) if t[0] == "c" else {}
        return self.satisfied(info.key, info.fragments[0].decl.bounds, fixed, relations, extension=True)

    def satisfied(
        self, owner: str, bounds: Any, fixed: Any, relations: Relations, *, extension: bool = False
    ) -> bool:
        for name in {bound.param for bound in bounds}:
            t = self._bounded(owner, name.removeprefix(EQUAL).split("."), fixed)
            if t is None:
                continue
            for wanted in self.index.bounds(("v", owner, name)):
                wanted = self.reduced(substitute(wanted, fixed))
                if wanted is None:
                    continue
                if wanted[0] == "x" and (held := self.index.info(t)) is not None and held.library:
                    # An outside module may make a type of the library whatever it declares.
                    continue
                if extension:
                    if not meets_extension_bound(t, wanted, relations):
                        return False
                elif relations.converts(t, wanted) is None:
                    return False
                if name.startswith(EQUAL) and relations.converts(wanted, t) is None:
                    return False
        return True

    def _bounded(self, owner: str, path: list[str], fixed: Any) -> Type:
        """The type a bound of *owner* on *path*, as ``T.Element``, speaks of."""
        own: Type = ("v", owner, path[0])
        if own not in fixed:
            # A function may ask more of what the type around it is written with.
            own = next((p for p in fixed if p is not None and p[2] == path[0]), None)
        t = fixed.get(own) or fixed.get(("v", owner, "Self"))
        if t is None:
            return None
        for part in path if own is None else path[1:]:
            t = self.associated(t, part) if part != "Self" else t
        return self.reduced(t)


def _nested_in(info: TypeInfo, name: str, arities: int) -> TypeInfo | None:
    """The type *name* in the body of *info*, whatever number of parameters it has."""
    for arity in range(arities) if info.nested else ():
        if (found := info.nested.get((name, arity))) is not None:
            return found
    return None
