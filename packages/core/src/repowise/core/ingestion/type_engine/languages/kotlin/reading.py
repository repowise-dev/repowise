"""Reads one Kotlin body in source order and says what each called name is.

A lambda is read once, when the function it goes to is chosen. A test (``is``) narrows a
name or a path of names where it holds; the narrowed type stands beside the declared one
under a marked name, so that an assignment can end it.
"""

from __future__ import annotations

from collections.abc import Iterable
from contextlib import suppress
from dataclasses import replace
from itertools import chain
from typing import TYPE_CHECKING, Any

from ...evaluate import OUTSIDE, Answer, LimitError
from ...facts import REST, Body, Expr, member_of
from ...index import Index, MemberInfo
from ...relate import FREE
from ...types import NULL, Type, substitute
from ...values import Deferred, Group, Hit, Namespace, TypeName, Value
from ...walk import Env
from .calling import Caller, Held, Scoped
from .choosing import Given, common
from .known import (
    ARRAY,
    BOOLEAN,
    CHAR,
    NOTHING,
    NUMBERS,
    OPERATORS,
    RANGES,
    STRING,
    UNIT,
    UNSIGNED,
)

if TYPE_CHECKING:
    from .frontend import Kotlin

#: In front of a name that a test narrowed.
_NARROWED = "~"
#: Library functions that only return where their first argument holds.
_CHECKS = frozenset({"require", "check"})


class _Frame:
    """What the scopes of one function or lambda share."""

    __slots__ = ("expected", "is_lambda", "label", "receiver", "returned")

    def __init__(
        self, expected: Type, label: str | None, receiver: Type = None, is_lambda: bool = False
    ) -> None:
        #: What a ``return`` should give.
        self.expected = expected
        self.label = label
        #: What ``this@label`` is.
        self.receiver = receiver
        self.is_lambda = is_lambda
        self.returned: list[Type] = []


