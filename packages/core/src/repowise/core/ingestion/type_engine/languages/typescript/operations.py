"""What can be done with a value of some type: read a member, call it, loop over it."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import Any, NamedTuple, Protocol

from ...definitions import NEVER, arms, join
from ...facts import REST, Bound, Expr, Param
from ...index import MemberInfo
from ...types import NULL, Type, parameters_in, substitute
from .program import Program, from_library, is_static
from .values import (
    ARRAY,
    GLOBALS,
    IS,
    MISSING,
    PLAIN,
    RECORD,
    REST_OF,
    STRING,
    THIS,
    array,
    builtin,
)

#: Signatures weighed for one call.
_MAX_SIGNATURES = 40


class Argument:
    """What a call hands over. Its type is read when a signature asks for it."""

    __slots__ = ("_read", "_type", "constant", "contextual", "spread")

    def __init__(
        self,
        read: Callable[[], Type] | None = None,
        *,
        type_: Type = None,
        spread: bool = False,
        contextual: bool = False,
        constant: Any = None,
    ) -> None:
        self._read = read
        self._type = type_
        self.spread = spread
        #: A function or an object literal: it may take its own types from the parameter.
        self.contextual = contextual
        #: The text written out.
        self.constant = constant

    @property
    def type(self) -> Type:
        if self._read is not None:
            read, self._read = self._read, None
            self._type = read()
        return self._type


Arguments = Sequence[Argument] | None


class Shape(NamedTuple):
    """One way to call a function."""

    params: tuple[Param, ...]
    #: The type of a parameter by its position, and what a call gives.
    param: Callable[[int], Type]
    ret: Callable[[], Type]
    #: What the receiver fixes, and the function's own type parameters.
    fixed: dict[Any, Type]
    own: tuple[Any, ...]
    bounds: tuple[Bound, ...] = ()

    def takes(self, count: int) -> bool:
        """Whether a call may hand over *count* arguments."""
        needed = sum(p.mode is None and p.default is None for p in self.params)
        rest = bool(self.params) and self.params[-1].mode == REST
        return needed <= count and (rest or count <= len(self.params))

    def at(self, i: int) -> Type:
        """The type an argument in place *i* is taken for."""
        if not self.params:
            return None
        last = len(self.params) - 1
        if self.params[last].mode == REST and i >= last:
            t = substitute(self.param(last), self.fixed)
            if t is not None and t[0] == "t":
                return t[1][i - last] if i - last < len(t[1]) else None
            return t[2][0] if t is not None and t[0] == "c" and t[1] == ARRAY and t[2] else None
        return substitute(self.param(i), self.fixed) if i <= last else None


def over(t: Type, act: Callable[[Any], Type]) -> Type:
    """*act* on each type *t* may be. ``null`` has no members, so it adds nothing."""
    return join([None if arm is None else act(arm) for arm in arms(t) if arm != NULL])


class Local(Protocol):
    """What only the reader of a body can say, of the functions and objects inside it."""

    def local_shape(self, t: Any) -> Shape | None:
        """How to call one of its functions."""
        ...

    def local_member(self, t: Any, name: str) -> Type:
        """A member of one of its object literals."""
        ...

    def local_names(self, t: Any) -> tuple[str, ...]:
        """The names of all that literal's members."""
        ...


