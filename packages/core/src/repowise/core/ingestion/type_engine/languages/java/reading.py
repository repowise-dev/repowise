"""Reads one Java body: what each called name runs, and the types that says so.

A call is read in two steps. :meth:`JavaReader._select` finds its method from the
arguments, which is all an overload is chosen by. :meth:`JavaReader._finish` works out
the type parameters, for which the place of the call may be needed (``List<A> l =
new ArrayList<>()``), and reads the lambdas with what they are given then.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from typing import TYPE_CHECKING, Any

from ...evaluate import OUTSIDE, Answer
from ...index import Index, MemberInfo, TypeInfo
from ...relate import Bindings, Relations
from ...types import (
    NO_IMPORT,
    NULL,
    Type,
    agrees,
    bound_of,
    erase,
    is_open,
    parameters_in,
    substitute,
)
from ...values import Deferred, Hit, Namespace, TypeName, Value
from ...walk import Env, Walker, _Function
from .choosing import Candidate, Chooser, Shape
from .constants import NOT_CONSTANT, Constants
from .known import BOOLEAN, BOX, CLASS, OBJECT, STRING, UNBOX, VOID, WIDER, boxed, library
from .names import handed, nested, outermost, resource, view_binding

if TYPE_CHECKING:
    from .frontend import Java

_INT, _DOUBLE = library("int"), library("double")
#: What the methods give that every value has.
_GIVEN: dict[str, Type] = {
    "equals": BOOLEAN,
    "hashCode": _INT,
    "toString": STRING,
}
_COMPARES = frozenset({"==", "!=", "<", ">", "<=", ">=", "&&", "||"})
_SHIFTS = frozenset({"<<", ">>", ">>>"})
#: The numbers that the types take which an ``int`` constant can become.
_NARROW: dict[Type, tuple[int, int]] = {
    library("byte"): (-(2**7), 2**7 - 1),
    library("short"): (-(2**15), 2**15 - 1),
    library("char"): (0, 2**16 - 1),
}
#: Expressions whose type comes from the place they stand in.
_OPEN = frozenset({"lambda", "ref"})


@dataclass(slots=True)
class Selected:
    """A call whose method is chosen."""

    candidates: list[Candidate]
    args: list[Any]
    targs: tuple[Type, ...] = ()
    #: The type an ``new X<>(..)`` makes, its type parameters open.
    made: Type = None
    #: What the call gives when no method of it is known.
    known: Type = None
    #: The class body written behind it, and where.
    local: tuple[Any, Env] | None = None


@dataclass(slots=True)
class Pending:
    """An argument that is a call whose type the parameter may still settle."""

    call: Selected
    #: Its type as far as the call alone says it.
    type: Type


@dataclass(slots=True)
class Inferred:
    """An argument whose type arguments its place may still change."""

    type: Type
    #: What each arm of a ``switch`` or a ``? :`` gives, where each has to fit by itself.
    arms: tuple[Type, ...] = ()


class Referred:
    """The methods that ``target::name`` can mean."""

    def __init__(self, hits: Sequence[Hit], by_type: bool, on: Type, made: Type) -> None:
        self.hits = hits
        #: Whether the target is a type, so that the first argument may be the receiver.
        self.by_type = by_type
        self.on = on
        #: What ``X::new`` makes.
        self.made = made

    def takes(self, count: int, chooser: Chooser) -> bool:
        if self.made is not None and not self.hits:
            return count == 0
        if chooser.by_count(self.hits, count):
            return True
        return self.by_type and count > 0 and bool(chooser.by_count(self.hits, count - 1))


class JavaRelations(Relations):
    """Inference where two arguments of one type parameter meet in what both are."""

    def unify(self, p: Type, a: Type, owner: str, bound: Bindings) -> None:
        if p is not None and p[0] == "w":
            return self._unify_wildcard(p, a, owner, bound)
        if bound_of(a) is None or a == NULL:
            return
        if p is not None and p[0] == "v" and p[1] == owner:
            before = bound.get(p)
            if before is not None and agrees(before, a):
                # One of the two says more: often one argument, read again at its place.
                a = before if is_open(a) else a
            elif before is not None:
                a = self.lang.joined((bound_of(before), bound_of(a)), self.index)
            bound[p] = a
            return
        super().unify(p, bound_of(a), owner, bound)

    def _unify_wildcard(self, p: Any, a: Type, owner: str, bound: Bindings) -> None:
        if p[2] == "super" and p[1] in bound:
            # What takes an ``Object`` takes what is known of it already.
            return
        if a is not None and a[0] == "w" and a[2] != "raw":
            a = handed(a) if p[2] == "extends" else bound_of(a)
        self.unify(p[1], a, owner, bound)


class JavaReader(Walker):
    def __init__(self, index: Index, member: MemberInfo, lang: Java) -> None:
        super().__init__(index, member)
        self.lang: Java = lang
        #: What the arms of each ``switch`` around give.
        self._arms: list[tuple[list[tuple[Type, Any, Env]], Type]] = []
        #: Whether each call that is a lambda's body gives a value.
        self._values: dict[int, bool] = {}

    @cached_property
    def relations(self) -> Relations:
        return JavaRelations(self.index, frozenset())

    @cached_property
    def _chooser(self) -> Chooser:
        return Chooser(self)

    def _joined(self, arms: list[Type], wanted: Type = None) -> Type:
        numbers = [UNBOX.get(t, t) for t in arms]
        if any(t in WIDER for t in arms) and all(t in WIDER for t in numbers):
            return _widest(numbers)
        return self.lang.joined(arms, self.index) or wanted

    def _read_choice(self, expr: Any, env: Env, wanted: Type) -> Value:
        return self._one_of(self._given_by(expr, env, wanted), wanted)

    def _given_by(self, expr: Any, env: Env, wanted: Type) -> list[tuple[Type, Any, Env]]:
        return [(self.given(arm, at, wanted), arm, at) for arm, at in self._arms_of(expr, env)]

    def _arms_of(self, expr: Any, env: Env) -> list[tuple[Any, Env]]:
        """The arms of the ``? :`` *expr*, each with the scope it is read in."""
        when_true, when_false = self._test(expr[1], env)
        yes, no = expr[2]
        return [(yes, _with(env, when_true)), (no, _with(env, when_false))]

    def tried_arms(self, arg: Deferred) -> list[Any]:
        """The arms of the ``? :`` *arg*, as arguments that are not settled yet."""
        recording, self._recording = self._recording, False
        try:
            return [self.argument(arm, at) for arm, at in self._arms_of(arg.expr, arg.env)]
        finally:
            self._recording = recording

    def _one_of(self, arms: list[tuple[Type, Any, Env]], wanted: Type) -> Type:
        """The type of a ``? :`` or a ``switch`` that gives one of *arms*, each with what is
        written there and where. Numbers are worked with as numbers unless all are of one
        type."""
        types = [t for t, _, _ in arms]
        plain = [UNBOX.get(t, t) for t in types]
        if len(set(types)) == 1 and types[0] != NULL:
            return types[0] or wanted
        if set(plain) != {BOOLEAN} and not WIDER.keys() >= set(plain):
            return self._joined(types, wanted)
        narrow = [t for t in plain if t != _INT]
        small = _widest(narrow) if narrow and _INT in plain else None
        return self._with_constants(small, arms) if small in _NARROW else _widest(plain)

    def _with_constants(self, small: Type, arms: list[tuple[Type, Any, Env]]) -> Type:
        """The type of *arms* that are of the type *small* and ``int``: an ``int`` constant
        that fits takes the type of the others."""
        low, high = _NARROW[small]
        ints = [(t, e, at) for t, e, at in arms if UNBOX.get(t, t) == _INT]
        held = [self._constants.fold(e, at) if t == _INT else NOT_CONSTANT for t, e, at in ints]
        if any(v is NOT_CONSTANT or (v is not None and not low <= v[1] <= high) for v in held):
            return _INT
        return small if None not in held else None

    # -- Conditions ------------------------------------------------------------

    def _test(self, expr: Any, env: Env) -> tuple[dict[str, Value], dict[str, Value]]:
        """Reads the condition *expr*: the variables its patterns bind where it is true,
        and those where it is false."""
        if expr is None:
            return {}, {}
        self.spend(1)
        if expr[0] == "typetest":
            bound = env.inner()
            self.match(expr[2], self.value(expr[1], env), bound)
            return bound.names, {}
        if expr[0] == "unary" and expr[1] == "!":
            when_true, when_false = self._test(expr[2], env)
            return when_false, when_true
        if expr[0] == "ops":
            return self._operate(expr, env)[1:]
        self.value(expr, env)
        return {}, {}

    def _operate(self, expr: Any, env: Env) -> tuple[Type, dict[str, Value], dict[str, Value]]:
        """The type of a chain of operators, and what it binds as a condition."""
        _, first, rest = expr
        held: Type = None
        when_true: dict[str, Value] = {}
        when_false: dict[str, Value] = {}
        if rest[0][0] in ("&&", "||"):
            when_true, when_false = self._test(first, env)
        else:
            held = self.value(first, env)
        for op, written in rest:
            if op == "&&":
                bound, _ = self._test(written, _with(env, when_true))
                held, when_true, when_false = BOOLEAN, {**when_true, **bound}, {}
            elif op == "||":
                _, bound = self._test(written, _with(env, when_false))
                held, when_true, when_false = BOOLEAN, {}, {**when_false, **bound}
            else:
                held = _operated(op, held, self.value(written, env))
                when_true, when_false = {}, {}
        return held, when_true, when_false

    def _read_typetest(self, expr: Any, env: Env, _wanted: Type) -> Value:
        self._test(expr, env)
        return BOOLEAN

    def _read_if(self, expr: Any, env: Env, _wanted: Type) -> Value:
        """A ladder of ``else if``: what a test binds goes only where it holds."""
        _, steps, other, after = expr
        at = env
        kept: dict[str, Value] = {}
        for i, (test, then) in enumerate(steps):
            when_true, when_false = self._test(test, at)
            if i == 0 and after is not None:
                kept = when_true if after else when_false
            inner = at.inner()
            inner.names.update(when_true)
            self.read(then, inner)
            at = _with(at, when_false)
        self.read(other, at.inner())
        env.names.update(kept)
        return None

    def _read_loop(self, expr: Any, env: Env, _wanted: Type) -> Value:
        _, first, test, body, tests_last, ends = expr
        around = env.inner()
        self.read_all(first, around)
        if tests_last:
            self.read_all(body, around.inner())
        when_true, when_false = self._test(test, around)
        if not tests_last:
            inner = around.inner()
            inner.names.update(when_true)
            self.read_all(body, inner)
        if ends:
            env.names.update(when_false)
        return None

    # -- Constants -------------------------------------------------------------

    @cached_property
    def _constants(self) -> Constants:
        return Constants(self)

    def _read_constant(self, expr: Any, env: Env, wanted: Type) -> Value:
        """A ``final`` variable whose value may be known."""
        self._read_bind(expr, env, wanted)
        self._constants.keep(expr[1], env, expr[3])
        return None

    # -- Names ---------------------------------------------------------------

    def _read_name(self, expr: Any, env: Env, _wanted: Type) -> Value:
        name = expr[1]
        found, value = self._variable(name, env)
        if found:
            return value
        hit = self.field_named(name, env)
        if hit is not None:
            return self._value_of(hit)
        t = self.lang.names.type(name, (), env.at, self.index)
        if t is None or (t[0] == "x" and t[1].startswith(NO_IMPORT)):
            package = name[:1].islower() or self.lang.names.is_package(name, self.index)
            # The class of resources stands in the package of the app and is imported by none.
            return Namespace(name) if package else TypeName(t) if name == "R" else None
        return TypeName(t)

    def _variable(self, name: str, env: Env) -> tuple[bool, Value]:
        """The variable or field *name*, scope by scope: a field of a class inside a body
        comes before a variable of the code around the class."""
        at: Env | None = env
        while at is not None:
            if name in at.names:
                return True, at.names[name]
            up = at.up
            if up is None or up.at.owner is not at.at.owner:
                stop = up.at.owner if up is not None else None
                hit = self._field(name, at.at.owner, stop)
                if hit is not None:
                    return True, self._value_of(hit)
            at = up
        return False, None

    def field_named(self, name: str, env: Env) -> Any:
        """The field that the plain *name* means where no variable has it."""
        hit = self._field(name, env.at.owner, None)
        if hit is not None:
            return hit
        held, _ = self.lang.names.static_members(name, env.at, self.index)
        found = (h for t in held for h in self.index.members(t, name).hits)
        return next((h for h in found if h.member.is_value), None)

    def _field(self, name: str, owner: Any, stop: Any) -> Any:
        """The field *name* of *owner* or of a class around it, before *stop*."""
        while owner is not None and owner is not stop:
            for hit in self.index.members(self.index.instance(owner), name).hits:
                if hit.member.is_value:
                    return hit
            owner = owner.outer
        return None

    def _read_member(self, expr: Any, env: Env, _wanted: Type) -> Value:
        _, on, name, _, _ = expr
        receiver = self.read(on, env)
        if isinstance(receiver, Namespace):
            full = f"{receiver.path}.{name}"
            info = self.lang.names.of_full_name(full, env.at.path, self.index)
            if info is not None:
                return TypeName(self.lang.type_named(("n", full, (), None), env.at, self.index))
            return TypeName(("x", full, ())) if name[:1].isupper() else Namespace(full)
        t = receiver.type if isinstance(receiver, TypeName) else self.type_of(receiver)
        if t is None:
            return None
        if t[0] == "a":
            return _INT if name == "length" else None
        for hit in self.index.members(t, name).hits:
            if hit.member.is_value:
                return self._value_of(hit)
        return self._type_inside(t, name) if isinstance(receiver, TypeName) else None

    def _type_inside(self, t: Any, name: str) -> Value:
        """What ``T.name`` is when *t* has no such field: a type, or a resource."""
        info = self.index.info(t)
        if info is not None:
            inner = self.lang.names.inherited(info, name, self.index)
            return TypeName(self.index.instance(inner)) if inner is not None else None
        held = resource(t[1], name) if t[0] == "x" else None
        if held is None and t[0] == "x" and name[:1].isupper() and not name.isupper():
            return TypeName(("x", f"{t[1]}.{name}", ()))
        return held

    def type_of(self, value: Value) -> Type:
        if isinstance(value, Pending):
            return value.type
        return value if value is None or isinstance(value, tuple) else None

    def _read_this(self, expr: Any, env: Env, _wanted: Type) -> Value:
        owner = env.at.owner
        if expr[1] is None:
            return self.index.instance(owner) if owner is not None else None
        t = self.index.resolve(expr[1], env.at)
        while owner is not None:
            if t is not None and t[1] == owner.key:
                return self.index.instance(owner)
            owner = owner.outer
        return None

    def _read_base(self, expr: Any, env: Env, _wanted: Type) -> Value:
        owner = env.at.owner
        if owner is None:
            return None
        if expr[1] is None:
            return self.lang.superclass(owner, self.index)
        t = self.index.resolve(expr[1], env.at)
        info = self.index.info(t)
        if info is None or t is None:
            return t
        if info.kind != "interface":
            return self.lang.superclass(info, self.index)
        # ``A.super.m()``: the one of the class's own interfaces.
        return next((b for b in self.index.bases(owner) if b and b[1] == t[1]), t)

    def _base_class(self, env: Any) -> Type:
        owner = env.at.owner
        return self.lang.superclass(owner, self.index) if owner is not None else None

    # -- Operators -----------------------------------------------------------

    def _read_ops(self, expr: Any, env: Env, _wanted: Type) -> Value:
        return self._operate(expr, env)[0]

    def _read_unary(self, expr: Any, env: Env, _wanted: Type) -> Value:
        if expr[1] == "!":
            self._test(expr, env)
            return BOOLEAN
        t = self.value(expr[2], env)
        t = UNBOX.get(t, t)
        return _wider(t, _INT) if t in WIDER else None

    def _read_update(self, expr: Any, env: Env, _wanted: Type) -> Value:
        self.read(expr[2], env)
        return self.value(expr[1], env)

    def _read_array(self, expr: Any, env: Env, wanted: Type) -> Value:
        t = self.index.resolve(expr[1], env.at) if expr[1] is not None else wanted
        elem = t[1] if t is not None and t[0] == "a" else None
        for value in expr[2]:
            self.given(value, env, elem)
        return t

    def _read_lambda(self, expr: Any, env: Env, wanted: Type) -> Value:
        value = Deferred(expr, env)
        self._open_lambda(value, self.lang.function(wanted, self.index))
        return wanted if wanted is not None else value

    def _open_lambda(self, value: Deferred, function: Any) -> tuple[Type, bool]:
        """Reads the lambda *value* as the *function* it stands for: what it gives."""
        count = len(value.expr[1])
        if function is None or len(function[1]) != count:
            return self.lambda_result(value, (None,) * count, None)
        return self.lambda_result(value, function[1], function[2])

    # -- Statements ----------------------------------------------------------

    def _read_switch(self, expr: Any, env: Env, wanted: Type) -> Value:
        gives = self._arms_of_switch(expr, env, wanted)
        return self._one_of(gives, wanted) if gives else wanted

    def _arms_of_switch(self, expr: Any, env: Env, wanted: Type) -> list[tuple[Type, Any, Env]]:
        """What the arms of a ``switch`` give, all of it read."""
        t = self.value(expr[1], env)
        gives: list[tuple[Type, Any, Env]] = []
        self._arms.append((gives, wanted))
        # The groups of an old ``switch`` share their variables.
        inner = env.inner()
        for patterns, guards, body in expr[2]:
            at = inner.inner() if patterns else inner
            for pattern in patterns:
                self.match(pattern, t, at)
            for guard in guards:
                at.names.update(self._test(guard, at)[0])
            self.read(body, at)
        self._arms.pop()
        return gives

    def _read_yield(self, expr: Any, env: Env, _wanted: Type) -> Value:
        if self._arms:
            gives, wanted = self._arms[-1]
            gives.append((self.given(expr[1], env, wanted), expr[1], env))
        else:
            self.read(expr[1], env)
        return None

    def _read_local(self, expr: Any, env: Env, _wanted: Type) -> Value:
        """The bodies of a class that stands in this one."""
        _, name, _, parts = expr
        owner = env.at.owner
        info = nested(owner, name) if owner is not None else None
        if not self._recording or info is None:
            return None
        for held, nth, root in parts:
            member = self.index.own(info, held)[nth]
            signature = self.index.signature(member)
            inner = Env(member.place, _Function(signature.ret, env.function.trail), env)
            self._bind_parameters(inner, member, signature.params)
            self.read(root, inner)
        return None

    # -- Calls ---------------------------------------------------------------

    def _read_call(self, expr: Any, env: Env, wanted: Type) -> Value:
        return self._finish(self._select(expr, env), wanted)

    def _select(self, expr: Any, env: Env) -> Selected:
        _, callee, written = expr
        _, *on, name, targs, site = callee
        if on:
            receiver = self.read(on[0], env)
            receiver = self._written_body(on[0], name, env) or receiver
            return self._link(receiver, (name, targs, site, written), env)
        return self._called(self._bare(name, len(written), env), (name, targs, site, written), env)

    def _read_chain(self, expr: Any, env: Env, _wanted: Type) -> Value:
        value = self.read(expr[1], env)
        for link in expr[2]:
            self.spend(1)
            value = self._finish(self._link(value, link, env), None)
        return value

    def _link(self, receiver: Value, link: Any, env: Env) -> Selected:
        return self._called(self._on(receiver, link[0], len(link[3]), env), link, env)

    def _called(
        self, found: tuple[Sequence[Hit], Answer, Type], link: Any, env: Env
    ) -> Selected:
        hits, answer, known = found
        _, targs, site, written = link
        args = [self.argument(value, env) for _, _, value in written]
        given = self._targs(targs, env)
        return self._chosen(hits, args, given, site, answer, known)

    def _written_body(self, on: Any, name: str, env: Env) -> Type:
        """The class ``new T() {..}`` makes, if its body declares *name*."""
        owner = env.at.owner
        if owner is None or on is None or on[0] not in ("new", "inner") or on[-2] is None:
            return None
        info = nested(owner, on[-2][1])
        declares = info is not None and self.index.own(info, name)
        return self.index.instance(info) if info is not None and declares else None

    def _chosen(
        self,
        hits: Sequence[Hit],
        args: list[Any],
        targs: tuple[Type, ...],
        site: int | None,
        answer: Answer,
        known: Type = None,
    ) -> Selected:
        """The call of one of *hits*. *answer*: what it is if none of them takes *args*."""
        candidates = self._chooser.choose(hits, args, targs) if hits else []
        if candidates:
            self._answer_hits(site, [c.member for c in candidates])
        elif hits and answer != OUTSIDE:
            self.answer(site, Answer(unknown="overload", candidates=_symbols(hits)))
        else:
            self.answer(site, answer)
        return Selected(candidates, args, targs, known=known)

    def _answer_hits(self, site: int | None, members: Sequence[MemberInfo]) -> None:
        if all(m.library or "implied" in m.decl.mods for m in members):
            return self.answer(site, OUTSIDE)
        self._answer_members(site, members)

    def _on(
        self, receiver: Value, name: str, count: int, env: Env
    ) -> tuple[Sequence[Hit], Answer, Type]:
        """The methods *name* of a value or a type, what a call of none of them is, and
        what it gives where the language says that."""
        universal = self.lang.is_universal(name, count)
        t = receiver.type if isinstance(receiver, TypeName) else self.type_of(receiver)
        gives = self._of_object(name, count, t)
        if t is None:
            return (), OUTSIDE if universal else Answer(unknown="receiver"), gives
        if t[0] == "x" or t in BOX:
            return (), OUTSIDE, gives or view_binding(t, name)
        if t[0] == "a":
            return (), OUTSIDE, t if name == "clone" else gives
        hits, unseen = self._methods(t, name, env)
        none = OUTSIDE if unseen or universal else Answer(unknown="member")
        return hits, none, gives if not hits else None

    def _of_object(self, name: str, count: int, on: Type) -> Type:
        """What the method *name* of every object gives on a value of the type *on*."""
        if not self.lang.is_universal(name, count):
            return None
        if name == "getClass":
            return ("c", CLASS, (("w", on, "extends") if on is not None else None,))
        return _GIVEN.get(name)

    def _methods(self, t: Type, name: str, env: Env) -> tuple[Sequence[Hit], bool]:
        """The methods *name* of *t* that code at *env* may call, and whether it may
        have others, in a type nobody read."""
        found = self.index.members(t, name)
        hits = [
            h
            for h in found.hits
            if h.member.is_function and self._reaches(h.member, env) and _is_inherited(h)
        ]
        chain = self.index.ancestors(t).chain
        unseen = any(a.type is not None and a.type[0] == "x" for a in chain)
        return hits, unseen or any(
            a.info is not None and a.info.library and a.type != OBJECT for a in chain
        )

    @staticmethod
    def _reaches(member: MemberInfo, env: Env) -> bool:
        """Whether the code at *env* may name *member*."""
        mods, owner, at = member.decl.mods, member.owner, env.at.owner
        if owner is None or at is None or member.library or "public" in mods:
            return True
        if "private" in mods:
            return outermost(owner) is outermost(at)
        # What an annotation processor adds says nothing of who may call it.
        return "protected" in mods or "made" in mods or owner.space == at.space

    def _bare(
        self, name: str, count: int, env: Env
    ) -> tuple[Sequence[Hit], Answer, Type]:
        """The methods a plain ``name(..)`` can mean: those of the innermost type around
        that has any, then those a static import gives."""
        owner, unread = env.at.owner, False
        while owner is not None:
            hits, unseen = self._methods(self.index.instance(owner), name, env)
            if hits:
                return hits, OUTSIDE if unseen else Answer(unknown="overload"), None
            unread = unread or unseen
            owner = owner.outer
        held, outside = self.lang.names.static_members(name, env.at, self.index)
        hits = [
            h
            for t in held
            for h in self.index.members(t, name).hits
            if h.member.is_function and h.member.static is not False
        ]
        inside = None if env.at.owner is None else self.index.instance(env.at.owner)
        gives = None if hits else self._of_object(name, count, inside)
        outside = outside or unread or self.lang.is_universal(name)
        return hits, OUTSIDE if outside else Answer(unknown="name"), gives

    # -- Arguments -----------------------------------------------------------

    def argument(self, expr: Any, env: Any) -> Any:
        if expr is None:
            return None
        form = expr[0]
        if form in _OPEN or (form == "choice" and any(a and a[0] in _OPEN for a in expr[2])):
            return Deferred(expr, env)
        if form in ("call", "new", "inner"):
            call = self._select(expr, env) if form == "call" else self._make(expr, env)
            t = self._alone(call)
            return Pending(call, t)
        if form == "switch":
            arms = self._arms_of_switch(expr, env, None)
            return Inferred(self._one_of(arms, None), tuple(t for t, _, _ in arms))
        if form == "choice":
            arms = self._given_by(expr, env, None)
            types = tuple(t for t, _, _ in arms)
            # One of numbers has the type of both, whatever it is given to.
            alone = any(UNBOX.get(t, t) in WIDER or UNBOX.get(t, t) == BOOLEAN for t in types)
            return Inferred(self._one_of(arms, None), () if alone and NULL not in types else types)
        return self.type_of(self.read(expr, env))

    def shallow(self, arg: Any) -> Type:
        """The type of an argument as far as it says it itself."""
        return arg.type if isinstance(arg, (Pending, Inferred)) else arg

    def each_type(self, arg: Any) -> tuple[Type, ...]:
        """The types that have to fit where *arg* is passed."""
        arms = arg.arms if isinstance(arg, Inferred) else ()
        return arms or (self.shallow(arg),)

    def is_inferred(self, arg: Any) -> bool:
        """Whether the place of *arg* has a say in its type arguments."""
        if not isinstance(arg, Pending):
            return isinstance(arg, Inferred)
        call = arg.call
        if call.made is not None or call.known is not None:
            return call.made is not None
        return any(self._owners(call, c) for c in call.candidates)

    def is_fixed(self, t: Any, by: MemberInfo) -> bool:
        """Whether *t* is a type parameter around this code, which stands for one type that
        nobody here knows. One of the called method *by* itself is still open."""
        return t[0] == "v" and t[1] != by.id and self.member.place.params.get(t[2]) == t

    def least(self, arg: Any) -> Type:
        """What an argument surely is that gives a type parameter nothing settles yet."""
        if not isinstance(arg, Pending) or arg.type is not None or len(arg.call.candidates) != 1:
            return None
        c = arg.call.candidates[0]
        ret = self._written_return(arg.call, c)
        if ret is None or ret[0] != "v" or ret[1] not in self._owners(arg.call, c):
            return None
        return next(iter(self.index.bounds(ret)), None)

    def _alone(self, call: Selected) -> Type:
        """What *call* gives, without its lambdas and the place it stands in."""
        if call.made is not None and len(call.candidates) != 1:
            return self._closed(call.made, call)
        if call.made is None and call.known is not None:
            return call.known
        given = {
            self._returned(call, c, self._bound_by_values(call, c, {}))
            for c in call.candidates
        }
        return given.pop() if len(given) == 1 else None

    def _placed(self, arg: Any, formal: Type, owners: Sequence[str]) -> Type:
        """The type of *arg* passed as a *formal* of a call that leaves the parameters of
        *owners* open: ``toList()`` gives no elements, a ``Collector<? super A, ..>`` does."""
        if not isinstance(arg, Pending) or len(arg.call.candidates) != 1 or arg.call.made:
            return self.shallow(arg)
        (c,) = arg.call.candidates
        for owner in owners:
            formal = erase(formal, owner)
        hint: Bindings = {}
        if self._owners(arg.call, c):
            self._from_wanted(self._written_return(arg.call, c), formal, hint, above=True)
        if not hint:
            return arg.type
        return self._returned(
            arg.call, c, {**hint, **self._bound_by_values(arg.call, c, hint)}
        )

    # -- What a call gives -----------------------------------------------------

    def _finish(self, call: Selected, wanted: Type) -> Type:
        """The type of *call* where a *wanted* is asked for, its open arguments read."""
        if call.local is not None:
            self.read(*call.local)
        if len(call.candidates) == 1:
            given = self._inferred(call, call.candidates[0], wanted)
            return given if call.made is not None or call.known is None else call.known
        for i, arg in enumerate(call.args):
            asked = {c.formals[i] for c in call.candidates}
            self._settled(arg, asked.pop() if len(asked) == 1 else None)
        if call.made is not None:
            bound: Bindings = {}
            self._from_wanted(call.made, wanted, bound)
            return self._closed(substitute(call.made, bound), call)
        return self._alone(call)

    def _owners(self, call: Selected, c: Candidate) -> tuple[str, ...]:
        """Whose type parameters *call* leaves open."""
        owners = (c.member.id,) if c.member.params and not call.targs else ()
        made = c.member.owner.key if call.made is not None and c.member.owner else None
        return (*owners, made) if made is not None else owners

    def _bound_by_values(
        self, call: Selected, c: Candidate, hint: Bindings | None = None
    ) -> Bindings:
        """What the arguments say of the type parameters. With a *hint*, what the place of
        the call says, the open calls among them are read as their own place asks."""
        bound: Bindings = {}
        owners = self._owners(call, c)
        for owner in owners:
            for formal, arg in zip(c.formals, call.args, strict=True):
                if not isinstance(arg, Deferred):
                    t = self.shallow(arg)
                    if hint is not None:
                        t = self._placed(arg, substitute(formal, hint), owners)
                    self.relations.unify(formal, boxed(t), owner, bound)
        return bound

    def _inferred(self, call: Selected, c: Candidate, wanted: Type) -> Type:
        owners = self._owners(call, c)
        bound = self._bound_by_values(call, c)
        hint: Bindings = {}
        ret = call.made if call.made is not None else self._written_return(call, c)
        if owners and wanted is not None:
            self._from_wanted(ret, wanted, hint)
        open_ = [i for i, arg in enumerate(call.args) if isinstance(arg, (Deferred, Pending))]

        def unsettled(i: int) -> int:
            function = self.lang.function(c.formals[i], self.index)
            inputs = function[1] if function is not None else (c.formals[i],)
            return sum(p not in bound and p not in hint for t in inputs for p in parameters_in(t))

        # One whose inputs are known says most about the others.
        for i in sorted(open_, key=unsettled) if owners else open_:
            formal = c.formals[i]
            asked = substitute(formal, {**self._made_for(formal, owners), **hint, **bound})
            asked = substitute(asked, {**hint, **bound})
            for owner in owners:
                asked = erase(asked, owner)
            self._settled(call.args[i], asked, formal, owners, bound, hint)
        return self._closed(_handed_by(ret, {**hint, **bound}), call, owners)

    def _made_for(self, formal: Type, owners: Sequence[str]) -> Bindings:
        """What a function without parameters has to give at least, where the *formal*
        only names a type parameter for it: ``Supplier<C>`` with a C that has a bound."""
        function = self.lang.function(formal, self.index) if owners else None
        gives = function[2] if function is not None and not function[1] else None
        if gives is None or gives[0] != "v" or gives[1] not in owners:
            return {}
        bounds = self.index.bounds(gives)
        return {gives: bounds[0]} if bounds else {}

    def _closed(self, t: Type, call: Selected, owners: Sequence[str] = ()) -> Type:
        if t is not None and t[0] == "v" and t[1] in owners:
            # Nothing says what it stands for: what it is declared to derive from.
            t = next(iter(self.index.bounds(t)), None)
        info = self.index.info(call.made)
        for owner in (*owners, *((info.key,) if info is not None else ())):
            t = erase(t, owner)
        return t

    def _written_return(self, call: Selected, c: Candidate) -> Type:
        ret = _handed_by(self.index.signature(c.member).ret, c.hit.bindings)
        return _handed_by(ret, dict(zip(c.member.params, call.targs, strict=False)))

    def _returned(self, call: Selected, c: Candidate, bound: Bindings) -> Type:
        t = call.made if call.made is not None else self._written_return(call, c)
        t = _handed_by(t, bound)
        for owner in self._owners(call, c):
            t = erase(t, owner)
        return t

    def _from_wanted(
        self, ret: Type, wanted: Type, bound: Bindings, *, above: bool = False
    ) -> None:
        """Binds the type parameters open in *ret* by the type its place asks for. *above*:
        only by what they surely are or stand above, which no ``? extends A`` says."""
        wanted = None if above and _is_below(wanted) else boxed(bound_of(wanted))
        if ret is None or wanted is None:
            return
        if ret[0] == "v":
            bound[ret] = wanted
            return
        if ret[0] == "a" and wanted[0] == "a":
            return self._from_wanted(ret[1], wanted[1], bound, above=above)
        seen = self.index.as_ancestor(ret, wanted[1]) if wanted[0] == "c" else None
        if seen is None or seen[0] is None:
            return
        for part, asked in zip(seen[0][2], wanted[2], strict=False):
            self._from_wanted(part, asked, bound, above=above)

    def _settled(
        self,
        arg: Any,
        asked: Type,
        formal: Type = None,
        owners: Sequence[str] = (),
        bound: Bindings | None = None,
        hint: Collection[Type] = (),
    ) -> None:
        """Reads the open argument *arg* where an *asked* is wanted, and binds by what it
        gives the type parameters of *owners* that *formal* has. What it takes says nothing
        of those in *hint*, which its place named."""
        if isinstance(arg, Pending):
            t = self._finish(arg.call, asked)
            for owner in owners:
                self.relations.unify(formal, boxed(t), owner, bound if bound is not None else {})
            return
        if not isinstance(arg, Deferred):
            return
        if arg.expr[0] == "choice":
            for arm, at in self._arms_of(arg.expr, arg.env):
                self._settled(self.argument(arm, at), asked, formal, owners, bound, hint)
            return
        function = self.lang.function(asked, self.index)
        if arg.expr[0] == "ref":
            takes, gives = self._refer(arg, function)
        else:
            takes = tuple(self.index.resolve(t, arg.env.at) for _, t in arg.expr[1])
            gives, _ = self._open_lambda(arg, function)
        if bound is not None and owners:
            self._bind_function(formal, takes, gives, owners, bound, hint)

    def _bind_function(
        self,
        formal: Type,
        takes: Sequence[Type],
        gives: Type,
        owners: Sequence[str],
        bound: Bindings,
        hint: Collection[Type],
    ) -> None:
        """Binds what *formal* leaves open by a function that *takes* and *gives* these."""
        written = self.lang.function(formal, self.index)
        if written is None:
            return
        for owner in owners:
            for part, t in zip(written[1], takes, strict=False):
                if part not in bound and part not in hint:
                    self.relations.unify(part, boxed(t), owner, bound)
            if gives != VOID:
                self.relations.unify(written[2], boxed(gives), owner, bound)

    # -- Lambdas and references ------------------------------------------------

    def trial(self, arg: Deferred) -> tuple[Type, bool]:
        """What the lambda *arg*, which writes its own types, gives."""
        recording, self._recording = self._recording, False
        try:
            return self.lambda_result(arg, (None,) * len(arg.expr[1]), None)
        finally:
            self._recording = recording

    def gives_value(self, arg: Deferred) -> bool:
        """Whether the lambda *arg*, whose body has no known type, surely has a value:
        its body is no call, or one of methods that all return something."""
        body = arg.expr[2]
        if body is None or body[0] != "call":
            return body is not None
        known = self._values.get(id(body))
        if known is None:
            recording, self._recording = self._recording, False
            self._values[id(body)] = False
            try:
                call = self._select(body, arg.env)
            finally:
                self._recording = recording
            rets = [self.index.signature(c.member).ret for c in call.candidates]
            known = bool(rets) and None not in rets and VOID not in rets
            self._values[id(body)] = known
        return known

    def referred(self, arg: Deferred) -> Referred | None:
        """The methods the reference *arg* can mean, None where that is not known."""
        _, target, name, _, _ = arg.expr
        recording, self._recording = self._recording, False
        try:
            receiver = self.read(target, arg.env)
        finally:
            self._recording = recording
        by_type = isinstance(receiver, TypeName)
        t = receiver.type if isinstance(receiver, TypeName) else self.type_of(receiver)
        if t is None:
            return None
        if name == "new":
            return self._referred_new(t, self._is_raw(target), arg.env)
        if t[0] in ("x", "a"):
            return None
        if by_type and t[0] == "c" and (target[0] != "type" or self._is_raw(target)):
            # Not raw in `Map.Entry::getKey`: its place says what the arguments are.
            t = (*t[:2], (None,) * len(t[2]))
        hits, _ = self._methods(t, name, arg.env)
        if not hits and self.lang.is_universal(name):
            hits, _ = self._methods(OBJECT, name, arg.env)
        return Referred(hits, by_type, t, None) if hits else None

    def _referred_new(self, t: Type, raw: bool, env: Env) -> Referred | None:
        info = self.index.info(t)
        if t is None or t[0] == "a" or info is None:
            return None
        if raw:
            # As in `new X<>(..)`.
            t = self.index.instance(info)
        return Referred(self._made_by(t, env), False, t, t)

    def reference_shape(self, arg: Deferred, _count: int) -> Shape:
        found = self.referred(arg)
        if found is None or len(found.hits) != 1:
            return Shape(False, None, None)
        (hit,) = found.hits
        if hit.member.params or any(p.mode for p in hit.member.decl.params):
            return Shape(False, None, None)
        if found.made is not None:
            return Shape(True, erase(found.made, found.made[1]), True)
        gives = self._value_of(hit)
        return Shape(True, gives, None if gives is None else gives != VOID)

    def _refer(self, arg: Deferred, function: Any) -> tuple[tuple[Type, ...], Type]:
        """Answers the reference *arg* that stands for *function*: what it takes and
        gives, as far as that is known."""
        _, target, name, written, site = arg.expr
        self.read(target, arg.env)
        found = self.referred(arg)
        if found is None:
            return (), self._refer_unread(arg)
        inputs = function[1] if function is not None else None
        if found.by_type and inputs:
            found = self._on_first(found, target, name, inputs[0], arg.env)
        hits = found.hits
        if found.made is not None and not hits:
            info = self.index.info(found.made)
            if info is not None:
                self._answer_type(site, info)
            return (), self._made_as(found, function)
        targs = self._targs(written, arg.env)
        candidates = self._referred_by(found, inputs, targs)
        if not candidates:
            self.answer(site, Answer(unknown="overload", candidates=_symbols(hits)))
            return (), None
        self._answer_hits(site, [c.member for c in candidates])
        if len(candidates) > 1:
            return (), self._made_as(found, function)
        return self._referred_type(found, candidates[0], function, targs)

    def _referred_by(
        self, found: Referred, inputs: Any, targs: tuple[Type, ...]
    ) -> list[Candidate]:
        """The methods of *found* that take *inputs*, None where those are not known."""
        if inputs is None:
            own = self._chooser.not_overridden(found.hits)
            return [Candidate(hit, [], []) for hit in own] if len(own) == 1 else []
        # What a lambda's place gives may still be worked out.
        given = [Inferred(t) for t in inputs]
        candidates = self._chooser.choose(found.hits, given, targs)
        if not found.by_type or not inputs:
            return candidates
        return _of_either(candidates, self._chooser.choose(found.hits, given[1:], targs))

    def _referred_type(
        self, found: Referred, one: Candidate, function: Any, targs: tuple[Type, ...]
    ) -> tuple[tuple[Type, ...], Type]:
        """What a reference to the method *one* that stands for *function* takes and gives."""
        inputs = function[1] if function is not None and one.formals else ()
        call = Selected([one], list(inputs[len(inputs) - len(one.formals) :]), targs)
        bound = self._bound_by_values(call, one) if inputs else {}
        takes = tuple(self._chooser.parameters(one.hit))
        if found.made is not None:
            own = found.made[1]
            for formal, t in zip(one.formals, call.args, strict=False):
                self.relations.unify(formal, boxed(t), own, bound)
            return tuple(erase(t, own) for t in takes), self._made_as(found, function, bound)
        if found.by_type and one.member.static is False:
            takes = (found.on, *takes)
        if not inputs:
            return takes, erase(self._value_of(one.hit), one.member.id)
        return takes, self._returned(call, one, bound)

    def _made_as(self, found: Referred, function: Any, bound: Mapping[Any, Type] = {}) -> Type:
        """What ``X::new`` makes where it stands for *function*, None for another reference."""
        if found.made is None:
            return None
        hint: Bindings = {}
        if function is not None:
            self._from_wanted(found.made, function[2], hint)
        return erase(substitute(found.made, {**hint, **bound}), found.made[1])

    def _on_first(self, found: Referred, target: Any, name: str, first: Type, env: Env) -> Referred:
        """*found* with the type arguments of the *first* input, where ``List::size``
        writes none."""
        info = self.index.info(found.on)
        if info is None or not info.params or (target[0] == "type" and not self._is_raw(target)):
            return found
        seen = self.index.as_ancestor(first, info.key) if first is not None else None
        if seen is None or seen[0] is None:
            return found
        return Referred(self._methods(seen[0], name, env)[0], True, seen[0], None)

    def _refer_unread(self, arg: Deferred) -> Type:
        _, target, name, _, site = arg.expr
        receiver = self.read(target, arg.env)
        t = receiver.type if isinstance(receiver, TypeName) else self.type_of(receiver)
        if name == "new":
            self.answer(site, OUTSIDE if t is not None else Answer(unknown="name"))
            return t
        _, answer, _ = self._on(receiver, name, 0, arg.env)
        self.answer(site, answer)
        return None

    @staticmethod
    def _is_raw(target: Any) -> bool:
        return bool(target[0] == "type" and target[1][0] == "n" and not target[1][2])

    def _read_ref(self, expr: Any, env: Env, wanted: Type) -> Value:
        value = Deferred(expr, env)
        self._refer(value, self.lang.function(wanted, self.index))
        return wanted if wanted is not None else value

    # -- Construction --------------------------------------------------------

    def _value_of(self, hit: Hit) -> Type:
        """What the field or method *hit* gives."""
        return _handed_by(self.index.signature(hit.member).ret, hit.bindings)

    def _made_by(self, t: Type, env: Env) -> list[Hit]:
        """The constructors of the class *t*."""
        info = self.index.info(t)
        if info is None or t is None:
            return []
        fixed = self.index.bindings(info, t)
        held = self.lang.constructors(info, self.index)
        return [Hit(m, fixed, 0) for m in held if self._reaches(m, env)]

    def _make(self, expr: Any, env: Env) -> Selected:
        """The construction *expr*, its constructor chosen."""
        if expr[0] == "inner":
            _, outer, name, written, given, _, site = expr
            around = self.type_of(self.read(outer, env))
            info = self.index.info(around)
            inner = self.lang.names.inherited(info, name, self.index) if info else None
            ref = ("n", name, written, None)
            t = self._instance_in(around, inner, ref, env) if inner is not None else None
        else:
            _, ref, given, _, site = expr
            t = self.index.resolve(ref, env.at)
        args = [self.argument(value, env) for _, _, value in given]
        diamond = ref is not None and ref[0] == "n" and ref[2] == (("infer",),)
        call = self._constructed(t, args, env, site, diamond=diamond)
        call.known = t
        call.local = (expr[-2], env) if expr[-2] is not None else None
        return call

    def _instance_in(self, around: Type, inner: TypeInfo, ref: Any, env: Env) -> Type:
        targs = self._targs(ref[2], env)
        count = len(self.index.parameters(inner))
        held = around[2] if around is not None and len(around[2]) + len(targs) == count else None
        return ("c", inner.key, held + targs if held is not None else (None,) * count)

    def _constructed(
        self, t: Type, args: list[Any], env: Env, site: int | None, *, diamond: bool = False
    ) -> Selected:
        info = self.index.info(t)
        if info is None or t is None:
            outside = t is not None and t[0] == "x"
            self.answer(site, OUTSIDE if outside else Answer(unknown="name"))
            return Selected([], args, known=t)
        made = self.index.instance(info) if diamond and info.params else None
        hits = self._made_by(made or t, env)
        if not hits:
            # The one the compiler adds: the type stands for it.
            self._answer_type(site, info)
            return Selected([], args, made=made, known=t)
        # Of a library type not every constructor is known.
        none = OUTSIDE if info.library else Answer(unknown="overload")
        call = self._chosen(hits, args, (), site, none)
        call.made = made
        return call

    def _answer_type(self, site: int | None, info: TypeInfo) -> None:
        if info.library:
            return self.answer(site, OUTSIDE)
        self._answer_symbols(site, (info.symbol_id,))

    def _read_new(self, expr: Any, env: Env, wanted: Type) -> Value:
        call = self._make(expr, env)
        given = self._finish(call, wanted)
        return given if call.made is not None else call.known

    _read_inner = _read_new

    def _read_construct(self, expr: Any, env: Env, _wanted: Type) -> Value:
        _, which, written, site = expr
        owner = env.at.owner
        if owner is None:
            return None
        t = (
            self.index.instance(owner)
            if which == "this"
            else self.lang.superclass(owner, self.index)
        )
        args = [self.argument(value, env) for _, _, value in written]
        self._finish(self._constructed(t, args, env, site), None)
        return None


def _with(env: Env, names: dict[str, Value]) -> Env:
    """The scope *env* with *names* too."""
    if not names:
        return env
    inner = env.inner()
    inner.names.update(names)
    return inner


def _handed_by(t: Type, bindings: Mapping[Any, Type]) -> Type:
    """*t*, which something gives, with the type parameters in *bindings* replaced."""
    if t is not None and t[0] == "v":
        return handed(bindings.get(t, t))
    return substitute(t, bindings)


def _is_below(t: Type) -> bool:
    """Whether the type argument *t* only says what stands above it."""
    return t is not None and t[0] == "w" and t[2] != "super"


def _is_inherited(hit: Hit) -> bool:
    """Whether the type asked has the method: an interface keeps its static ones."""
    owner = hit.member.owner
    interface = owner is not None and owner.kind == "interface"
    return not (hit.depth and hit.member.static is True and interface)


def _of_either(first: list[Candidate], on_first: list[Candidate]) -> list[Candidate]:
    """What ``X::m`` runs: a static method with all the arguments, or one of the first
    argument with the rest."""
    static = [c for c in first if c.member.static is not False]
    bound = [c for c in on_first if c.member.static is not True]
    return static if not bound else bound if not static else [*static, *bound]


def _symbols(hits: Iterable[Hit]) -> tuple[str, ...]:
    held = (h.member.decl.symbol_id for h in hits if not h.member.library)
    return tuple(dict.fromkeys(s for s in held if s is not None))


def _wider(a: Type, b: Type) -> Type:
    """The type that an operation on two numbers is done in."""
    if a is None or b is None:
        return None
    if a == b:
        return a
    if b in WIDER[a]:
        return b
    return a if a in WIDER[b] else _INT


def _widest(numbers: Sequence[Type]) -> Type:
    held = numbers[0]
    for t in numbers[1:]:
        held = _wider(held, t)
    return held


def _operated(op: str, left: Type, right: Type) -> Type:
    if op in _COMPARES:
        return BOOLEAN
    if op == "+" and STRING in (left, right):
        return STRING
    a, b = UNBOX.get(left, left), UNBOX.get(right, right)
    if a == BOOLEAN or b == BOOLEAN:
        return BOOLEAN
    if op not in _SHIFTS and None in (a, b) and _DOUBLE in (a, b):
        # Whatever the other number is; with a plus it may be text.
        return _DOUBLE if op != "+" else None
    if a not in WIDER:
        return None
    a = _wider(a, _INT)
    if op in _SHIFTS:
        return a
    return _wider(a, b) if b in WIDER else None