class KotlinReader(Caller):
    def __init__(self, index: Index, member: MemberInfo, lang: Kotlin) -> None:
        super().__init__(index, member, lang)
        #: The names and paths a test has narrowed somewhere in this body.
        self._narrowed: set[str] = set()

    def walk(self, body: Body) -> dict[int, Answer]:
        if not body.sites:
            return {}
        with suppress(LimitError):
            self.read(body.root, self._start())
        for site in range(len(body.sites)):
            self.answers.setdefault(site, Answer(unknown="limit"))
        return self.answers

    def inferred(self) -> Type:
        """What the member gives or holds, which it does not write."""
        self._recording = False
        try:
            t = self.value_held(self.member.decl.value, self._start())
        except LimitError:
            return None
        return None if t == NULL else t

    def _start(self) -> Env:
        member = self.member
        return self._entered(member, self.kt.receivers(member.owner, self.index), None)

    def _entered(self, member: MemberInfo, receivers: tuple[Type, ...], up: Env | None) -> Env:
        """The scope of the body of *member*, a class or a body around it with *receivers*."""
        params, written = self.index.signature(member)
        extended = params[0] if member.decl.receiver is not None and params else None
        if member.decl.receiver is not None:
            receivers = (extended, *receivers)
        frame = _Frame(written, member.name, extended)
        env = Env(replace(member.place, receivers=receivers), frame, up)  # type: ignore[arg-type]
        env.names.update(self.kt.captured(member, self.index))
        for param, t in zip(member.decl.params, params, strict=True):
            if param.mode != "this":
                env.names[param.name] = ("c", ARRAY, (t,)) if param.mode == REST else t
        return env

    # -- Values ------------------------------------------------------------

    def given(self, expr: Expr, env: Any, wanted: Type) -> Type:
        t = self.value(expr, env, wanted)
        return wanted if t == NULL and wanted is not None else t

    def _read_name(self, expr: Any, env: Any, _wanted: Type) -> Value:
        name = expr[1]
        found, value = self._tested(name, env)
        if found:
            return value
        found, value = env.find(name)
        return value if found else self.found_name(name, env)

    def _read_member(self, expr: Any, env: Any, _wanted: Type) -> Value:
        if self._narrowed:
            found, value = self._tested(_path(expr), env)
            if found:
                return value
        held, name = self.read(expr[1], env), expr[2]
        if isinstance(held, Namespace):
            return self._inside_package(f"{held.path}.{name}", env)
        if isinstance(held, TypeName):
            if held.type is None or held.type[0] == "x":
                inside = held.type is not None and name[:1].isupper()
                return TypeName(("x", f"{held.type[1]}.{name}", ())) if inside else None
            value = self.static_value(held.type, name)
            if value is not None:
                return value
        return self.value_on(self.type_of(held), name, env)

    def _inside_package(self, full: str, env: Env) -> Value:
        for it in self.kt.names.named(full, env.at.path, self.index):
            if isinstance(it, MemberInfo):
                if it.is_value:
                    return self.returned(it)
                continue
            return self._type_name([it])
        if self.kt.names.is_package(full, self.index):
            return Namespace(full)
        return TypeName(("x", full, ())) if full.rpartition(".")[2][:1].isupper() else None

    def _read_this(self, expr: Any, env: Any, _wanted: Type) -> Value:
        label = expr[1]
        if label is None:
            return next((r for r in env.at.receivers if r is None or r[0] != "o"), None)
        at: Env | None = env
        while at is not None:
            if at.function.label == label:  # type: ignore[attr-defined]
                receiver: Type = at.function.receiver  # type: ignore[attr-defined]
                if receiver is not None:
                    return receiver
            at = at.up
        owner = env.at.owner
        while owner is not None:
            if owner.name.partition("<")[0] == label:
                return self.index.instance(owner)
            owner = owner.outer
        return None

    def _read_base(self, expr: Any, env: Any, _wanted: Type) -> Value:
        bases = self._bases(expr, env)
        return bases[0] if len(bases) == 1 else ("i", tuple(bases)) if all(bases) else None

    def _bases(self, expr: Any, env: Env) -> list[Type]:
        """The types ``super`` stands for."""
        owner = env.at.owner
        while expr[2] is not None and owner is not None and owner.name != expr[2]:
            owner = owner.outer
        if owner is None:
            return []
        bases = list(self.index.bases(owner))
        if expr[1] is None:
            return bases
        written = self.index.resolve(expr[1], env.at)
        return [written] if written is not None else bases

    def _read_index(self, expr: Any, env: Any, _wanted: Type) -> Value:
        held = self.value(expr[1], env)
        args = [self.value(value, env) for _, _, value in expr[2]]
        return self.operator(held, "get", args, env)

    def _read_binary(self, expr: Any, env: Any, _wanted: Type) -> Value:
        _, op, left, right = expr
        a, b = self.value(left, env), self.value(right, env)
        if op == "+" and a == STRING:
            return STRING
        if op in ("..", "..<") and a in RANGES:
            return RANGES[a]
        for numbers in (NUMBERS, UNSIGNED):
            if a in numbers and b in numbers:
                return a if numbers[a] >= numbers[b] else b
        if a == CHAR:
            return CHAR if b not in (CHAR, STRING) else None
        return self.operator(a, OPERATORS[op], (b,), env) if op in OPERATORS else None

    def _read_and(self, expr: Any, env: Any, _wanted: Type) -> Value:
        self.read(expr[1], env)
        self.read(expr[2], self._where(expr[1], expr[0] == "and", env))
        return BOOLEAN

    _read_or = _read_and

    def _read_not(self, expr: Any, env: Any, _wanted: Type) -> Value:
        self.read(expr[1], env)
        return BOOLEAN

    def _read_is(self, expr: Any, env: Any, _wanted: Type) -> Value:
        self.read(expr[1], env)
        return BOOLEAN

    def _read_cast(self, expr: Any, env: Any, _wanted: Type) -> Value:
        t = self.index.resolve(expr[1], env.at)
        self.given(expr[2], env, t)
        if expr[3] == "" and t is not None:
            self._narrow(expr[2], t, env)
        return t

    def _read_elvis(self, expr: Any, env: Any, wanted: Type) -> Value:
        first = self.value(expr[1], env, wanted)
        other = self.given(expr[2], env, first if first != NULL else wanted)
        return self.either([first, other], wanted)

    def either(self, arms: Iterable[Type], wanted: Type = None) -> Type:
        """The type of a value that is one of *arms*."""
        arms = list(arms)
        known = [t for t in arms if t not in (NULL, NOTHING)]
        if not known:
            return NULL if NULL in arms else NOTHING if arms else None
        held = known[0]
        for t in known[1:]:
            held = common(self.relations, held, t)
        return held if held is not None else wanted

    # -- Tests -------------------------------------------------------------

    def _where(self, test: Expr, holds: bool, env: Env) -> Env:
        """A scope in which *test* came out as *holds*."""
        found = list(_said(test, holds))
        if not found:
            return env
        inner = env.inner()
        for expr, written in found:
            t = self.index.resolve(written, env.at)
            if t is not None:
                self._narrow(expr, t, inner)
        return inner

    def _hold(self, test: Expr, holds: bool, env: Env) -> None:
        """From here on, *test* came out as *holds* in *env*."""
        for expr, written in _said(test, holds):
            t = self.index.resolve(written, env.at)
            if t is not None:
                self._narrow(expr, t, env)

    def _narrow(self, expr: Expr, t: Type, env: Env) -> None:
        key = _path(expr)
        if key is None:
            return
        before = self.value(expr, env)
        if before is not None and before != t:
            if self.relations.converts(before, t) not in (None, FREE):
                return
            if before[0] != "x" and self.relations.converts(t, before) in (None, FREE):
                t = ("i", (t, before))
        self._narrowed.add(key)
        env.names[_NARROWED + key] = t
        if key == "this":
            env.at = replace(env.at, receivers=(t, *env.at.receivers))

    def _tested(self, key: str | None, env: Env) -> tuple[bool, Value]:
        """What a test said of *key*, unless something nearer has its first name."""
        if key not in self._narrowed:
            return False, None
        root = str(key).partition(".")[0]
        at: Env | None = env
        while at is not None:
            if _NARROWED + str(key) in at.names:
                return True, at.names[_NARROWED + str(key)]
            if root in at.names or self._gives(at, root):
                break
            at = at.up
        return False, None

    def _gives(self, env: Env, name: str) -> bool:
        """Whether *env* is a lambda with a receiver of its own that has the *name*."""
        if env.up is None or env.at.receivers is env.up.at.receivers:
            return False
        r = env.at.receivers[0]
        if name == "this":
            return True
        return r is not None and r[0] != "o" and bool(self.index.members(r, name).hits)

    def _widen(self, names: Iterable[str], env: Env) -> None:
        """Forget what a test said of *names*, which are assigned to: here, and after the
        blocks around that did not declare them."""
        for name in names:
            stale = [k for k in self._narrowed if k == name or k.startswith(f"{name}.")]
            at: Env | None = env if stale else None
            while at is not None:
                for key in stale:
                    at.names.pop(_NARROWED + key, None)
                at = at.up if name not in at.names else None

    def _read_if(self, expr: Any, env: Any, wanted: Type) -> Value:
        _, test, then, otherwise = expr
        self.read(test, env)
        first = self.given(then, self._where(test, True, env), wanted)
        if otherwise is None:
            if first == NOTHING:
                self._hold(test, False, env)
            return UNIT
        second = self.given(otherwise, self._where(test, False, env), wanted)
        if (first == NOTHING) != (second == NOTHING):
            self._hold(test, second == NOTHING, env)
        return self.either((first, second), wanted)

    def _read_when(self, expr: Any, env: Any, wanted: Type) -> Value:
        _, subject, entries = expr
        inner, at = env.inner(), None
        if subject is not None:
            name, written, value = subject
            declared = self.index.resolve(written, env.at)
            t = self.given(value, env, declared)
            at = value
            if name is not None:
                inner.names[name] = declared or t
                at = ("name", name, (), None)
        arms = []
        for tests, body in entries:
            tests = tuple(_about(test, at) for test in tests)
            for test in tests:
                if test is not None and test[0] != "is":
                    self.read(test, inner)
            only = tests[0] if len(tests) == 1 else None
            arm = self.given(body, self._where(only, True, inner), wanted)
            arms.append(arm)
            if arm == NOTHING and only is not None:
                self._hold(only, False, inner)
                if subject is None or subject[0] is None:
                    self._hold(only, False, env)
        return self.either(arms, wanted)

    def _read_else(self, _expr: Any, _env: Any, _wanted: Type) -> Value:
        return None

    # -- Statements --------------------------------------------------------

    def _read_block(self, expr: Any, env: Any, wanted: Type) -> Value:
        inner = env.inner()
        value: Value = UNIT
        ended = False
        last = len(expr[1]) - 1
        for i, statement in enumerate(expr[1]):
            value = self.read(statement, inner, wanted if i == last else None)
            if isinstance(value, TypeName):
                value = self.instance(value)
            ended = ended or value == NOTHING
        return NOTHING if ended else value

    def _read_bind(self, expr: Any, env: Any, _wanted: Type) -> Value:
        _, name, written, value = expr
        declared = self.index.resolve(written, env.at)
        t = self.given(value, env, declared) if value is not None else None
        env.names.pop(_NARROWED + name, None)
        env.names[name] = declared if written is not None else None if t == NULL else t
        return UNIT

    def _read_destructure(self, expr: Any, env: Any, _wanted: Type) -> Value:
        self._take_apart(expr[1], self.value(expr[2], env), env)
        return UNIT

    def _take_apart(self, names: tuple[Any, ...], t: Type, env: Env) -> None:
        info = self.index.info(t)
        parts: list[Type] = []
        if info is not None and t is not None and "data" in info.mods:
            for made in self.index.own(info, ".ctor"):
                if "primary" in made.decl.mods:
                    fixed = self.index.bindings(info, t)
                    parts = [substitute(p, fixed) for p in self.index.signature(made).params]
        for i, name in enumerate(names):
            if name == "_":
                continue
            part = parts[i] if i < len(parts) else None
            if part is None and not parts:
                part = self.operator(t, f"component{i + 1}", (), env)
            env.names[name] = part

    def _read_assign(self, expr: Any, env: Any, _wanted: Type) -> Value:
        _, target, value = expr
        if target is not None and target[0] == "name":
            self._widen((target[1],), env)
        t = self.value(target, env)
        self.given(value, env, t)
        return UNIT

    def _read_accessor(self, expr: Any, env: Any, _wanted: Type) -> Value:
        inner = env.inner()
        t = env.function.expected or self.returned(self.member)
        for name in expr[1]:
            inner.names[name] = t
        self.read(expr[2], inner)
        return UNIT

    def _read_for(self, expr: Any, env: Any, _wanted: Type) -> Value:
        _, names, written, over, body, assigned = expr
        source = self.value(over, env)
        inner = env.inner()
        self._widen(assigned, inner)
        elem = self.index.resolve(written, env.at) if written is not None else None
        if elem is None:
            elem = self._element(source, env)
        if isinstance(names, tuple):
            self._take_apart(names, elem, inner)
        else:
            inner.names[names] = elem
        self.read(body, inner)
        return UNIT

    def _element(self, t: Type, env: Env) -> Type:
        if t == STRING:
            return CHAR
        elem = self.kt.element(t, self.index)
        if elem is not None:
            return elem
        return self.operator(self.operator(t, "iterator", (), env), "next", (), env)

    def _read_while(self, expr: Any, env: Any, _wanted: Type) -> Value:
        _, test, body, assigned = expr
        inner = env.inner()
        self._widen(assigned, inner)
        self.read(test, inner)
        self.read(body, self._where(test, True, inner))
        return UNIT

    def _read_try(self, expr: Any, env: Any, wanted: Type) -> Value:
        _, block, caught, last = expr
        arms = [self.given(block, env, wanted)]
        for name, written, body in caught:
            inner = env.inner()
            inner.names[name] = self.index.resolve(written, env.at)
            arms.append(self.given(body, inner, wanted))
        self.read(last, env)
        return self.either(arms, wanted)

    def _read_return(self, expr: Any, env: Any, _wanted: Type) -> Value:
        _, value, label = expr
        at: Env | None = env
        frame = env.function
        while at is not None:
            frame = at.function
            if (not frame.is_lambda) if label is None else frame.label == label:
                break
            at = at.up
        asked = frame.expected if frame.expected != UNIT else None
        frame.returned.append(self.given(value, env, asked) if value is not None else UNIT)
        return NOTHING

    def _read_exit(self, expr: Any, env: Any, _wanted: Type) -> Value:
        self.read(expr[1], env)
        return NOTHING

    def _read_jump(self, _expr: Any, _env: Any, _wanted: Type) -> Value:
        return NOTHING

    # -- Functions as values -----------------------------------------------

    def _read_lambda(self, expr: Any, env: Any, wanted: Type) -> Value:
        return self.open_type(Deferred(expr, env), wanted)

    def open_type(self, value: Deferred, wanted: Type) -> Type:
        if value.expr[0] == "ref":
            return self.value(value.expr, value.env, wanted)
        _, names, body, block, _, label = value.expr
        env = value.env
        assert isinstance(env, Env)
        function = self.index.function_type(wanted)
        rest, returns, receiver = self._asked_of(function)
        if not block:
            _, body, written, extended = body
            returns = self.index.resolve(written, env.at) if written is not None else returns
            receiver = self.index.resolve(extended, env.at) if extended is not None else receiver
        frame = _Frame(returns, label, receiver, is_lambda=block)
        inner = env.inner(frame)  # type: ignore[arg-type]
        if receiver is not None or (function is None and block):
            inner.at = replace(env.at, receivers=(receiver, *env.at.receivers))
        taken = self._bind_inputs(names, rest, function is not None, inner)
        asked = returns if returns != UNIT else None
        t = self.either([self.given(body, inner, asked), *frame.returned], asked)
        # What the body gives says more than what is asked for.
        gives = returns if t in (None, NULL) or returns == UNIT else t
        front = (receiver,) if receiver is not None else ()
        return ("f", (*front, *taken), gives, receiver is not None, None)

    @staticmethod
    def _asked_of(function: Any) -> tuple[tuple[Type, ...], Type, Type]:
        """The inputs, the result and the receiver that the type *function* gives a lambda."""
        if function is None:
            return (), None, None
        _, inputs, returns, extends, *_ = function
        inputs = inputs or ()
        if not extends:
            return inputs, returns, None
        return inputs[1:], returns, inputs[0] if inputs else None

    def _bind_inputs(
        self, names: Any, inputs: tuple[Type, ...], is_known: bool, env: Env
    ) -> tuple[Type, ...]:
        """Binds what a lambda is given to its *names*, or to ``it``."""
        if names is None:
            if len(inputs) == 1 or not is_known:
                env.names["it"] = inputs[0] if inputs else None
            return inputs
        taken = []
        for i, (name, written) in enumerate(names):
            t = inputs[i] if i < len(inputs) else None
            if written is not None:
                t = self.index.resolve(written, env.at)
            taken.append(t)
            if isinstance(name, tuple):
                self._take_apart(name, t, env)
            else:
                env.names[name] = t
        return tuple(taken)

    def _read_ref(self, expr: Any, env: Any, wanted: Type) -> Value:
        """``Foo::bar``, answered with the function it names."""
        _, held, name, site = expr
        if held is None:
            return self._ref_to(self._free_targets(name, env), None, site, wanted)
        on = self.read(held, env)
        t = on.type if isinstance(on, TypeName) else self.type_of(on)
        if t is None or t[0] == "x":
            self.answer(site, OUTSIDE if t is not None else Answer(unknown="receiver"))
            return None
        if isinstance(on, TypeName) and (made := self._made_inside(t, name, env)):
            return self._ref_to(made, None, site, wanted)
        #: What it is called on where that is its first parameter.
        first = t if isinstance(on, TypeName) and self.instance(on) != t else None
        for hit in self.index.members(t, name).hits:
            if hit.member.is_value:
                self._answer_members(site, (hit.member,))
                return ("f", (first,) if first is not None else (), self.held(hit), False, None)
        return self._ref_to(self._first_targets(self.on(t, name, env)), first, site, wanted)

    def _free_targets(self, name: str, env: Env) -> list[Any]:
        """What ``::name`` may stand for."""
        found, local = env.find(name)
        if found and isinstance(local, Group):
            return [(hit, None) for hit in local.hits]
        return self._first_targets(self.free(name, env))

    def _made_inside(self, t: Type, name: str, env: Env) -> list[Any]:
        """The constructors of the type *name* inside *t*."""
        inside = self.statics(t, name)[1]
        return self._first_targets(s for info in inside for s in self.constructed(info, env))

    @staticmethod
    def _first_targets(scopes: Iterable[Scoped]) -> list[Any]:
        for scope in scopes:
            if scope.targets:
                return [(t.hit, t.made) for t in scope.targets]
        return []

    def _ref_to(self, targets: list[Any], first: Type, site: int, wanted: Type) -> Value:
        """Answers a reference to one of *targets*, whose first parameter is *first* where
        it names a type."""
        unbound = first is not None
        if not targets:
            self.answer(site, Answer(unknown="name"))
            return None
        fitting = self._referred(targets, unbound, wanted) if len(targets) > 1 else targets
        self._answer_members(site, (hit.member for hit, _ in fitting))
        if len(fitting) != 1:
            return None
        ((hit, made),) = fitting
        params = [substitute(p, hit.bindings) for p in self.index.signature(hit.member).params]
        if hit.member.decl.receiver is not None and not unbound:
            params = params[1:]
        elif unbound and hit.member.decl.receiver is None and made is None:
            params.insert(0, first)
        gives = self.index.instance(made) if made is not None else self.held(hit)
        return ("f", tuple(params), gives, False, None)

    def _referred(self, targets: list[Any], unbound: bool, wanted: Type) -> list[Any]:
        """Those of *targets* that go as the function type *wanted*."""
        function = self.index.function_type(wanted)
        if function is None or function[1] is None:
            return targets
        kept = []
        for hit, made in targets:
            params = self.index.signature(hit.member).params
            extends = hit.member.decl.receiver is not None
            if extends and not unbound:
                params = params[1:]
            given = function[1][1:] if unbound and not extends else function[1]
            if len(params) == len(given) and all(
                self.relations.converts(g, p) is not None
                for g, p in zip(given, params, strict=True)
            ):
                kept.append((hit, made))
        return kept or targets

    def _read_delegate(self, expr: Any, env: Any, _wanted: Type) -> Value:
        return self.operator(self.value(expr[1], env), "getValue", (None, None), env)

    # -- Declarations ------------------------------------------------------

    def _read_localfn(self, expr: Any, env: Any, _wanted: Type) -> Value:
        member = member_of(expr[1])
        found = env.names.get(member.name)
        same = found.hits if isinstance(found, Group) else ()
        id_ = f"{self.member.id}/{member.name}@{member.line}.{len(same)}"
        made = self.index.member_at(id_, member, env.at.owner, env.at, "")
        env.names[member.name] = Group(member.name, (*same, Hit(made, {}, 0)))
        if member.value is not None:
            self.inside[id_] = (self._entered(made, env.at.receivers, env), member.value)
        self.read(expr[2], self._entered(made, env.at.receivers, env))
        return UNIT

    def _read_local(self, expr: Any, env: Any, _wanted: Type) -> Value:
        """A class or an object declared here, whose bodies see the names around them."""
        _, given, name, parts = expr
        owner = env.at.owner
        info = self.index.types.get(f"{owner.key}.{given}") if owner is not None else None
        if info is None:
            # One with type parameters has their number in its key.
            held = owner.nested.items() if owner is not None else ()
            info = next((t for (n, _), t in held if n == given), None)
        if info is None:
            return None
        t = self.index.instance(info)
        if name is not None:
            env.names[name] = TypeName(t)
            if not info.params:
                env.at = replace(env.at, params={**env.at.params, name: t})
        assert t is not None
        receivers = (t, ("o", *t[1:]), *env.at.receivers)
        read = []
        for member_name, place, body, value in parts:
            if place < 0:
                around = replace(env.at, owner=info, receivers=receivers)
                read.append((body, Env(around, env.function, env)))
                continue
            member = info.members.of(member_name)[place]
            inner = self._entered(member, receivers, env)
            read.append((body, inner))
            if value is not None:
                self.inside[member.id] = (inner, value)
        for body, inner in read:
            self.read(body, inner)
        return t if name is None else UNIT

    # -- Calls -------------------------------------------------------------

    def _read_call(self, expr: Any, env: Any, wanted: Type) -> Value:
        _, callee, written = expr
        form = callee[0] if callee is not None else None
        if form == "name":
            return self._call_name(callee, written, env, wanted)
        if form == "member":
            return self._call_member(callee, written, env, wanted)
        held = self.value(callee, env)
        args = self.arguments_of(written, env)
        done, t = self.invoked(held, None, args, env, wanted)
        if not done:
            self.settle(args)
        return t

    def _call_name(self, callee: Any, written: Any, env: Env, wanted: Type) -> Type:
        _, name, targs, site = callee
        given = self._targs(targs, env)
        args = self.arguments_of(written, env)
        found, local = env.find(name)
        if found:
            done, t = self._call_local(name, local, site, args, given, env, wanted)
            if done:
                return t
        unread = any(r is None or r[0] == "x" for r in env.at.receivers)
        made = next((r for r in env.at.receivers if r is None or r[0] != "o"), None)
        scopes = self.free(name, env)
        if made is not None and made[0] == "x" and name == self.member.name:
            scopes = self._but_itself(scopes)
        done, t = self.run(scopes, site, args, given, env, wanted, strict=unread)
        if done:
            if name in _CHECKS and written and not self.answers.get(site, OUTSIDE).symbols:
                self._hold(written[0][2], True, env)
            return t
        self.settle(args)
        return self._unfound(name, site, len(args), given, made, env)

    def _unfound(
        self, name: str, site: int, count: int, given: tuple[Type, ...], made: Type, env: Env
    ) -> Type:
        """Answers a call of a *name* no scope has, *made* being the nearest receiver."""
        t = None
        if made is None and None not in env.at.receivers:
            self.answer(site, Answer(unknown="name"))
        else:
            t = self._unwritten(made, name, site, count)
        if t is None and name[:1].isupper():
            # The constructor of a class nobody read.
            t = self.kt.names.type(name, given, env.at, self.index)
        return t

    def _call_local(
        self,
        name: str,
        local: Value,
        site: int,
        args: list[Given],
        given: tuple[Type, ...],
        env: Env,
        wanted: Type,
    ) -> tuple[bool, Type]:
        """Calls what the body itself binds to *name*."""
        if isinstance(local, Group):
            return self.run(self._local(local, env), site, args, given, env, wanted)
        if isinstance(local, TypeName):
            info = self.index.info(local.type)
            scopes = self.constructed(info, env) if info is not None else ()
            return self.run(scopes, site, args, given, env, wanted)
        if (t := self.type_of(local)) is not None:
            held = Scoped(values=(Held(t),))
            return self.run(chain((held,), self.free(name, env)), site, args, given, env, wanted)
        # A function of the name is more likely than a value of an unread type.
        return self._after_value(self.free(name, env), site, args, given, env, wanted)

    def _but_itself(self, scopes: Iterable[Scoped]) -> Iterable[Scoped]:
        """``fun show() { dialog.apply { show() } }`` hardly means itself."""
        for scope in scopes:
            yield scope._replace(
                targets=[t for t in scope.targets if t.extends or t.member.id != self.member.id]
            )

    def _after_value(self, scopes: Iterable[Scoped], *call: Any) -> tuple[bool, Type]:
        """A call where a value nobody could type has the name."""
        return self.run([*scopes, Scoped(values=(Held(None),))], *call)

    def _local(self, group: Group, env: Env) -> Iterable[Any]:
        yield self._scoped(group.hits, env)
        for r in env.at.receivers:
            if r is not None and r[0] != "o":
                yield self._extending(group.hits, r, env)

    def _call_member(self, callee: Any, written: Any, env: Env, wanted: Type) -> Type:
        _, before, name, targs, site = callee
        given = self._targs(targs, env)
        if before is not None and before[0] == "base":
            return self._call_base(before, name, site, self.arguments_of(written, env), env)
        held = self.read(before, env)
        args = self.arguments_of(written, env)
        if isinstance(held, Namespace):
            return self._call_in_package(f"{held.path}.{name}", site, args, given, env, wanted)
        if isinstance(held, TypeName):
            t = held.type
            if t is None or t[0] != "c":
                return self._call_on(t, name, site, args, given, env, wanted)
            done, made = self._call_static(t, name, site, args, given, env, wanted)
            if done:
                return made
        return self._call_on(self.type_of(held), name, site, args, given, env, wanted)

    def _call_static(
        self,
        t: Any,
        name: str,
        site: int | None,
        args: list[Given],
        targs: tuple[Type, ...],
        env: Env,
        wanted: Type,
    ) -> tuple[bool, Type]:
        """``Foo.name(...)`` on the name of a class."""
        hits, types = self.statics(t, name)
        scopes = [self._scoped(hits, env)]
        for info in types:
            scopes += self.constructed(info, env)
        return self.run(scopes, site, args, targs, env, wanted)

    def _call_in_package(
        self,
        full: str,
        site: int | None,
        args: list[Given],
        targs: tuple[Type, ...],
        env: Env,
        wanted: Type,
    ) -> Type:
        held = self.kt.names.named(full, env.at.path, self.index)
        members = [Hit(it, {}, 0) for it in held if isinstance(it, MemberInfo)]
        scopes = [self._scoped(members, env)]
        for it in held:
            if not isinstance(it, MemberInfo):
                scopes += self.constructed(it, env)
        done, t = self.run(scopes, site, args, targs, env, wanted)
        if not done:
            self.settle(args)
            self.answer(site, Answer(unknown="name"))
        return t

    def _call_base(
        self, before: Any, name: str, site: int | None, args: list[Given], env: Env
    ) -> Type:
        """``super.name(...)``: the first base that has the function."""
        bases = self._bases(before, env)
        scopes = [
            self._scoped(self.index.members(base, name).hits, env)
            for base in bases
            if base is not None
        ]
        done, t = self.run(scopes, site, args, (), env)
        if done:
            return t
        self.settle(args)
        read = all(b is not None and not self.index.ancestors(b).unknown for b in bases)
        self.answer(site, OUTSIDE if read else Answer(unknown="member"))
        return None

    def _call_on(
        self,
        t: Type,
        name: str,
        site: int | None,
        args: list[Given],
        targs: tuple[Type, ...],
        env: Env,
        wanted: Type,
    ) -> Type:
        """``x.name(...)`` on a value of the type *t*."""
        if t is None:
            return self._call_on_unknown(name, site, args, targs, env, wanted)
        if t[0] == "f" and name == "invoke":
            return self.invoked(t, site, args, env, wanted)[1]
        scopes = self.on(t, name, env)
        if self.kt.universal(name, len(args)) is not None:
            # A member of every value, which no extension comes before.
            scopes = [next(iter(scopes))]
        done, made = self.run(scopes, site, args, targs, env, wanted)
        if done:
            return made
        self.settle(args)
        return self._unwritten(t, name, site, len(args))

    def _unwritten(self, t: Type, name: str, site: int | None, count: int) -> Type:
        """A call on a *t* of a function no declaration in sight has: one every value has
        or one of something unread."""
        universal = self.kt.universal(name, count)
        if t is None:
            self.answer(site, Answer(unknown="receiver"))
            return universal
        chain = self.index.ancestors(t)
        outside = universal or (not chain.unknown and (chain.unseen or t[0] in ("f", "n")))
        self.answer(site, OUTSIDE if outside else Answer(unknown="member"))
        return universal

    def _call_on_unknown(
        self,
        name: str,
        site: int | None,
        args: list[Given],
        targs: tuple[Type, ...],
        env: Env,
        wanted: Type,
    ) -> Type:
        """A call on something nobody could type: an extension in sight is what it runs,
        where the library has none of that name."""
        values = [r for r in env.at.receivers if r is not None and r[0] != "o"]
        scopes = [
            self._of_unread(self._extending(self.index.members(r, name).hits, None, env))
            for r in values
        ]
        for level in self.kt.names.levels(name, env.at, self.index):
            if level.outside is not None or level.unread:
                break
            scope = self._extending([Hit(m, {}, 0) for m in level.members], None, env)
            scopes.append(scope if level.explicit else self._of_unread(scope))
        library = [t for scope in scopes for t in scope.targets if t.member.library]
        if all(_takes_anything(t.member, self.index) for t in library):
            done, t = self.run(scopes, site, args, targs, env, wanted)
            if done:
                return t
        self.settle(args)
        return self._unwritten(None, name, site, len(args))

    def _of_unread(self, scope: Scoped) -> Scoped:
        """Without the extensions of what the library declares, unless they are the file's
        own: a value of a ``String`` or a ``List`` would most often have been typed."""
        kept = []
        for target in scope.targets:
            first = self.index.signature(target.member).params[0]
            info = self.index.info(first)
            owner = target.member.owner
            own = target.member.place.path == self.path and owner and owner.kind == "package"
            if own or target.member.library or info is None or not info.library:
                kept.append(target)
        return scope._replace(targets=kept)

    def _read_super(self, expr: Any, env: Any, _wanted: Type) -> Value:
        """The constructor of the base class, run by the header or a constructor."""
        _, written, given, site = expr
        t = self.index.resolve(written, env.at) if written is not None else None
        if written is None and env.at.owner is not None:
            bases = self.index.bases(env.at.owner)
            t = next((b for b in bases if self._is_class(b)), None)
        return self._construct(t, given, env, site)

    def _is_class(self, t: Type) -> bool:
        info = self.index.info(t)
        return info is None or info.kind != "interface"

    def _read_own(self, expr: Any, env: Any, _wanted: Type) -> Value:
        """``this(...)``, or what an ``enum`` entry hands its class."""
        owner = env.at.owner
        t = self.index.instance(owner) if owner is not None else None
        return self._construct(t, expr[1], env, expr[2])

    def _construct(self, t: Type, written: Any, env: Env, site: int | None) -> Type:
        args = self.arguments_of(written, env)
        info = self.index.info(t)
        if info is not None:
            done, made = self.run(self.constructed(info, env), site, args, (), env)
            if done:
                return made
        self.settle(args)
        outside = t is not None and t[0] == "x"
        self.answer(site, OUTSIDE if outside else Answer(unknown="name"))
        return t


