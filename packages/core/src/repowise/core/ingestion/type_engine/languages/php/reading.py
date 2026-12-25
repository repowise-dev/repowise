"""The value of the expressions a PHP body, or one part of a header, is made of.

The lowering has settled which definitions reach a variable, so nothing here walks
statements: a definition is evaluated when a value needs it, once. A form that no
reader below is written for has no known type.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import Any

from ...definitions import NEVER, Definitions, Frame, arms, join, kept
from ...evaluate import OUTSIDE, Answer, LimitError
from ...facts import REST, Body, TRef
from ...index import MemberInfo
from ...types import NULL, Type, bounded, mentions, parameters_in, substitute
from .names import BY_REF
from .program import Found, Program
from .unify import unify
from .values import (
    BOTH,
    EMPTY,
    MISSING,
    is_array,
    is_both,
    is_object,
    is_scalar,
    is_static,
    scalar,
    static_of,
    vague,
)

#: More functions than this and a call may run anything.
_MAX_TARGETS = 4

#: What a framework gives a class that no code declares: ``(program, type, name)``.
Magic = Callable[[Program, Type, str], "Type | None"]


class PhpReader(Definitions):
    """The expressions of one body, or of one part of a header."""

    def __init__(self, program: Program, member: MemberInfo, magic: Magic) -> None:
        super().__init__(program.index, member)
        self._program = program
        self._magic = magic

    def type_of(self, value: Any) -> Type:
        return value  # type: ignore[no-any-return]

    def subclass(self, t: Type, of: Type) -> bool | None:
        return self._program.subclass(t, of)

    # -- Sites -------------------------------------------------------------

    def walk(self, body: Body) -> dict[int, Answer]:
        defs, sites, *handed = body.root  # type: ignore[misc]
        env = Frame(self.member.place, defs)
        if handed:
            self._hand_over(handed[0], env)
        return {site: self._site(expr, env) for site, expr in enumerate(sites)}

    def _hand_over(self, handed: Any, env: Frame) -> None:
        """A variable given to a function that takes it by reference may hold anything the
        function assigns. Ceiling: before that call as well as behind it."""
        written: dict[int, Type] = {}
        for target, at, label, numbers in handed:
            names = target[1] if target[0] == "func" else target[2:]
            if not any(self._program.is_by_ref(_simple(name)) for name in names):
                continue
            for arm in arms(self.value(target, env)):
                member = self.index.member(arm[1]) if arm is not None and arm[0] == "b" else None
                place = _position(member.decl.params, at, label) if member is not None else None
                if member is None or place is None or member.decl.params[place].mode != BY_REF:
                    continue
                given = self.index.parameter(member, place)
                for number in numbers:
                    written[number] = join([self._definition(number, env), given])
        if written:
            env.known = [dict(written)]

    def _site(self, expr: Any, env: Frame) -> Answer:
        try:
            t = self.read(expr, env)
        except (LimitError, RecursionError):
            return Answer(unknown="limit")
        if t is None or t in (NEVER, NULL):
            return Answer(unknown="receiver", candidates=self._declared_twice(expr, t))
        if t == MISSING:
            return Answer(unknown="member")
        targets: dict[str, None] = {}
        for arm in arms(t):  # type: ignore[arg-type]
            symbol = self._symbol(arm)
            if symbol is None:
                return Answer(unknown="no_symbol")
            if symbol:
                targets[symbol] = None
        if len(targets) > _MAX_TARGETS:
            return Answer(unknown="dynamic")
        if targets:
            return Answer(tuple(targets))
        return Answer(unknown="member") if self._maybe_ours(expr, env) else OUTSIDE

    def _declared_twice(self, expr: Any, t: Type) -> tuple[str, ...]:
        """What a name that several files declare may mean."""
        if t is not None or expr is None:
            return ()
        of = expr[1] if expr[0] == "method" else expr
        found: Iterable[str | None] = ()
        if expr[0] == "func":
            found = [one.decl.symbol_id for one in self._program.functions(expr[1]) or ()]
        elif of is not None and of[0] == "class" and of[1] is not None and of[1][0] == "n":
            declared = self._program.named_all(of[1][1])
            if of is expr:
                found = [info.symbol_id for info in declared]
            else:
                hits = [self._program.find(("c", info.key, ()), expr[2]) for info in declared]
                found = [hit.member.decl.symbol_id for hit in hits if isinstance(hit, Found)]
        listed = tuple(dict.fromkeys(symbol for symbol in found if symbol))
        return listed if len(listed) > 1 else ()

    def _maybe_ours(self, expr: Any, env: Frame) -> bool:
        """Whether a call that runs code outside the repo by its declared type may run
        the repo's: a class below the receiver's has the member, or a ``__call``."""
        if expr is None or expr[0] != "method" or expr[1][0] == "parent":
            return False
        held, exact = self.value(expr[1], env), _is_exact(expr)
        return any(self._program.reaches(one, expr[2], exact) for one in self._on(held) or ())

    def _symbol(self, t: Any) -> str | None:
        """The symbol a call of *t* runs, "" for one outside the repo, None for none."""
        if t[0] == "b":
            member = self.index.member(t[1])
            assert member is not None
            return "" if member.library else member.decl.symbol_id
        if t[0] == "y":
            info = self.index.info(self._program.seen(t[1]))
            if info is None:
                return "" if t[1] is not None and t[1][0] == "x" else None
            return "" if info.library else info.symbol_id
        return "" if t[0] == "x" else None

    # -- Values ------------------------------------------------------------

    def _read_lit(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        if len(expr) > 2 and expr[1] == "string" and "\\" in expr[2]:
            full = expr[2].replace("\\\\", "\\").lstrip("\\").lower()
            named = self._program.named(full, (), env.at)
            if named is not None and named[0] == "c":
                return ("y", named)
        return scalar(expr[1])

    def _read_never(self, _expr: Any, _env: Frame, _wanted: Type = None) -> Type:
        return NEVER

    def _read_this(self, _expr: Any, env: Frame, _wanted: Type = None) -> Type:
        owner = env.at.owner
        return static_of(owner.key) if owner is not None and owner.kind != "functions" else None

    def _read_param(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        owner = env.at.owner
        if self.member.name == expr[1]:
            return self._program.parameter(self.member, expr[2])
        held = self.index.own(owner, expr[1]) if owner is not None else ()
        return self._program.parameter(held[0], expr[2]) if held else None

    def _read_given(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        """A parameter of a closure."""
        _, written, handed, rest = expr
        t = self.index.resolve(written, env.at)
        if t is None and handed is not None:
            t = self.read(handed, env)  # type: ignore[assignment]
        return ("a", t) if rest else t

    def _read_typed(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        t = self.index.resolve(expr[1], env.at)
        return t if t is not None or expr[2] is None else self.value(expr[2], env)

    def _read_assigned(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        given = self.value(expr[2], env)
        if not vague(given):
            return given
        declared = self.value(expr[1], env)
        return given if declared in (None, MISSING) else declared

    def _read_either(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return join([self.value(one, env) for one in expr[1]])

    def _read_coalesce(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        first, second = self.value(expr[1], env), self.value(expr[2], env)
        if first is None:
            return None
        return join([*(a for a in arms(first) if a != NULL), second])

    # -- Classes -----------------------------------------------------------

    def _read_class(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        t = self.index.resolve(expr[1], env.at)
        return ("y", t) if t is not None else None

    def _read_classof(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        held = self.value(expr[1], env)
        if held is None:
            return None
        return join([a if a is not None and a[0] == "y" else ("y", a) for a in arms(held)])

    @kept
    def _read_new(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        held = self.value(expr[1], env)
        made: list[Type] = []
        for arm in arms(held):
            if arm is None or arm[0] != "y":
                return None
            made.append(self._constructed(arm[1], expr[2], env))
        return join(made)

    def _constructed(self, t: Type, given: Any, env: Frame) -> Type:
        """A new *t*, its type arguments those its constructor is given."""
        info = self.index.info(t)
        if info is None or t is None or t[2] or not (params := self.index.parameters(info)):
            return t
        found = self._program.find(t, "__construct()")
        if not isinstance(found, Found) or found.member.owner is not info:
            return t
        fixed = self._fixed_by(found.member, {}, given, env, info.key)
        return ("c", info.key, tuple(fixed.get(p) for p in params)) if any(fixed.values()) else t

    # -- Members -----------------------------------------------------------

    def _on(self, t: Type) -> list[Type] | None:
        """The types a member may be read on where *t* stands before the arrow, None where
        one of them is not known."""
        found: list[Type] = []
        for arm in arms(t):
            if arm is not None and arm[0] == "y":
                arm = arm[1]
                if arm is not None and arm[0] == "u":
                    found += arm[1]
                    continue
            if arm is None:
                return None
            if arm[0] == "v" and not is_static(arm):
                bound = self._program.seen(arm)
                if bound is None:
                    return None
                found += arms(bound)
            elif arm != NULL and not is_scalar(arm) and not is_array(arm):
                found.append(arm)
        return found

    def _member(self, held: Type, name: str, receiver: Type = None) -> Type:
        """The values the member *name* may be: functions as themselves, anything else as
        what it holds."""
        if held is not None and (held[0] == "c" or is_static(held)):
            return self._one(held, name, receiver or held)
        on = self._on(held)
        if on is None:
            return None
        read: list[Type] = []
        for one in on:
            t = self._one(one, name, receiver or one)
            if t is None:
                return None
            if t != MISSING:
                read.append(t)
        return join(read) if read else MISSING

    def _one(self, t: Type, name: str, receiver: Type) -> Type:
        if t is not None and t[0] == "f":
            t = ("x", "closure", ())
        found = self._program.find(t, name)
        if not isinstance(found, Found):
            magic = self._magic(self._program, t, name) if t is not None else None
            return magic if magic is not None else found
        member = found.member
        if member.is_function:
            return ("b", member.id, found.lent or receiver, None)
        return self._program.result(found, receiver)

    def _owner(self, expr: Any, env: Frame) -> tuple[Type, Type]:
        """What a member is looked up on, and what its code sees as ``$this``."""
        if expr is not None and expr[0] == "parent":
            return self.value(expr[1], env), self._read_this(None, env)
        return self.value(expr, env), None

    def _read_prop(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        held, receiver = self._owner(expr[1], env)
        t = self._member(held, expr[2], receiver)
        return None if t == MISSING or (t is not None and _is_member(t)) else t

    _read_const = _read_prop

    @kept
    def _read_method(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        held, receiver = self._owner(expr[1], env)
        return self._member(held, expr[2], receiver)

    def _read_func(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return self._program.function(expr[1], env.at)

    # -- Calls -------------------------------------------------------------

    @kept
    def _read_call(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        target = self.value(expr[1], env)
        if target is None or target == MISSING:
            return None
        exact = _is_exact(expr[1])
        return join([self._returned(arm, expr[2], env, exact) for arm in arms(target)])

    def _returned(self, target: Type, given: Any, env: Frame, exact: bool = False) -> Type:
        if target is None:
            return None
        if target[0] == "f":
            return target[2]  # type: ignore[no-any-return]
        if target[0] in ("c", "v"):
            invoked = self._member(target, "__invoke()")
            return self._returned(invoked, given, env) if invoked is not None else None
        if target[0] != "b":
            return None
        found = self._bound(target)
        if found is None:
            return None
        member = found.typed or found.member
        chosen = _chosen(member, given)
        if chosen is None:
            t = self._program.result(found, target[2], exact)
        else:
            t = self._program.chosen(found, chosen, target[2])
        return t if t is None or not mentions(t, member.id) else self._settled(t, found, given, env)

    def _settled(self, t: Any, found: Found, given: Any, env: Frame) -> Type:
        """*t*, returned by *found*, with the function's own type parameters as the
        arguments *given* fix them."""
        member, held = (
            (found.typed, found.typed_fixed) if found.typed else (found.member, found.fixed)
        )
        fixed = self._fixed_by(member, held, given, env, member.id)
        # Without the argument it comes from, one arm of a union (``app()``) is not meant.
        left = NEVER if t[0] == "u" else None
        return substitute(
            t,
            {
                p: (fixed[p] or self._program.seen(p))
                if p in fixed
                else left or self._program.seen(p)
                for p in parameters_in(t)
                if p[1] == member.id
            },
        )

    def _bound(self, target: Any) -> Found | None:
        """The function *target* names, as its receiver has it."""
        member = self.index.member(target[1])
        if member is None or member.owner is None or member.owner.kind == "functions":
            return Found(member, {}) if member is not None else None
        for one in self._on(target[2]) or ():
            found = self._program.find(one, member.name)
            if isinstance(found, Found) and found.member is member:
                return found
        # Read through another name (``use T { a as b; }``).
        return Found(member, self._program.fixed(member.owner, None))

    def _fixed_by(
        self, member: MemberInfo, bound: Any, given: Any, env: Frame, owner: str, skip: int = -1
    ) -> dict[Any, Type]:
        """The type parameters of *owner* that the arguments *given* to *member* fix, None
        for one they should and do not."""
        found: dict[Any, Type] = {}
        asked: dict[Any, None] = {}
        params = member.decl.params
        for at, (label, value) in enumerate(given):
            i = _position(params, at, label)
            if i is None or at == skip:
                continue
            wanted = self.index.parameter(member, i)
            if wanted is None or not mentions(wanted, owner):
                continue
            t = self.value(value, env)
            t = self._program.element(t) if label == "..." else t
            unify(substitute(wanted, bound), t, owner, found, self._program)
            asked.update(dict.fromkeys(p for p in parameters_in(wanted) if p[1] == owner))
        return {p: found.get(p) for p in asked}

    def _read_handed(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        """Parameter *i* of a closure that is argument *at* of a call of *target*."""
        _, called, given, at, i = expr
        target = self.value(called, env)
        read: list[Type] = []
        for arm in arms(target):
            if arm is None:
                return None
            if arm[0] != "b":
                return None
            found = self._bound(arm)
            if found is None:
                return None
            member = found.member
            position = _position(member.decl.params, at, given[at][0])
            if position is None:
                return None
            written = self.index.parameter(member, position)
            wanted = self._program.received(written, found.fixed, arm[2])
            wanted = next((a for a in arms(wanted) if a is not None and a[0] == "f"), None)
            if wanted is None or wanted[1] is None or i >= len(wanted[1]):
                return None
            t = wanted[1][i]
            if t is not None and mentions(t, member.id):
                fixed = self._fixed_by(member, found.fixed, given, env, member.id, at)
                t = substitute(t, {p: fixed.get(p) for p in parameters_in(t) if p[1] == member.id})
            read.append(t)
        return join(read)

    @kept
    def _read_closure(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        _, params, ret, value, yields = expr
        types = tuple(self.index.resolve(p, env.at) for p in params)
        made = self.index.resolve(ret, env.at)
        if vague(made) and not yields:
            worked_out = self.value(value, env)
            made = made if worked_out in (None, NEVER) else worked_out
        return bounded(("f", types, made, False, None))

    # -- Arrays ------------------------------------------------------------

    def _read_list(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return ("a", _element(join([self.value(one, env) for one in expr[1]])))

    def _read_shape(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        held = dict(zip(expr[1], [self.value(one, env) for one in expr[2]], strict=True))
        return bounded(("t", tuple(held.values()), tuple(held)))

    def _read_toarray(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        t = self.value(expr[1], env)
        return t if t is not None and all(map(is_array, arms(t))) else ("a", None)

    def _read_each(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        return self._program.element(self.value(expr[1], env))

    def _read_yielded(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        t = join([self.value(one, env) for one in expr[1]])
        return ("c", "~|generator", (None, _element(t), None, None))

    def _read_item(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        key = (
            expr[2][2] if expr[2] is not None and expr[2][0] == "lit" and len(expr[2]) > 2 else None
        )
        read: list[Type] = []
        for arm in arms(self.value(expr[1], env)):
            if arm is None:
                return None
            if arm[0] == "t":
                read += (
                    [arm[1][arm[2].index(key)]] if key in arm[2] else arm[1] if key is None else []
                )
            elif arm[0] == "a":
                read.append(arm[1])
            elif arm[0] in ("c", "v"):
                got = self._member(arm, "offsetget()")
                read.append(self._returned(got, (), env) if got not in (None, MISSING) else None)
            elif arm != NULL and not is_scalar(arm):
                return None
        return join(read)

    def _read_put(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        _, base, key, value = expr
        held, given = self.value(base, env), self.value(value, env)
        name = key[2] if key is not None and key[0] == "lit" and len(key) > 2 else None
        read: list[Type] = []
        for arm in arms(held) or (EMPTY,):
            if arm is None:
                return None
            if arm == NULL:
                arm = EMPTY
            if arm is not None and arm[0] == "t" and name is not None:
                shape = dict(zip(arm[2], arm[1], strict=True))
                shape[name] = given
                read.append(bounded(("t", tuple(shape.values()), tuple(shape))))
            elif arm is not None and is_array(arm):
                read.append(("a", join([*(arm[1] if arm[0] == "t" else (arm[1],)), given])))
            else:
                read.append(arm)
        return join(read)

    def _read_sum(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        left, right = self.value(expr[1], env), self.value(expr[2], env)
        if any(is_array(a) for t in (left, right) for a in arms(t)):
            return (
                "a",
                _element(join([self._program.element(left), self._program.element(right)])),
            )
        return scalar("int")

    # -- Tests -------------------------------------------------------------

    def _read_kept(self, expr: Any, env: Frame, _wanted: Type = None) -> Type:
        """What a test or an assignment said of a property, or of a call without arguments,
        behind a call of *target* on the same object."""
        _, before, target, name = expr
        t = self.value(before, env)
        called = self.value(target, env)
        if called == MISSING or not any(self._program.writes(a, name) for a in arms(called)):
            return t
        return join([t, self._declared_as(before, env)])

    def _declared_as(self, expr: Any, env: Frame) -> Type:
        """What *expr* is without what tests and assignments say of it."""
        if expr is not None and expr[0] == "use":
            return join([self._declared_as(env.defs[number], env) for number in expr[1]])
        if expr is not None and expr[0] in ("narrow", "assigned", "kept"):
            return self._declared_as(expr[1], env)
        return self.value(expr, env)

    def narrowed(self, held: Type, test: Any, truth: bool, env: Frame) -> Type:
        """What *held* is behind ``instanceof`` with the class expression *test*."""
        named = arms(self.value(test, env))
        wanted = [arm[1] for arm in named if arm is not None and arm[0] == "y" and arm[1]]
        if len(wanted) < len(named) or (held is None and not truth):
            return held
        if not truth:
            return join([self._without(arm, wanted) for arm in arms(held)])
        fits: list[Type] = []
        both: list[Type] = []
        for arm in filter(is_object, arms(held)):
            if any(self.subclass(arm, one) for one in wanted):
                fits.append(arm)
                continue
            for one in wanted:
                if self._replaces(one, arm):
                    fits.append(one)
                else:
                    both.append(self._both(one, arm))
        return join(fits or both or wanted)

    def _replaces(self, one: Type, held: Any) -> bool:
        """Whether an object *held* that is a *one* is no more than that."""
        below = self.subclass(one, held)
        return bool(below) or (below is None and held[0] == "x" and not is_both(held))

    def _without(self, t: Any, tested: Sequence[Type]) -> Type:
        """*t*, which is none of the classes *tested*."""
        if is_both(t):
            left = tuple(one for one in t[2] if self._without(one, tested) != NEVER)
            return ("x", BOTH, left) if len(left) > 1 else left[0] if left else NEVER
        gone = any(self.subclass(t, one) for one in tested)
        return NEVER if gone else t  # type: ignore[no-any-return]

    def _both(self, one: Any, other: Any) -> Type:
        """An object that is *one* and *other*, a class in front of an interface."""
        held = [*one[2]] if is_both(one) else [one]
        held += [t for t in (other[2] if is_both(other) else [other]) if t not in held]
        return bounded(("x", BOTH, tuple(sorted(held, key=self._is_interface))))

    def _is_interface(self, t: Type) -> bool:
        info = self.index.info(self._program.seen(t))
        return info is not None and info.kind == "interface"


def _is_exact(called: Any) -> bool:
    """Whether *called* is a method of the very class that is written before it
    (``Foo::bar()``, ``parent::bar()``), not of one below."""
    if called is None or called[0] != "method" or called[1] is None:
        return False
    of = called[1]
    return bool(of[0] == "parent" or (of[0] == "class" and of[1] != ("static",)))


def _simple(name: str) -> str:
    """The last part of the name of a function or method."""
    return name.rpartition("\\")[2].removesuffix("()")


def _element(t: Type) -> Type:
    return None if t == NEVER else t


def _is_member(t: Any) -> bool:
    return t[0] in ("b", "y") or (t[0] == "x" and "::" in t[1])


def _chosen(member: MemberInfo, given: Any) -> TRef:
    """The arm of ``($x is null ? A : B)`` that a call with *given* returns, None where
    the return type is not of that form or the call leaves it open."""
    written = member.decl.ret
    if written is not None and written[0] == "doc":
        written = written[2]
    if written is None or written[0] != "if":
        return None
    _, name, null, other = written
    params = member.decl.params
    place = next((i for i, p in enumerate(params) if p.name == name), None)
    if place is None or any(label == "..." for label, _ in given):
        return None
    passed = [v for at, (label, v) in enumerate(given) if _position(params, at, label) == place]
    value = passed[0] if passed else params[place].default
    if value is None:
        return None
    if value[0] == "null":
        return null
    return other if value[0] in ("lit", "shape", "list", "new", "classof", "closure") else None


def _position(params: Sequence[Any], at: int, label: str | None) -> int | None:
    """Which of *params* the argument *at* goes to."""
    if label is not None and label != "...":
        return next((i for i, p in enumerate(params) if p.name == label), None)
    if at < len(params):
        return at
    return len(params) - 1 if params and params[-1].mode == REST else None
