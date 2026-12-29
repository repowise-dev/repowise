"""Reads one body in source order and says what each called name is.

A lambda is read once per set of parameter types tried on it. Only the reading with
the chosen parameter's types writes answers: a trial reads with ``recording`` off.
"""

from __future__ import annotations

from contextlib import suppress
from typing import Any

from .evaluate import Answer, Evaluator, LimitError
from .facts import Body, member_of
from .frontend import Place
from .index import Index, MemberInfo
from .types import NULL, Type
from .values import Deferred, Group, Hit, Scope, Value, value_type


class _Function:
    """What is shared by the scopes of one function or lambda."""

    __slots__ = ("expected", "returned", "trail")

    def __init__(self, expected: Type, trail: tuple[Any, ...]) -> None:
        #: What a ``return`` should give.
        self.expected = expected
        self.returned: list[Type] = []
        #: The parameter types each lambda around was given, which name this reading.
        self.trail = trail


class Env:
    """The names of one scope."""

    __slots__ = ("at", "function", "names", "up")

    def __init__(self, at: Place, function: _Function, up: Env | None = None) -> None:
        self.at = at
        self.function = function
        self.up = up
        self.names: dict[str, Value] = {}

    def inner(self, function: _Function | None = None) -> Env:
        return Env(self.at, function or self.function, self)

    def find(self, name: str) -> tuple[bool, Value]:
        env: Env | None = self
        while env is not None:
            if name in env.names:
                return True, env.names[name]
            env = env.up
        return False, None


