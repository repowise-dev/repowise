"""Reads one Swift body in source order and says what each called name runs."""

from __future__ import annotations

from collections.abc import Iterable
from contextlib import suppress
from typing import Any

from ....parser.flow.swift import AUTOCLOSURE, INIT, VARIADIC
from ....parser.flow.swift_body import NOT
from ...evaluate import OUTSIDE, Answer, LimitError
from ...facts import Body, Expr, member_of
from ...index import MemberInfo
from ...types import NULL, Type
from ...values import Deferred, Group, Hit, Namespace, TypeName, Value
from ...walk import Env, _Function
from .calling import OF_THEIRS, Caller, Level, is_open_form
from .choosing import Given, unconverted
from .known import (
    ARRAY,
    BOOL,
    CLOSED_RANGE,
    DICTIONARY,
    DOUBLE,
    ERROR,
    FROM,
    INT,
    LIKE_ITSELF,
    OF_STYLE,
    ONE_OF_ITSELF,
    PARTS_OF_STYLE,
    RANGE,
    STRING,
    THROUGH,
    UP_TO,
    VIEW,
    VOID,
    is_optional,
    literal,
    optional,
    stripped,
    sure,
)
from .names import names_a_type
from .relations import common, starts_with_dot

_NUMBERS = {"Int": INT, "Double": DOUBLE}
#: The operators of the library that give what they take, with two operands and with one.
_ARITHMETIC = frozenset({"+", "-", "*", "/", "%", "&", "|", "^", "&+", "&-", "&*"})
_SIGNS = frozenset({"+", "-", "~"})
#: The ranges without a start.
_OPEN = {"..<": UP_TO, "...": THROUGH}