def _takes_anything(member: MemberInfo, index: Index) -> bool:
    """Whether *member* extends every type there is (``let``, ``apply``)."""
    first = index.signature(member).params[0]
    return first is not None and first[0] == "v" and not any(index.bounds(first))


def _path(expr: Expr) -> str | None:
    """``a.b`` for a name or a path of names, which a test can narrow."""
    if expr is None:
        return None
    if expr[0] == "name":
        return str(expr[1])
    if expr[0] == "this":
        return "this" if expr[1] is None else None
    if expr[0] == "member":
        around = _path(expr[1])
        return f"{around}.{expr[2]}" if around is not None else None
    return None


def _said(test: Expr, holds: bool) -> Iterable[tuple[Expr, Any]]:
    """What *test* says where it came out as *holds*: an expression and its type."""
    if test is None:
        return
    match test[0]:
        case "is":
            if test[3] != holds:
                yield test[1], test[2]
        case "not":
            yield from _said(test[1], not holds)
        case "and" | "or":
            if holds == (test[0] == "and"):
                yield from _said(test[1], holds)
                yield from _said(test[2], holds)


def _about(test: Expr, subject: Expr) -> Expr:
    """A test of a ``when`` with its *subject* written out."""
    if test is not None and test[0] == "is" and test[1] is None:
        return ("is", subject, *test[2:])
    return test