class Walker(Evaluator):
    """One reading of one member's body."""

    def __init__(self, index: Index, member: MemberInfo) -> None:
        super().__init__(index, member)
        self._lambdas: dict[tuple[Any, ...], tuple[Type, bool]] = {}
        self._locals: dict[int, MemberInfo] = {}

    def variable(self, name: str, at: Scope) -> tuple[bool, Value]:
        return at.find(name) if isinstance(at, Env) else (False, None)

    def walk(self, body: Body) -> dict[int, Answer]:
        """The answer of each site; ``limit`` for one in an expression nested too deep,
        and for those a body with too many steps left open."""
        signature = self.index.signature(self.member)
        expected = signature.ret
        if "async" in self.member.decl.mods:
            expected = self.lang.awaited(expected) or expected
        env = Env(self.member.place, _Function(expected, ()))
        env.names.update(self.lang.captured(self.member, self.index))
        self._bind_parameters(env, self.member, signature.params)
        if self.member.decl.kind in ("property", "indexer"):
            env.names["value"] = signature.ret
        with suppress(LimitError):
            self.read(body.root, env)
        for site in range(len(body.sites)):
            self.answers.setdefault(site, Answer(unknown="limit"))
        return self.answers

    @staticmethod
    def _bind_parameters(env: Env, member: MemberInfo, types: tuple[Type, ...]) -> None:
        for param, t in zip(member.decl.params, types, strict=True):
            env.names[param.name] = t

    # -- Lambdas -------------------------------------------------------------

    def _read_outvar(self, expr: Any, env: Env, wanted: Type) -> Value:
        t = self.index.resolve(expr[2], env.at) or wanted
        env.names[expr[1]] = t
        return t

    def lambda_result(
        self, lambda_: Deferred, params: tuple[Value, ...], returns: Type
    ) -> tuple[Type, bool]:
        """What the body gives with parameters of these types, and whether any value."""
        _, names, body, block, waits, ends, *_ = lambda_.expr
        env = lambda_.env
        assert isinstance(env, Env)
        count = len(names or ())
        given = params if len(params) == count else (None,) * count
        trail = (*env.function.trail, given)
        key = (id(lambda_.expr), trail, returns)
        if not self._recording and key in self._lambdas:
            return self._lambdas[key]
        expected = (self.lang.awaited(returns) if waits else returns) if returns else None
        inner = env.inner(_Function(expected, trail))
        for param, t in zip(names or (), given, strict=True):
            written = self.index.resolve(param[1], env.at)
            inner.names[param[0]] = written if param[1] is not None else t
        result: tuple[Type, bool]
        if block:
            self.read(body, inner)
            returned = inner.function.returned
            result = (self._joined(returned) if returned else None, ends == "value")
        else:
            asked = expected if expected != self.lang.void else None
            t = self.given(body, inner, asked)
            result = (None if t == NULL else t, t != self.lang.void)
        self._lambdas[key] = result
        return result

    # -- Statements ----------------------------------------------------------

    def _read_block(self, expr: Any, env: Env, _wanted: Type) -> Value:
        inner = env.inner()
        for statement in expr[1]:
            if statement is not None and statement[0] == "localfn":
                self._declare_local(statement, inner)
        self.read_all(expr[1], inner)
        return None

    def _declare_local(self, expr: Any, env: Env) -> MemberInfo:
        """A function inside a body, known from the start of its block."""
        member = member_of(expr[1])
        made = self._locals.get(id(expr))
        if made is None:
            id_ = f"{self.member.id}/{member.name}@{len(self._locals)}"
            made = self.index.member_at(id_, member, env.at.owner, env.at, "")
            self._locals[id(expr)] = made
        env.names[member.name] = Group(member.name, (Hit(made, {}, 0),))
        return made

    def _read_localfn(self, expr: Any, env: Env, _wanted: Type) -> Value:
        made = self._locals.get(id(expr)) or self._declare_local(expr, env)
        signature = self.index.signature(made)
        expected = signature.ret
        if "async" in made.decl.mods:
            expected = self.lang.awaited(expected) or expected
        inner = Env(made.place, _Function(expected, env.function.trail), env)
        self._bind_parameters(inner, made, signature.params)
        self.read(expr[2], inner)
        return None

    def _read_bind(self, expr: Any, env: Env, _wanted: Type) -> Value:
        _, name, written, value = expr
        declared = self.index.resolve(written, env.at)
        read = self.read(value, env, declared) if value is not None else None
        if written is not None:
            env.names[name] = declared
        else:
            env.names[name] = value_type(read)
        return None

    def _read_destructure(self, expr: Any, env: Env, wanted: Type) -> Value:
        t = self.value(expr[2], env) if expr[2] is not None else wanted
        self.bind_names(expr[1], t, env)
        return None

    def bind_names(self, names: tuple[Any, ...], t: Type, env: Env) -> None:
        parts = self._parts(t, len(names)) or (None,) * len(names)
        for name, part in zip(names, parts, strict=True):
            if isinstance(name, tuple):
                self.bind_names(name, part, env)
            else:
                env.names[name] = part

    def _parts(self, t: Type, count: int) -> tuple[Type, ...] | None:
        """The *count* values *t* comes apart into."""
        if t is None:
            return None
        if t[0] == "t":
            return t[1] if len(t[1]) == count else None
        return self.lang.taken_apart(t, count, self.index)

    def _read_foreach(self, expr: Any, env: Env, _wanted: Type) -> Value:
        _, names, written, over, body = expr
        source = self.value(over, env)
        inner = env.inner()
        elem = self.lang.element(source, self.index)
        if written is not None:
            elem = self.index.resolve(written, env.at)
        if isinstance(names, tuple):
            self.bind_names(names, elem, inner)
        else:
            inner.names[names] = elem
        self.read(body, inner)
        return None

    def _read_assign(self, expr: Any, env: Env, _wanted: Type) -> Value:
        _, target, value = expr
        if target is None or target == ("name", "_", (), None) or target[0] in ("tuple", "seq"):
            self.read(target, env)
            return self.value(value, env)
        t = self.value(target, env)
        self.given(value, env, t)
        return t

    def _read_return(self, expr: Any, env: Env, _wanted: Type) -> Value:
        if expr[1] is not None:
            asked = env.function.expected
            t = self.given(expr[1], env, asked if asked != self.lang.void else None)
            env.function.returned.append(t)
        return None

    def _read_yield(self, expr: Any, env: Env, _wanted: Type) -> Value:
        self.given(expr[1], env, self.lang.element(env.function.expected, self.index))
        return None

    def _read_exit(self, expr: Any, env: Env, _wanted: Type) -> Value:
        self.read(expr[1], env)
        return NULL

    # -- Patterns ------------------------------------------------------------

    def _read_typetest(self, expr: Any, env: Env, _wanted: Type) -> Value:
        self.match(expr[2], self.value(expr[1], env), env)
        return self.lang.truth

    def match(self, pattern: Any, t: Type, env: Env) -> None:
        """Bind what *pattern* names, tested on a value of *t*."""
        name, written, held, exprs = pattern
        if written is not None:
            t = self.index.resolve(written, env.at)
        else:
            t = self.lang.receiver(t, "")
        if name is not None:
            env.names[name] = t
        elements = self._parts(t, len(held)) if held and held[0][0] is None else None
        for i, (label, inner) in enumerate(held):
            if label is not None:
                part = value_type(self.member_value(t, label, (), env))
            else:
                part = elements[i] if elements is not None else t
            self.match(inner, part, env)
        self.read_all(exprs, env)

    def _read_switch(self, expr: Any, env: Env, wanted: Type) -> Value:
        t = self.value(expr[1], env)
        arms: list[Type] = []
        for pattern, guards, body in expr[2]:
            inner = env.inner()
            self.match(pattern, t, inner)
            self.read_all(guards, inner)
            arms.append(self.given(body, inner, wanted))
        return self._joined(arms, wanted)