class Operations:
    def __init__(self, program: Program, local: Local | None = None) -> None:
        self.program = program
        self.local = local

    # -- Members -----------------------------------------------------------

    def attribute(self, t: Type, name: str) -> Type:
        if t is None:
            return None
        found = over(t, lambda arm: self._attribute(arm, name))
        return None if found == MISSING else found

    def _attribute(self, t: Any, name: str) -> Type:
        found = self.member(t, name)
        return None if found == MISSING else found

    def member(self, t: Any, name: str) -> Type:
        """The member *name* of the one type *t*, :data:`MISSING` where it has none."""
        form = t[0]
        if form in ("c", "v", "l", "t"):
            return self._of_instance(t, name)
        if form == "m":
            return self.program.exported_value(t[1], name)
        if form == "x":
            return ("x", f"{t[1]}.{name}", ())
        if form == "y":
            return self._of_class(t, name)
        if form == "i":
            return self._of_all(t, name)
        if form == "s":
            return self._above(t, name)
        if form == "r":
            return self._of_literal(t, name)
        if form in ("b", "f", "g"):
            if name == "bind":
                return ("f", None, t, False, None)
            return self._of_instance(builtin("Function"), name)
        return None

    def _of_literal(self, t: Any, name: str) -> Type:
        if isinstance(t[1], int):
            return self.local.local_member(t, name) if self.local is not None else None
        program = self.program
        return program.index.answer(
            ("property", *t[1:], name),
            lambda: self.property_in(
                program.properties(t), name, lambda value: program.evaluate(t[1], value)
            ),
            None,
        )

    def property_in(
        self, held: Sequence[tuple[str, str, Expr]], name: str, read: Callable[[Expr], Type]
    ) -> Type:
        """The property *name* of an object literal that holds *held*."""
        own = max((i for i, (one, kind, _) in enumerate(held) if one == name and kind != "set"), default=-1)
        unsure = ("spread",) if own >= 0 else ("spread", "computed")
        for _, kind, value in reversed(held[own + 1 :]):
            if kind in unsure:
                found = self._spread(read(value), name, over_own=own >= 0)
                if found != MISSING:
                    return found
        if own < 0:
            return MISSING
        _, kind, value = held[own]
        return self.call(read(value), ()) if kind == "get" else read(value)

    def _spread(self, t: Type, name: str, *, over_own: bool) -> Type:
        """The property *name* that ``...t`` puts into an object. Over one the object has
        already, only a literal surely does: a type may name what is not there."""
        if t is None:
            return None
        if not over_own:
            return over(t, lambda arm: self.member(arm, name))
        found = [MISSING if arm == NULL else self.member(arm, name) for arm in arms(t)]
        if all(one == MISSING for one in found):
            return MISSING
        sure = MISSING not in found and all(self.is_literal(arm) for arm in arms(t))
        return join(found) if sure else None

    def is_literal(self, t: Type) -> bool:
        """Whether *t* is an object just as it is written out."""
        if t is None or t[0] == "r":
            return t is not None
        info = self.program.index.info(t)
        return info is not None and info.kind == "object"

    def written(self, literal: Any, name: str) -> Type:
        """The function *name* written in *literal*, which a later spread may replace."""
        info = self.program.index.info(literal)
        held = self.program.index.own(info, name) if info is not None and info.kind == "object" else ()
        return self._read(held, literal, literal) if held else None

    def bound(self, t: Type) -> Type:
        """What a type parameter is at least, and a literal its plain type."""
        for _ in range(8):
            if t is None or t[0] not in ("v", "l"):
                return t
            t = t[1] if t[0] == "l" else self.program.bound(t)
        return None

    def whole(self, t: Type) -> Type:
        """*t* as the type whose members it has."""
        t = self.bound(t)
        return array(join(t[1]) if t[1] else None) if t is not None and t[0] == "t" else t

    def _of_instance(self, t: Type, name: str) -> Type:
        whole = self.whole(t)
        if whole is None or whole[0] != "c":
            return None if whole is None else self.attribute(whole, name)
        return self._look(whole, t, name, static=False)

    def _of_class(self, t: Any, name: str) -> Type:
        """A member of the class itself."""
        whole = self.bound(t[1])
        if whole is None:
            return None
        if whole[0] == "x":
            return ("x", f"{whole[1]}.{name}", ())
        if whole[0] != "c":
            return None
        if name == "prototype":
            return whole
        found = self._look(whole, t, name, static=True)
        return self._of_instance(builtin("Function"), name) if found == MISSING else found

    def _above(self, t: Any, name: str) -> Type:
        """``super.name``."""
        _, base, receiver, static = t
        if base is None or base[0] == "x":
            return None if base is None else ("x", f"{base[1]}.{name}", ())
        return self._look(base, receiver, name, static=static) if base[0] == "c" else None

    def _look(self, whole: Any, receiver: Type, name: str, *, static: bool) -> Type:
        index = self.program.index
        for above, info, _ in index.ancestors(whole).chain:
            if info is None or above is None:
                return self._from_outside(whole, above, name)
            held = [m for m in index.own(info, name) if is_static(m) == static or info.kind == "enum"]
            if info.kind == "object":
                found = self._spread_into(info, name, over_own=bool(held))
                if found != MISSING:
                    return self._for(found, info, above, receiver)
            if held:
                return self._read(held, above, receiver)
        element = () if static else self._own_first(whole, "[]")
        return self._read(element[0], element[1], receiver) if element else MISSING

    def _spread_into(self, info: Any, name: str, *, over_own: bool) -> Type:
        """What the spreads of a declared object make of its property *name*. Each has the
        names written before it as its modifiers."""
        for spread in reversed(self.program.index.own(info, "...")):
            if not over_own or name in spread.decl.mods:
                found = self._spread(self.program.field(spread), name, over_own=over_own)
                if found != MISSING:
                    return found
        return MISSING

    def _own_first(self, whole: Any, name: str) -> tuple[Any, ...]:
        for above, info, _ in self.program.index.ancestors(whole).chain:
            held = self.program.index.own(info, name) if info is not None else ()
            if held:
                return held, above
        return ()

    def getter(self, t: Any, name: str) -> str | None:
        """The symbol of the getter that reading *name* of the one type *t* runs."""
        static = t is not None and t[0] == "y"
        whole = self.whole(t[1] if static else t)
        held = self._own_first(whole, name)[:1] if whole is not None and whole[0] == "c" else ()
        read = (m.decl for own in held for m in own if is_static(m) == static)
        return next((decl.symbol_id for decl in read if "get" in decl.mods), None)

    def _from_outside(self, whole: Any, above: Type, name: str) -> Type:
        """A member that no class of the repo in front of *above*, which nobody has read,
        declares. It is that one's unless a class further down has the name."""
        if above is None or above[0] != "x":
            return None
        info = self.program.index.info(whole)
        if info is None or self.program.below(info, name):
            return None
        return ("x", f"{above[1]}.{name}", ())

    def _for(self, t: Type, info: Any, above: Any, receiver: Type) -> Type:
        """*t*, written in the type *info*, as *receiver* sees it."""
        if t is None:
            return None
        return substitute(t, {**self.program.filled(info, above[2]), ("v", info.key, THIS): receiver})

    def _read(self, held: Sequence[MemberInfo], above: Any, receiver: Type) -> Type:
        first, info = held[0], held[0].owner
        kinds = {m.decl.kind for m in held}
        if first.decl.kind == "member":
            return ("c", info.key, ()) if info is not None else None
        accessor = next((m for m in held if "get" in m.decl.mods), None)
        if accessor is not None:
            return self._for(self.program.returned(accessor), info, above, receiver)
        if any("set" in m.decl.mods for m in held):
            return self._for(self.program.parameter(first.id, 0), info, above, receiver) if first.decl.params else None
        if kinds <= {"function", "signature"}:
            return ("b", first.id, receiver, None)
        field = next(m for m in held if m.decl.kind not in ("function", "signature"))
        t = self._for(self.program.field(field), info, above, receiver)
        if field.decl.kind == "get" and t is not None:
            return self.call(t, ())
        return t

    def _of_all(self, t: Any, name: str) -> Type:
        """A member of an intersection."""
        unknown = False
        for part in t[1]:
            found = self.member(part, name) if part is not None else None
            if found is None or found[0] == "x":
                unknown = True
            elif found != MISSING:
                return found
        return None if unknown else MISSING

    def item(self, t: Type, key: Type, position: int | None) -> Type:
        """``t[key]``."""

        def of(arm: Any) -> Type:
            if arm[0] == "t" and position is not None:
                held: Type = arm[1][position] if position < len(arm[1]) else None
                return held
            if key is not None and key[0] == "l" and key[1] == STRING:
                return self.attribute(arm, key[2][0]) if len(key[2]) == 1 else None
            whole = self.whole(arm)
            if whole is None or whole[0] != "c":
                return None
            held_ = self._own_first(whole, "[]")
            return self._read(held_[0], held_[1], arm) if held_ else None

        return over(t, of)

    # -- Calls -------------------------------------------------------------

    def shapes(self, t: Any, *, construct: bool = False) -> list[Shape]:
        """The ways to call the one type *t*, none where that is not known."""
        if t is None:
            return []
        form = t[0]
        if form == "b":
            return [self._declared(m, t[2]) for m in self.program.signatures(self.program.member(t[1]))]
        if form == "g":
            local = self.local.local_shape(t) if self.local is not None else None
            return [local] if local is not None else []
        if form == "f":
            return [self._written(t)]
        if form == "y":
            return self._constructors(t[1])
        if form == "i":
            return [s for part in t[1] for s in self.shapes(part, construct=construct)]
        whole = self.whole(t) if form in ("c", "v") else None
        if whole is None or whole[0] != "c":
            return []
        held = self._own_first(whole, "new" if construct else "()")
        return [self._declared(m, whole) for m in held[0]] if held else []

    def _declared(self, info: MemberInfo, receiver: Type) -> Shape:
        program = self.program
        fixed: dict[Any, Type] = {}
        if info.owner is not None and receiver is not None:
            on = receiver[1] if receiver[0] == "y" else receiver
            whole = self.whole(on)
            above = program.as_ancestor(whole, info.owner.key) if whole and whole[0] == "c" else None
            if above is not None and above[2]:
                fixed = program.filled(info.owner, above[2])
            fixed["v", info.owner.key, THIS] = on
        return Shape(
            info.decl.params,
            lambda i: program.parameter(info.id, i),
            lambda: program.returned(info),
            fixed,
            info.params,
            info.decl.bounds,
        )

    @staticmethod
    def _written(t: Any) -> Shape:
        given = t[1] or ()
        params = tuple(Param("", None, None) for _ in given)
        if given and given[-1] is not None and given[-1][:2] == ("c", REST_OF):
            rest = given[-1][2][0]
            spread = rest is not None and rest[0] == "t"
            given = (*given[:-1], *(rest[1] if spread else (rest,)))
            params = (*params[:-1], *(Param("", None, None) for _ in rest[1])) if spread else (
                *params[:-1], Param("", None, REST))
        own = tuple(dict.fromkeys(p for one in t[1] or () for p in parameters_in(one) if p[1][:1] == "~"))
        return Shape(params, lambda i: given[i], lambda: t[2], {}, own)

    def _constructors(self, t: Type) -> list[Shape]:
        """The ways to make a *t*."""
        if t is None or t[0] != "c":
            return []
        index, program = self.program.index, self.program
        for above, info, _ in index.ancestors(t).chain:
            if info is None or above is None:
                break
            held = index.own(info, "constructor")
            if not held:
                continue
            own = program.params(info) if info.key == t[1] and not t[2] else ()
            fixed = {} if own else program.filled(info, above[2])
            made: Type = ("c", t[1], own) if own else t
            return [
                Shape(
                    m.decl.params,
                    lambda i, m=m: program.parameter(m.id, i),
                    lambda made=made: made,
                    fixed,
                    own,
                    info.fragments[0].decl.bounds,
                )
                for m in program.signatures(held[0])
            ]
        return []

    def call(self, t: Type, args: Arguments, targs: tuple[Type, ...] = ()) -> Type:
        return over(t, lambda arm: self._call(arm, args, targs)) if t is not None else None

    def _call(self, t: Any, args: Arguments, targs: tuple[Type, ...]) -> Type:
        if t[0] == "x":
            return None
        shapes = self.fitting(self.shapes(t), args)
        return join([self.result(s, args, targs) for s in shapes]) if shapes else None

    def construct(self, t: Type, args: Arguments, targs: tuple[Type, ...] = ()) -> Type:
        def of(arm: Any) -> Type:
            if arm[0] == "i":  # a class and a namespace that adds to it
                arm = next((p for p in arm[1] if p is not None and p[0] == "y"), arm)
            if arm[0] == "x":
                return arm
            if arm[0] != "y":
                shapes = self.fitting(self.shapes(arm, construct=True), args)
                return join([self.result(s, args, targs) for s in shapes]) if shapes else None
            made = arm[1]
            if made is None or made[0] != "c" or made[2]:
                return made
            info = self.program.index.info(made)
            if info is None or not info.fragments[0].decl.bounds:
                return made
            if targs:
                return ("c", made[1], tuple(self.program.filled(info, targs).values()))
            shapes = self.fitting(self._constructors(made), args)
            if not shapes:
                return ("c", made[1], tuple(self.program.filled(info, ()).values()))
            return self.result(shapes[0], args, ())

        return over(t, of)

    def fitting(self, shapes: list[Shape], args: Arguments) -> list[Shape]:
        """The signatures the call may mean: one, or several that nothing tells apart."""
        if len(shapes) < 2 or args is None:
            return shapes[:1] if len(shapes) == 1 else shapes
        possible = []
        for shape in shapes[:_MAX_SIGNATURES]:
            fits = self._fits(shape, args)
            if fits is not False:
                possible.append(shape)
            if fits:
                break
        return possible

    def _fits(self, shape: Shape, args: Sequence[Argument]) -> bool | None:
        spread = any(a.spread for a in args)
        if not spread and not shape.takes(len(args)):
            return False
        sure: bool | None = None if spread else True
        for i, arg in enumerate(args):
            if arg.spread:
                break
            wanted = shape.at(i)
            fits = self._takes(wanted, arg)
            if fits is False:
                return False
            sure = None if fits is None else sure
        return sure

    def _takes(self, wanted: Type, arg: Argument) -> bool | None:
        if wanted is None:
            return None
        if arg.constant is not None:
            held = arms(wanted)
            if any(_takes_text(arm, arg.constant) for arm in held):
                return True
            if held and all(_holds_no_text(arm, arg.constant) for arm in held):
                return False
        if arg.contextual:
            given = arg.type if arg.type is not None and arg.type[0] in ("g", "b", "f") else None
            return self.assignable(given, wanted) if given is not None else None
        return self.assignable(arg.type, wanted)

    def result(self, shape: Shape, args: Arguments, targs: tuple[Type, ...]) -> Type:
        ret = shape.ret()
        if ret is None:
            return None
        ret = substitute(ret, shape.fixed)
        if not shape.own or next(iter(parameters_in(ret)), None) is None:
            return ret
        return self.close(ret, shape, self.solve(shape, args, targs))

    def close(self, t: Type, shape: Shape, solved: dict[Any, Type]) -> Type:
        """*t* with no type parameter of the function left open."""
        whole = {}
        defaults = {b.param: b for b in shape.bounds}
        for own in shape.own:
            held = solved.get(own)
            if held is None or held == NEVER:
                bound = defaults.get(own[2])
                held = self.program.bound(own) if bound is not None and own[1][:1] != "~" else None
            whole[own] = held
        return substitute(t, whole)

    def solve(
        self, shape: Shape, args: Arguments, targs: tuple[Type, ...] = (), skip: int | None = None
    ) -> dict[Any, Type]:
        """The type parameters a call fixes. With *skip*, before the argument in that place
        is read: it asks what it is taken for."""
        if targs:
            return dict(zip(shape.own, targs, strict=False))
        solved: dict[Any, Type] = {}
        for later in (False, True):
            for i, arg in enumerate(args or ()):
                if arg.spread:
                    break
                if arg.contextual == later and not (later and skip is not None and i >= skip):
                    self.unify(shape.at(i), arg.type, solved)
        return solved

    def joined(self, types: Sequence[Type]) -> Type:
        """:func:`join`, or the class they all extend where they are too many for one."""
        found = join(types)
        if found is not None or any(t is None or arm[0] != "c" for t in types for arm in arms(t)):
            return found
        lines = [self.program.index.ancestors(arm).chain for t in types for arm in arms(t)]
        shared = set.intersection(*({above.type for above in line} for line in lines))
        nearest = next((above.type for above in lines[0] if above.type in shared), None)
        return nearest if nearest is not None and not from_library(nearest[1]) else None

    # -- Relations ---------------------------------------------------------

    def unify(self, wanted: Type, given: Type, solved: dict[Any, Type], depth: int = 0) -> None:
        """Fix the type parameters of *wanted* so that *given* is one."""
        if wanted is None or given is None or given == NEVER or depth > 8:
            return
        form = wanted[0]
        if form == "v":
            held = solved.get(wanted, NEVER)
            solved[wanted] = given if held == NEVER else join([held, given])
            return
        if next(iter(parameters_in(wanted)), None) is None:
            return
        if form == "u":
            self._unify_union(wanted, given, solved, depth)
        elif form == "i":
            for part in wanted[1]:
                self.unify(part, given, solved, depth + 1)
        elif form == "y":
            if given[0] == "y":
                self.unify(wanted[1], given[1], solved, depth + 1)
        elif form == "t":
            if given[0] == "t":
                for w, g in zip(wanted[1], given[1], strict=False):
                    self.unify(w, g, solved, depth + 1)
        elif form == "f":
            self._unify_function(self._written(wanted), given, solved, depth)
        elif form == "c":
            for arm in arms(given):
                self._unify_class(wanted, arm, solved, depth)

    def _unify_union(self, wanted: Any, given: Type, solved: dict[Any, Type], depth: int) -> None:
        opened = [w for w in wanted[1] if next(iter(parameters_in(w)), None) is not None]
        free = [w for w in opened if w[0] == "v"]
        rest = []
        for arm in arms(given):
            if arm in wanted[1]:
                continue
            fitting = [w for w in opened if w[0] != "v" and self.assignable(arm, w)]
            if fitting:
                self.unify(fitting[0], arm, solved, depth + 1)
            else:
                rest.append(arm)
        if rest and free:
            self.unify(free[0], join(rest), solved, depth + 1)

    def _unify_function(self, wanted: Shape, given: Type, solved: dict[Any, Type], depth: int) -> None:
        shapes = self.shapes(given)
        if not shapes:
            return
        shape = shapes[-1]
        for i in range(min(len(wanted.params), len(shape.params))):
            written = shape.params[i].type
            if written is not None and written[0] != "ctx":
                self.unify(wanted.param(i), shape.at(i), solved, depth + 1)
        handed = [Argument(type_=substitute(wanted.at(i), solved)) for i in range(len(wanted.params))]
        self.unify(wanted.ret(), self.result(shape, handed, ()), solved, depth + 1)

    def _unify_class(self, wanted: Any, given: Type, solved: dict[Any, Type], depth: int) -> None:
        call = self._own_first(wanted, "()") if given is not None and given[0] in ("b", "f", "g") else ()
        if call:
            self._unify_function(self._declared(call[0][0], wanted), given, solved, depth)
            return
        whole = self.whole(given)
        if wanted[1] == RECORD and whole is not None and whole[:2] != ("c", RECORD):
            self.unify(wanted[2][1], self.values(whole), solved, depth + 1)
            return
        if whole is None or whole[0] not in ("r", "c"):
            return
        self._unify_instance(wanted, whole, solved, depth)

    def _unify_instance(self, wanted: Any, whole: Any, solved: dict[Any, Type], depth: int) -> None:
        above = self.program.as_ancestor(whole, wanted[1]) if whole[0] == "c" else None
        pairs: Any = ()
        if above is not None:
            pairs = zip(wanted[2], above[2], strict=False)
        elif whole[0] == "c" and wanted[1].startswith(f"{GLOBALS}|") and wanted[2]:
            held = self.awaited(whole) if "Promise" in wanted[1] else self.element(whole)
            pairs = ((wanted[2][0], held),)
        else:
            self._unify_members(wanted, whole, solved, depth)
        for part, value in pairs:
            self.unify(part, value, solved, depth + 1)

    def values(self, t: Any) -> Type:
        """What any property of the object *t* may be."""
        if t[0] == "r":
            names: Iterable[str]
            if isinstance(t[1], int):
                names = self.local.local_names(t) if self.local is not None else ("...",)
            else:
                names = dict.fromkeys(name for name, _, _ in self.program.properties(t))
        elif t[0] == "c" and (info := self.program.index.info(t)) is not None and info.kind != "class":
            if self.program.index.own(info, "[]"):
                return self.item(t, None, None)
            index = self.program.index
            names = [
                name
                for name in index.names(info)
                if index.own(info, name)[0].decl.kind not in ("spread", "computed", "signature")
            ]
        else:
            return None
        return self.joined([self.attribute(t, name) for name in names]) if "..." not in names else None

    def _unify_members(self, wanted: Any, given: Any, solved: dict[Any, Type], depth: int) -> None:
        """Two types that share no declaration, by what both have."""
        info = self.program.index.info(wanted)
        if info is None or depth > 3 or len(names := tuple(self.program.index.names(info))) > 20:
            return
        fixed = self.program.filled(info, wanted[2])
        for name in names:
            held = self.program.index.own(info, name)
            if held[0].decl.kind != "field":
                continue
            asked = substitute(self.program.field(held[0]), fixed)
            if next(iter(parameters_in(asked)), None) is not None:
                self.unify(asked, self.attribute(given, name), solved, depth + 1)

    def assignable(self, given: Type, wanted: Type) -> bool | None:
        """Whether a *given* can go where a *wanted* is asked for, None for not known."""
        if wanted is None or given is None:
            return None
        if given == wanted or wanted[0] == "v":
            return True
        if given[0] == "u":
            return _all(self.assignable(arm, wanted) for arm in given[1])
        if wanted[0] == "u":
            return _any(self.assignable(given, arm) for arm in wanted[1])
        if NULL in (given, wanted):
            return None if given == NULL else False
        return self._one_to_one(given, wanted)

    def _one_to_one(self, given: Any, wanted: Any) -> bool | None:
        """:meth:`assignable` for two types that are no union."""
        if wanted[0] == "l":
            return None if self.assignable(given, wanted[1]) else False
        given = self.bound(given)
        if given is None or "x" in (given[0], wanted[0]) or "i" in (given[0], wanted[0]):
            return None
        return self._to_form(given, wanted)

    def _to_form(self, given: Any, wanted: Any) -> bool | None:
        if wanted[0] in ("f", "y"):
            return self._to_function(given, wanted)
        if wanted[0] == "t":
            return None if given[0] in ("t", "c") and not _is_plain(given) else False
        if wanted[0] != "c":
            return None
        return self._to_plain(given, wanted) if _is_plain(wanted) else self._to_class(given, wanted)

    def _to_function(self, given: Any, wanted: Any) -> bool | None:
        if wanted[0] == "f" and wanted[2] is not None and wanted[2][:2] == ("c", IS):
            ret = self.call(given, None)
            return ret[:2] == ("c", IS) if ret is not None else None
        if given[0] in _CALLABLE:
            return True if (given[0] == "y") == (wanted[0] == "y") else None
        return False if _is_plain(given) or given[0] == "t" or given[1] == ARRAY else None

    def _to_plain(self, given: Any, wanted: Any) -> bool | None:
        if _is_plain(given):
            return bool(given[1] == wanted[1])
        info = self.program.index.info(given) if given[0] == "c" else None
        return None if info is not None and info.kind == "enum" else False

    def _to_class(self, given: Any, wanted: Any) -> bool | None:
        whole = self.whole(given)
        if whole is not None and whole[0] == "c":
            if (above := self.program.as_ancestor(whole, wanted[1])) is not None:
                pairs = zip(above[2], wanted[2], strict=False)
                return True if all(self.assignable(g, w) is not False for g, w in pairs) else None
            if whole[1] == ARRAY and self._own_first(wanted, "()"):
                return False
        return False if wanted[1] == ARRAY and (_is_plain(given) or given[0] in _CALLABLE) else None

    def subclass(self, t: Type, of: Type) -> bool | None:
        """Whether every *t* is an *of*, for a test at run time."""
        whole, wanted = self.whole(t), self.whole(of)
        if whole is None or wanted is None:
            return None
        if whole == wanted:
            return True
        if whole[0] != "c" or wanted[0] != "c":
            return None
        if self.program.as_ancestor(whole, wanted[1]) is not None:
            return True
        if self.program.index.ancestors(whole).gap is not None:
            return None
        kinds = [self.program.index.info(one) for one in (whole, wanted)]
        return False if all(i is not None and i.kind == "class" for i in kinds) else None

    # -- Loops and promises ------------------------------------------------

    def awaited(self, t: Type) -> Type:
        return self.program.awaited(t)

    def element(self, t: Type, waits: bool = False) -> Type:
        """What a loop over a *t* gives, one turn at a time."""

        def of(arm: Any) -> Type:
            if arm[0] == "t":
                return join(arm[1]) if arm[1] else None
            whole = self.whole(arm)
            if whole is None or whole[0] != "c":
                return None
            if whole == STRING:
                return STRING
            for name in ("Iterable", "AsyncIterable"):
                held = self.program.as_ancestor(whole, builtin(name)[1])
                if held is not None and held[2]:
                    first: Type = held[2][0]
                    return self.awaited(first) if waits else first
            sign = "[Symbol.asyncIterator]" if waits else "[Symbol.iterator]"
            turns = self.call(self.attribute(arm, sign), ())
            return self.element(turns, waits) if turns is not None and turns != t else None

        return over(t, of) if t is not None else None

    def part(self, t: Type, at: int, rest: bool) -> Type:
        """What an array pattern takes from a *t* in place *at*, or from there on."""

        def of(arm: Any) -> Type:
            if arm[0] == "t":
                if rest:
                    return ("t", arm[1][at:], ())
                held: Type = arm[1][at] if at < len(arm[1]) else None
                return held
            each = self.element(arm)
            return array(each) if rest else each

        return over(t, of) if t is not None else None


#: The forms of what a call can be made on.
_CALLABLE = ("b", "f", "g", "y")


def _is_plain(t: Any) -> bool:
    """Whether *t* is a string, a number or another value that is no object."""
    return bool(t[0] == "c" and t[1] in PLAIN)


def _takes_text(wanted: Any, constant: str) -> bool:
    if wanted is None or wanted[0] == "v" or wanted == STRING:
        return True
    return bool(wanted[0] == "l" and wanted[1] == STRING and constant in wanted[2])


def _holds_no_text(wanted: Any, constant: str) -> bool:
    """Whether *wanted* is values written out, none of them the text *constant*. One text
    can be written in several ways with a backslash."""
    if wanted is None or wanted[0] != "l":
        return False
    return not any("\\" in text for text in (constant, *wanted[2]))


def _all(fits: Iterable[bool | None]) -> bool | None:
    held = list(fits)
    return False if False in held else None if None in held else True


def _any(fits: Iterable[bool | None]) -> bool | None:
    held = list(fits)
    return True if True in held else None if None in held else False


__all__ = ["Argument", "Arguments", "Operations", "Shape", "from_library", "over"]