class SwiftReader(Caller):
    def walk(self, body: Body) -> dict[int, Answer]:
        if not body.sites:
            return {}
        with suppress(LimitError):
            self.enter(self.member, body.root, Env(self.place, _Function(None, ())))
        for site in range(len(body.sites)):
            self.answers.setdefault(site, Answer(unknown="limit"))
        return self.answers

    def inferred(self) -> Type:
        """What the property holds, which it does not write."""
        self._recording = False
        try:
            env = Env(self.place, _Function(None, ()))
            return self.plain(self.read(self.member.decl.value, env))
        except LimitError:
            return None

    def enter(self, member: MemberInfo, root: Any, around: Env) -> None:
        """Read the function *member*, whose body is *root*."""
        if root is None:
            return
        _, names, defaults, body = root
        params = self.index.signature(member).params
        for default, t in zip(defaults, params, strict=False):
            if default is not None:
                self.given(default, around, t)
        ret = self.program.returned(member) if member.decl.ret is not None else None
        at = self.place if member is self.member else member.place
        env = Env(at, _Function(ret, around.function.trail), around)
        for name, param, t in zip(names, member.decl.params, params, strict=False):
            if param.mode == VARIADIC:
                t = ("c", ARRAY, (t,))
            elif param.mode == AUTOCLOSURE:
                t = ("f", (), t, False, None)
            env.names[name] = t
        waits, self.waits = self.waits, False
        self.read(body, env)
        self.waits = waits

    # -- Types of values ---------------------------------------------------

    def type_of(self, value: Value) -> Type:
        if value is None or isinstance(value, tuple):
            return value
        if isinstance(value, TypeName):
            return ("y", value.type) if value.type is not None else None
        if isinstance(value, Group):
            return self.function_value(value.hits[0]) if len(value.hits) == 1 else None
        return None

    def plain(self, value: Value) -> Type:
        """The type a variable gets from *value*."""
        t = self.program.reduced(self.type_of(value))
        return None if t == NULL else t

    def given(self, expr: Expr, env: Any, wanted: Type) -> Type:
        if expr is not None and expr[0] in ("lambda", "keypath"):
            return self.open_type(Deferred(expr, env), wanted)
        t = self.type_of(self.read(expr, env, wanted))
        return wanted if t == NULL and wanted is not None else t

    def open_type(self, value: Deferred, wanted: Type) -> Type:
        """The type of a closure, or another open argument, where a *wanted* is asked for."""
        expr, env = value.expr, value.env
        if expr[0] not in ("lambda", "keypath"):
            return self.given(expr, env, wanted)
        function = self.index.function_type(wanted) if wanted is not None else None
        inputs = (function[1] or ()) if function is not None else ()
        returns = function[2] if function is not None else None
        if expr[0] == "keypath":
            return self._through(expr, env, inputs[0] if inputs else None)
        result, _ = self.lambda_result(value, inputs, returns)
        return result if function is not None else ("f", self._written(expr, env), result, False, None)

    def _written(self, expr: Any, env: Any) -> tuple[Type, ...]:
        return tuple(self.index.resolve(ref, env.at) for _, ref in expr[1])

    def _through(self, expr: Any, env: Any, root: Type) -> Type:
        """What the path of a ``\\Root.a.b`` leads to."""
        t: Value = self.index.resolve(expr[1], env.at) if expr[1] is not None else root
        for name in expr[2]:
            t = self.select(t, name, env)
        return self.plain(t)

    def lambda_result(
        self, lambda_: Deferred, params: tuple[Value, ...], returns: Type
    ) -> tuple[Type, bool]:
        names = lambda_.expr[1]
        only = params[0] if len(params) == 1 else None
        if len(names) > 1 and isinstance(only, tuple) and only[0] == "t":
            # A closure may take the one tuple it is given apart.
            params = only[1]
        written = self.index.resolve(lambda_.expr[6], lambda_.env.at)
        waits, self.waits = self.waits, False
        try:
            found = super().lambda_result(lambda_, params, written or returns)
        finally:
            self.waits = waits
        return found if written is None else (written, written != VOID)

    def _joined(self, arms: list[Type], wanted: Type = None) -> Type:
        held = common(self.relations, self.program, arms)
        return held if held is not None else wanted

    # -- Names and members -------------------------------------------------

    def _read_this(self, _expr: Any, env: Any, _wanted: Type) -> Value:
        found, value = env.find("self")
        if found:
            return value
        t = self.program.itself(env.at.owner)
        return TypeName(t) if self.is_static() and t is not None else t

    def _read_base(self, _expr: Any, env: Any, _wanted: Type) -> Value:
        t = self._above(env)
        return TypeName(t) if self.is_static() and t is not None else t

    def _above(self, env: Any) -> Type:
        """The class ``super`` stands for."""
        info = self.index.info(self.program.itself(env.at.owner))
        for base in self.index.bases(info) if info is not None else ():
            above = self.index.info(base)
            if above is None or above.kind != "protocol":
                return base
        return None

    def _read_name(self, expr: Any, env: Any, _wanted: Type) -> Value:
        found, value = env.find(expr[1])
        if found:
            return value
        if expr[1] == "Self":
            t = self.program.itself(env.at.owner)
            return TypeName(t) if t is not None else None
        return self.found_name(expr[1], env)

    def _read_member(self, expr: Any, env: Any, wanted: Type) -> Value:
        asked = wanted if starts_with_dot(expr) else None
        held = self.read(expr[1], env, asked)
        found = self.select(held, expr[2], env)
        if found is None and expr[2] in PARTS_OF_STYLE and held == OF_STYLE:
            return VIEW
        return found

    def _read_assign(self, expr: Any, env: Any, wanted: Type) -> Value:
        _, target, value = expr
        if value is not None and is_open_form(value) and target is not None and target[0] == "member":
            on = self.type_of(self.read(target[1], env))
            if self.is_of_apple(on) and self.type_of(self.select(on, target[2], env)) is None:
                self.given(value, env, OF_THEIRS)
                return None
        return super()._read_assign(expr, env, wanted)

    def _read_dot(self, expr: Any, env: Any, wanted: Type) -> Value:
        t = stripped(wanted)
        if t is None:
            return None
        if is_optional(wanted) and expr[1] == "none":
            return wanted
        return self.select(TypeName(t), expr[1], env)

    def _read_type(self, expr: Any, env: Any, _wanted: Type) -> Value:
        t = self.index.resolve(expr[1], env.at)
        return TypeName(t) if t is not None else None

    def _read_typeof(self, expr: Any, env: Any, _wanted: Type) -> Value:
        t = self.plain(self.read(expr[1], env))
        return TypeName(t) if t is not None else None

    def _read_unwrap(self, expr: Any, env: Any, wanted: Type) -> Value:
        value = self.read(expr[1], env, wanted)
        return stripped(value) if isinstance(value, tuple) else value

    def _read_chain(self, expr: Any, env: Any, wanted: Type) -> Value:
        t = self.type_of(self.read(expr[1], env, stripped(wanted)))
        return optional(t) if t is not None and t != VOID else t

    def _read_index(self, expr: Any, env: Any, wanted: Type) -> Value:
        t = self.type_of(self.read(expr[1], env))
        args = self.arguments_of(expr[2], env)
        hits = self.of_kind(t, "subscript", "subscript")
        fits = self.chooser.fitting(hits, args, (), wanted) if hits else []
        if not fits:
            self.settle(args)
            return None
        return self.settled(self._best(fits, args, wanted), None, args)

    # -- Literals and operators --------------------------------------------

    def _read_num(self, expr: Any, _env: Any, _wanted: Type) -> Value:
        return literal(expr[1], _NUMBERS[expr[1]])

    def _read_str(self, expr: Any, env: Any, _wanted: Type) -> Value:
        self.read_all(expr[1], env)
        return literal("String", STRING)

    def _elements(self, values: Iterable[Expr], env: Any, wanted: Type) -> Type:
        return common(
            self.relations, self.program, [self.given(value, env, wanted) for value in values]
        )

    def _read_items(self, expr: Any, env: Any, wanted: Type) -> Value:
        to = stripped(wanted)
        asked = None
        if to is not None and to[0] == "c":
            # What a type is written with may differ from what a loop over it gives.
            written = self.program.associated(to, "ArrayLiteralElement")
            asked = written or self.program.element(to)
        elem = self._elements(expr[1], env, asked)
        if to is not None and asked is not None:
            return to
        return literal("Array", ("c", ARRAY, (elem,)))

    def _read_pairs(self, expr: Any, env: Any, wanted: Type) -> Value:
        to = stripped(wanted)
        key = value = None
        if to is not None and to[0] == "c":
            key, value = (self.program.associated(to, name) for name in ("Key", "Value"))
        keys = self._elements((k for k, _ in expr[1]), env, key)
        values = self._elements((v for _, v in expr[1]), env, value)
        if key is not None or value is not None:
            return to
        return literal("Dictionary", ("c", DICTIONARY, (keys, values)))

    def _read_coalesce(self, expr: Any, env: Any, wanted: Type) -> Value:
        first = self.type_of(self.read(expr[1], env, wanted))
        inner = stripped(first) if first != NULL else None
        other = self.given(expr[2], env, inner if inner is not None else wanted)
        if inner is None:
            return wanted
        return first if is_optional(other) else inner

    def _read_compare(self, expr: Any, env: Any, _wanted: Type) -> Value:
        _, one, two, op = expr
        turned = starts_with_dot(one)
        if turned:
            one, two = two, one
        a = self.type_of(self.read(one, env))
        b = self.given(two, env, self.program.reduced(None if a == NULL else a))
        if self._gives_truth(op):
            return BOOL
        found, t = self._run_operator(op, [b, a] if turned else [a, b])
        return t if found else BOOL

    def _gives_truth(self, op: str) -> bool:
        """Whether every operator *op* that the repo declares gives a ``Bool``."""

        def compute() -> bool:
            held = (m for info in self.index.declaring(op) for m in self.index.own(info, op))
            return all(self.program.returned(m) == BOOL for m in held)

        return self.index.answer(("sw truth", op), compute, True)

    def _run_operator(self, op: str, types: list[Type]) -> tuple[bool, Type]:
        """Whether the repo declares an operator *op* that takes values of *types*, and what
        it gives: nothing where one of them is unknown and the operator may not be meant."""
        if not self.index.runs_own(op):
            return False, None
        args = [Given(None, None, t) for t in types]
        free = [Hit(m, {}, rank) for rank, m in self.program.names.members(op, self.path, self.index)]
        if None not in types:
            above = {h.member.id: h for t in types for h in self.members(t, op)}
            # The library has its own for two of a kind, so none that converts one is meant.
            fits = unconverted(self.chooser.fitting([*above.values(), *free], args, ()))
            best = self._best(fits, args) if fits else []
            rets = {fit.ret for fit in best}
            return bool(best), rets.pop() if len(rets) == 1 else None
        for info in self.index.declaring(op):
            held = [Hit(m, {}, 0) for m in self.index.own(info, op) if self.is_visible(m)]
            if self.chooser.fitting(held, args, (), None, info.key):
                return True, None
        return False, None

    def _read_op(self, expr: Any, env: Any, wanted: Type) -> Value:
        _, op, left, right = expr
        if op in _OPEN and (left is None or right is None):
            t = self.plain(self.read(left if left is not None else right, env))
            found, given = self._run_operator(op, [t])
            return given if found else ("c", _OPEN[op] if left is None else FROM, (t,))
        if left is None:
            b = self.type_of(self.read(right, env, wanted))
            found, t = self._run_operator(op, [b])
            return t if found else BOOL if op == NOT else b if op in _SIGNS else None
        a = self.type_of(self.read(left, env))
        b = self.given(right, env, self.program.reduced(a))
        found, t = self._run_operator(op, [a, b])
        if found:
            return t
        return self._library_operator(op, a, b)

    def _library_operator(self, op: str, a: Type, b: Type) -> Type:
        """What an operator of the library gives for an *a* and a *b*, neither one optional."""
        a, b = sure(a), sure(b)
        held = common(self.relations, self.program, [a, b])
        if op in ("..<", "..."):
            t = self.program.reduced(held)
            return ("c", RANGE if op == "..<" else CLOSED_RANGE, (t,))
        if op in ("<<", ">>", "&<<", "&>>"):
            return a
        if held is None and a is not None and op == "+" and self.program.element(a) is not None:
            return self.program.reduced(a)
        return held if op in _ARITHMETIC else None

    def _read_as(self, expr: Any, env: Any, _wanted: Type) -> Value:
        _, value, written, mode = expr
        t = self.index.resolve(written, env.at)
        self.given(value, env, t)
        return optional(t) if mode and t is not None else t

    def _read_choice(self, expr: Any, env: Any, wanted: Type) -> Value:
        self.read(expr[1], env)
        return self._joined([self.type_of(self.read(arm, env, wanted)) for arm in expr[2]], wanted)

    def _read_tuple(self, expr: Any, env: Any, wanted: Type) -> Value:
        _, values, names = expr
        fits = wanted is not None and wanted[0] == "t" and len(wanted[1]) == len(values)
        asked = wanted[1] if wanted is not None and fits else (None,) * len(values)
        read = tuple(self.given(v, env, t) for v, t in zip(values, asked, strict=True))
        return ("t", read, names)

    def _read_await(self, expr: Any, env: Any, wanted: Type) -> Value:
        waits, self.waits = self.waits, True
        try:
            return self.read(expr[1], env, wanted)
        finally:
            self.waits = waits

    def _read_lambda(self, expr: Any, env: Any, wanted: Type) -> Value:
        return self.open_type(Deferred(expr, env), wanted)

    def _read_keypath(self, expr: Any, env: Any, _wanted: Type) -> Value:
        self._through(expr, env, None)
        return ("x", "KeyPath", ())

    # -- Calls -------------------------------------------------------------

    def _read_named(self, expr: Any, env: Any, _wanted: Type) -> Value:
        """A function named without its labels, which runs later."""
        _, written, site = expr
        value = self.read(written, env)
        if isinstance(value, Group):
            nearest = min(h.depth for h in value.hits)
            self._answer_members(site, (h.member for h in value.hits if h.depth == nearest))
        else:
            self._unread(written[1] if written[0] == "name" else written[2], site, [])
        return None

    def _read_call(self, expr: Any, env: Any, wanted: Type) -> Value:
        _, callee, written = expr
        form = callee[0] if callee is not None else None
        if form == "name":
            args = self.arguments_of(written, env)
            gives = self.run(self.levels(callee[1], env), callee[1], callee[3], args, env, wanted)
            if gives is None and not self.index.runs_own(callee[1]):
                around = next(self._around(env), None)
                if around is not None and around[0] == "x":
                    return around if callee[1] in LIKE_ITSELF else self.another(around, callee[1])
            return gives
        if form in ("member", "dot"):
            return self._call_member(callee, written, env, wanted)
        if form == "type":
            args = self.arguments_of(written, env)
            t = self.index.resolve(callee[1], env.at)
            site = callee[2] if len(callee) > 2 else None
            return self.construct(t, site, args, env, wanted)
        if form == "lambda":
            self.arguments_of(written, env)
            return self.lambda_result(Deferred(callee, env), (), wanted)[0]
        t = self.type_of(self.read(callee, env))
        args = self.arguments_of(written, env)
        done, gives = self._run_value(t, None, args, env, wanted)
        if not done:
            self.settle(args)
        return gives

    def _call_member(self, callee: Any, written: Any, env: Any, wanted: Type) -> Type:
        """``x.name(...)`` or ``.name(...)``, which is one of what its place asks for."""
        receiver: Value
        if callee[0] == "dot":
            name, site = callee[1], callee[3]
            args = self.arguments_of(written, env)
            t = stripped(wanted)
            if t is None or t == OF_THEIRS:
                t = self.implied(name, args, t is not None)
            receiver = TypeName(t) if t is not None else None
        else:
            asked = wanted if starts_with_dot(callee) else None
            name, site = callee[2], callee[4]
            # ``await a.f().g()`` is written for the last call: the first may be a plain one.
            waits, self.waits = self.waits, False
            receiver = self.read(callee[1], env, asked)
            self.waits = waits
            args = self.arguments_of(written, env)
        if isinstance(receiver, Namespace):
            return self.run(self._of_module(name, env), name, site, args, env, wanted)
        t = receiver.type if isinstance(receiver, TypeName) else self.type_of(receiver)
        if t is not None and t[0] == "y":
            receiver, t = TypeName(t[1]), t[1]
        t = self.with_member(t, name)
        if t == NULL or t is None:
            return self._unread(name, site, args)
        if name == INIT:
            return self.construct(t, site, args, env, wanted)
        return self._run_on(receiver, t, name, site, args, env, wanted)

    def _run_on(
        self,
        receiver: Value,
        t: Any,
        name: str,
        site: int | None,
        args: list[Given],
        env: Any,
        wanted: Type,
    ) -> Type:
        levels = [*self.reached(t, name, isinstance(receiver, TypeName))]
        if isinstance(receiver, TypeName):
            inner = self.program.inside(t, name, ()) if names_a_type(name) else None
            levels.append(Level(type=inner))
        elif t[0] == "t":
            levels.append(Level(values=(self._element(t, name),)))
        elif is_optional(t):
            # A function of the value itself, where the grammar lost its ``?``.
            levels += self._levels(self._parted(self.members(stripped(t), name)))
        gives = self.run(levels, name, site, args, env, wanted, on=t)
        if gives is not None:
            return gives
        same = ONE_OF_ITSELF if isinstance(receiver, TypeName) else LIKE_ITSELF
        if t[0] == "x" and name in same and not any(at.hits for at in levels):
            # ``X.default()`` is that of a class of Objective-C.
            return t
        return None if isinstance(receiver, TypeName) else self.another(t, name)

    def _of_module(self, name: str, env: Any) -> list[Level]:
        found = [Level(), *self.levels(name, Env(env.at, env.function))]
        made = [found.pop()] if found[-1].type is not None else []
        return [*found[-2:], *made]

    def _unread(self, name: str, site: int | None, args: list[Given]) -> Type:
        """A call on something nobody could type."""
        self.settle(args)
        unknown = self.index.runs_own(name) or name == INIT
        self.answer(site, Answer(unknown="receiver") if unknown else OUTSIDE)
        return None

    # -- Statements --------------------------------------------------------

    def _read_block(self, expr: Any, env: Any, wanted: Type) -> Value:
        inner = env.inner()
        for statement in expr[1]:
            if statement is not None and statement[0] == "localfn":
                self._declare_local(statement, inner)
        if len(expr[1]) == 1:
            return self.read(expr[1][0], inner, wanted)
        self.read_all(expr[1], inner)
        return None

    def _declare_local(self, expr: Any, env: Env) -> MemberInfo:
        held = env.names.get(expr[1][0])
        made = super()._declare_local(expr, env)
        group = env.names[made.name]
        if isinstance(held, Group) and isinstance(group, Group):
            others = tuple(h for h in held.hits if h.member is not made)
            env.names[made.name] = Group(made.name, (*others, *group.hits))
        return made

    def _read_localfn(self, expr: Any, env: Any, _wanted: Type) -> Value:
        made = self._locals.get(id(expr)) or self._declare_local(expr, env)
        held = env.names.get(made.name)
        if isinstance(held, Group):
            # Of two equal ones, where a lost brace joined their blocks, the last above is meant.
            alike = [h for h in held.hits if h.member.decl.params != made.decl.params]
            env.names[made.name] = Group(made.name, (*alike, Hit(made, {}, 0)))
        self.enter(made, expr[2], env)
        return None

    def _read_let(self, expr: Any, env: Any, _wanted: Type) -> Value:
        _, pattern, written, value = expr
        declared = self.index.resolve(written, env.at)
        read = self.given(value, env, declared) if value is not None else None
        t = declared if written is not None else self.program.reduced(read)
        self.bind(pattern, None if t == NULL else t, env)
        return None

    def _read_getter(self, expr: Any, env: Any, _wanted: Type) -> Value:
        _, name, written, body = expr
        t = env.names[name] = self.index.resolve(written, env.at)
        self.read(body, env.inner(_Function(t, env.function.trail)))
        return None

    def _read_setter(self, expr: Any, env: Any, _wanted: Type) -> Value:
        inner = env.inner(_Function(VOID, env.function.trail))
        inner.names[expr[1]] = env.function.expected
        self.read(expr[2], inner)
        return None

    def _conditions(self, conditions: Iterable[Any], env: Env) -> None:
        for pattern, unwraps, expr in conditions:
            if pattern is None:
                self.read(expr, env)
                continue
            t = self.plain(self.read(expr, env))
            t = sure(t) if unwraps else t
            if unwraps and is_optional(t):
                t = t[2][0] if t is not None else None
            self.bind(pattern, t, env)

    def _read_if(self, expr: Any, env: Any, wanted: Type) -> Value:
        inner = env.inner()
        self._conditions(expr[1], inner)
        first = self.type_of(self.read(expr[2], inner, wanted))
        if expr[3] is None:
            return None
        second = self.type_of(self.read(expr[3], env, wanted))
        return self._joined([first, second], wanted)

    def _read_guard(self, expr: Any, env: Any, _wanted: Type) -> Value:
        self.read(expr[2], env)
        self._conditions(expr[1], env)
        return None

    def _read_while(self, expr: Any, env: Any, _wanted: Type) -> Value:
        inner = env.inner()
        self._conditions(expr[1], inner)
        self.read(expr[2], inner)
        return None

    def _read_for(self, expr: Any, env: Any, _wanted: Type) -> Value:
        _, pattern, written, over, test, body = expr
        t = self.plain(self.read(over, env))
        elem = self.index.resolve(written, env.at) if written is not None else None
        if elem is None and t is not None:
            elem = self.program.element(stripped(t))
        inner = env.inner()
        self.bind(pattern, elem, inner)
        self.read(test, inner)
        self.read(body, inner)
        return None

    def _read_cases(self, expr: Any, env: Any, wanted: Type) -> Value:
        t = self.plain(self.read(expr[1], env))
        arms: list[Type] = []
        for patterns, test, body in expr[2]:
            inner = env.inner()
            for pattern in patterns:
                self.bind(pattern, t, inner)
            self.read(test, inner)
            arms.append(self.type_of(self.read(body, inner, wanted)))
        return self._joined([a for a in arms if a is not None], wanted)

    def _read_try(self, expr: Any, env: Any, wanted: Type) -> Value:
        gives = self.read(expr[1], env, wanted)
        for pattern, test, body in expr[2]:
            inner = env.inner()
            inner.names["error"] = ERROR
            self.bind(pattern, ERROR, inner)
            self.read(test, inner)
            self.read(body, inner)
        return gives

    # -- Patterns ----------------------------------------------------------

    def bind(self, pattern: Any, t: Type, env: Env) -> None:
        """Bind what *pattern* names, matched with a value of *t*."""
        match pattern[0]:
            case "bind":
                env.names[pattern[1]] = t
            case "tuple":
                fits = t is not None and t[0] == "t" and len(t[1]) == len(pattern[1])
                for i, part in enumerate(pattern[1]):
                    self.bind(part, t[1][i] if t is not None and fits else None, env)
            case "some":
                self.bind(pattern[1], stripped(t), env)
            case "as":
                self.bind(pattern[1], self.index.resolve(pattern[2], env.at), env)
            case "case":
                self._bind_case(pattern, t, env)
            case "expr":
                self.given(pattern[1], env, t)

    def _bind_case(self, pattern: Any, t: Type, env: Env) -> None:
        _, around, name, parts = pattern
        if around is not None:
            t = self.index.resolve(around, env.at)
        if parts is None:
            return
        if is_optional(t) and name == "some" and t is not None:
            values: tuple[Type, ...] = (t[2][0],)
        else:
            hits = self.of_kind(stripped(t), name, "case")
            values = self.function_value(hits[0])[1] if hits else ()  # type: ignore[index]
        if len(parts) == 1 and len(values) > 1:
            values = (("t", values, tuple(p.name for p in hits[0].member.decl.params)),)
        for i, part in enumerate(parts):
            self.bind(part, values[i] if i < len(values) else None, env)


__all__ = ["DICTIONARY", "SwiftReader", "member_of"]
