"""Reads one body in source order and says what each called name is.

A lambda is read once per set of parameter types tried on it. Only the reading with
the chosen parameter's types writes answers: a trial reads with ``recording`` off.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from .facts import Body, Expr, member_of
from .frontend import Place
from .index import Index, MemberInfo, TypeInfo
from .overloads import Argument, Choice, Overloads
from .relate import FREE, Relations, same_name
from .types import NULL, Type, bounded, substitute
from .values import (
    Deferred,
    Either,
    Group,
    Held,
    Hit,
    Namespace,
    TypeName,
    Value,
    value_type,
)

#: Steps one body may take, trial readings of its lambdas included.
MAX_STEPS = 200_000
#: How deep expressions may nest. A deeper one is not read.
MAX_DEPTH = 200

#: Forms whose type comes from where they go.
_OPEN_FORMS = frozenset({"lambda", "list"})


class LimitError(Exception):
    """The body took more steps than one may."""


@dataclass(frozen=True, slots=True)
class Answer:
    """What one site calls."""

    #: The symbols it runs, one unless a receiver can be several types.
    symbols: tuple[str, ...] = ()
    #: Why there is none, None for a callee outside the repo.
    unknown: str | None = None
    #: What a refused choice was between.
    candidates: tuple[str, ...] = ()


OUTSIDE = Answer()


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


class Walker:
    """One reading of one member's body."""

    def __init__(self, index: Index, member: MemberInfo) -> None:
        self.index = index
        self.lang = index.lang
        self.member = member
        rigid = {p[1] for p in member.place.params.values() if p is not None}
        self.relations = Relations(index, rigid)
        self.answers: dict[int, Answer] = {}
        self._overloads = Overloads(self.relations, self)
        self._recording = True
        self._steps = 0
        self._depth = 0
        self._lambdas: dict[tuple[Any, ...], tuple[Type, bool]] = {}
        self._locals: dict[int, MemberInfo] = {}

    def walk(self, body: Body) -> dict[int, Answer]:
        """The answer of each site; ``limit`` for one in an expression nested too deep,
        and for those a body with too many steps left open."""
        signature = self.index.signature(self.member)
        expected = signature.ret
        if "async" in self.member.decl.mods:
            expected = self.lang.awaited(expected) or expected
        env = Env(self.member.place, _Function(expected, ()))
        self._bind_primary(env)
        self._bind_parameters(env, self.member, signature.params)
        if self.member.decl.kind in ("property", "indexer"):
            env.names["value"] = signature.ret
        with suppress(LimitError):
            self.read(body.root, env)
        for site in range(len(body.sites)):
            self.answers.setdefault(site, Answer(unknown="limit"))
        return self.answers

    def _bind_primary(self, env: Env) -> None:
        """The parameters of the type's own header, which every member may read."""
        owner = self.member.owner
        for info in owner.members.get(".ctor", ()) if owner is not None else ():
            if "primary" in info.decl.mods and info is not self.member:
                scope = env.names
                types = self.index.signature(info).params
                for param, t in zip(info.decl.params, types, strict=True):
                    if owner is not None and param.name not in owner.members:
                        scope[param.name] = t

    @staticmethod
    def _bind_parameters(env: Env, member: MemberInfo, types: tuple[Type, ...]) -> None:
        for param, t in zip(member.decl.params, types, strict=True):
            env.names[param.name] = t

    # -- Reading -----------------------------------------------------------

    def read(self, expr: Expr, env: Env, wanted: Type = None) -> Value:
        """What *expr* is. *wanted* is the type its place asks for, if one does."""
        if expr is None:
            return None
        self.spend(1)
        if self._depth >= MAX_DEPTH:
            return None
        self._depth += 1
        try:
            reader: Callable[[Any, Env, Type], Value] | None = getattr(
                self, f"_read_{expr[0]}", None
            )
            if reader is None:
                return self.lang.read(expr, env, self)
            return reader(expr, env, wanted)
        finally:
            self._depth -= 1

    def spend(self, steps: int) -> None:
        self._steps += steps
        if self._steps > MAX_STEPS:
            raise LimitError

    def value(self, expr: Expr, env: Env, wanted: Type = None) -> Type:
        """The type of *expr* as a value."""
        return value_type(self.read(expr, env, wanted))

    def given(self, expr: Expr, env: Env, wanted: Type) -> Type:
        """The type of *expr* where a *wanted* is asked for: what has no type of its
        own takes that one."""
        value = self.read(expr, env, wanted)
        if isinstance(value, (Group, Deferred)):
            return wanted
        if value == NULL and wanted is not None:
            return wanted
        return value_type(value)

    def read_all(self, exprs: Iterable[Expr], env: Env) -> None:
        for expr in exprs:
            self.read(expr, env)

    def answer(self, site: int | None, answer: Answer) -> None:
        if self._recording and site is not None:
            self.answers[site] = answer

    def _answer_members(self, site: int | None, members: Iterable[MemberInfo]) -> None:
        """Record which of *members* *site* runs: several that differ are a refusal."""
        found = tuple(members)
        if all(m.library for m in found):
            return self.answer(site, OUTSIDE)
        self._answer_symbols(site, (None if m.library else m.decl.symbol_id for m in found))

    def _answer_symbols(self, site: int | None, symbols: Iterable[str | None]) -> None:
        distinct = tuple(dict.fromkeys(symbols))
        named = tuple(s for s in distinct if s is not None)
        if len(distinct) > 1:
            self.answer(site, Answer(unknown="overload", candidates=named))
        else:
            self.answer(site, Answer(named) if named else Answer(unknown="no_symbol"))

    # -- Values ------------------------------------------------------------

    def _read_lit(self, expr: Any, env: Env, _wanted: Type) -> Value:
        return self.index.resolve(expr[1], env.at)

    def _read_null(self, _expr: Any, _env: Env, _wanted: Type) -> Value:
        return NULL

    def _read_seq(self, expr: Any, env: Env, _wanted: Type) -> Value:
        self.read_all(expr[1], env)
        return None

    def _read_typed(self, expr: Any, env: Env, _wanted: Type) -> Value:
        self.read_all(expr[1], env)
        return self.index.resolve(expr[2], env.at)

    def _read_type(self, expr: Any, env: Env, _wanted: Type) -> Value:
        t = self.index.resolve(expr[1], env.at)
        return TypeName(t) if t is not None else None

    def _read_default(self, expr: Any, env: Env, _wanted: Type) -> Value:
        return self.index.resolve(expr[1], env.at)

    def _read_cast(self, expr: Any, env: Env, _wanted: Type) -> Value:
        t = self.index.resolve(expr[1], env.at)
        self.given(expr[2], env, t)
        return t

    def _read_this(self, _expr: Any, env: Env, _wanted: Type) -> Value:
        return env.at.owner.instance if env.at.owner is not None else None

    def _read_base(self, _expr: Any, env: Env, _wanted: Type) -> Value:
        return self._base_class(env)

    def _base_class(self, env: Env) -> Type:
        owner = env.at.owner
        if owner is None:
            return None
        for base in self.index.bases(owner):
            info = self.index.info(base)
            if info is None or info.kind != "interface":
                return base
        return self.lang.root

    def _read_await(self, expr: Any, env: Env, _wanted: Type) -> Value:
        return self.lang.awaited(self.value(expr[1], env))

    def _read_choice(self, expr: Any, env: Env, wanted: Type) -> Value:
        self.read(expr[1], env)
        return self._joined([self.given(arm, env, wanted) for arm in expr[2]], wanted)

    def _joined(self, arms: list[Type], wanted: Type = None) -> Type:
        """The type of a value that is one of *arms*. An unknown arm makes it unknown."""
        known = [t for t in arms if t != NULL]
        if not known:
            return wanted
        if None in known:
            return None
        held = known[0]
        for t in known[1:]:
            if t == held:
                continue
            up = self.relations.converts(held, t)
            if up is not None and up != FREE:
                held = t
            elif self.relations.converts(t, held) in (None, FREE):
                return wanted
        return held

    def _read_binary(self, expr: Any, env: Env, wanted: Type) -> Value:
        op, left, right = expr[1:]
        if op == "??":
            first = self.lang.receiver(self.value(left, env, wanted), "")
            return self._joined([first, self.given(right, env, first or wanted)], wanted)
        return self.lang.binary(op, self.value(left, env), self.value(right, env), self)

    def _read_tuple(self, expr: Any, env: Env, wanted: Type) -> Value:
        _, values, names = expr
        fits = wanted is not None and wanted[0] == "t" and len(wanted[1]) == len(values)
        asked = wanted[1] if wanted is not None and fits else (None,) * len(values)
        read = tuple(self.given(v, env, t) for v, t in zip(values, asked, strict=True))
        return bounded(("t", read, names))

    def _read_array(self, expr: Any, env: Env, _wanted: Type) -> Value:
        written = self.index.resolve(expr[1], env.at)
        elem = written[1] if written is not None and written[0] == "a" else None
        read = [self.given(value, env, elem) for value in expr[2]]
        if expr[1] is not None:
            return written
        return bounded(("a", self._joined(read) if read else None))

    def _read_list(self, expr: Any, env: Env, wanted: Type) -> Value:
        elem = self.lang.element(wanted, self.index)
        for spread, value in expr[1]:
            self.given(value, env, None if spread else elem)
        return wanted if wanted is not None else Deferred(expr, env)

    def _read_with(self, expr: Any, env: Env, _wanted: Type) -> Value:
        t = self.value(expr[1], env)
        self.read_all(expr[2], env)
        return t

    def _read_fields(self, expr: Any, env: Env, wanted: Type) -> Value:
        """An object initializer: assignments to members of *wanted*, or its elements."""
        for item in expr[1]:
            if item is not None and item[0] == "assign" and item[1] is not None:
                target = item[1]
                named = target[0] == "name" and wanted is not None
                held = value_type(self.member_value(wanted, target[1], (), env)) if named else None
                self.given(item[2], env, held)
            else:
                self._read_added(item, env, wanted)
        return wanted

    def _read_added(self, item: Expr, env: Env, wanted: Type) -> None:
        """An element of a collection initializer, which is a call of ``Add``."""
        values = item[1] if item is not None and item[0] == "fields" else (item,)
        if any(value is not None and _is_open(value) for value in values):
            add = self.member_value(wanted, "Add", (), env, called=True)
            if isinstance(add, Group) and add.hits:
                self._call_group(add, None, [(None, None, value) for value in values], env)
                return
        self.read_all(values, env)

    # -- Names and members -------------------------------------------------

    def _targs(self, written: Iterable[Any], env: Env) -> tuple[Type, ...]:
        return tuple(self.index.resolve(ref, env.at) for ref in written)

    def _read_name(self, expr: Any, env: Env, _wanted: Type) -> Value:
        value = self._named(expr, env)
        return value.type if isinstance(value, Held) else value

    def _named(self, expr: Any, env: Env, *, called: bool = False) -> Value:
        name, targs = expr[1], self._targs(expr[2], env)
        found, value = env.find(name)
        if found:
            return Held(value, None) if called and isinstance(value, tuple) else value
        value = self._named_around(name, targs, env, called)
        if value is None and not called:
            value = self.lang.lookup(name, targs, env.at, self.index)
        if value is not None:
            return value
        imported = tuple(
            hit
            for t in self.lang.member_imports(env.at, self.index)
            for hit in self.index.members(t, name).hits
            if hit.member.static
        )
        held = self._held(imported, name, called)
        if held is not None:
            return held
        if imported:
            return Group(name, imported, None, targs)
        return self.lang.lookup(name, targs, env.at, self.index) if called else None

    def _named_around(self, name: str, targs: tuple[Type, ...], env: Env, called: bool) -> Value:
        """What *name* is in the types around, the nearest first."""
        owner = env.at.owner
        while owner is not None:
            hits, unseen = self.index.members(owner.instance, name)
            held = self._held(hits, name, called)
            if held is not None:
                return self._colour(held, name, called)
            functions = tuple(h for h in hits if h.member.is_function)
            if functions:
                return Group(name, functions, None, targs, unseen)
            if self.lang.may_have(owner.instance, name, None, self.index, static=True):
                further = self._further(owner.outer, name, env)
                if called or further:
                    functions = tuple(h for h in further if h.member.is_function)
                    return Group(name, (), None, targs, True, functions)
            owner = owner.outer
        return None

    def _further(self, owner: TypeInfo | None, name: str, env: Env) -> tuple[Hit, ...]:
        """The members *name* means where no type inside of *owner* has one."""
        while owner is not None:
            hits = self.index.members(owner.instance, name).hits
            if hits:
                return hits
            owner = owner.outer
        imported = self.lang.member_imports(env.at, self.index)
        return tuple(h for t in imported for h in self.index.members(t, name).hits)

    def _held(self, hits: Iterable[Hit], name: str, called: bool) -> Held | None:
        """The first field or property of *hits*; one that is called must hold a function."""
        for hit in hits:
            if not hit.member.is_value:
                return None
            t = self.index.value_of(hit)
            if called and t is not None and t[0] == "c" and not self.index.function_type(t):
                continue
            return Held(t, hit.member)
        return None

    @staticmethod
    def _colour(held: Held, name: str, called: bool) -> Value:
        """``Color Color``: a member named as its type may stand for either."""
        t = held.type
        if called or t is None or t[0] not in ("c", "x"):
            return held
        last = str(t[1]).rpartition("|")[2].rpartition(".")[2].partition("`")[0]
        return Either(t) if last == name else held

    def _read_member(self, expr: Any, env: Env, _wanted: Type) -> Value:
        value = self._selected(expr, env)
        return value.type if isinstance(value, Held) else value

    def _selected(self, expr: Any, env: Env, *, called: bool = False) -> Value:
        receiver = self.read(expr[1], env)
        targs = self._targs(expr[3], env)
        return self.member_value(receiver, expr[2], targs, env, called=called)

    def member_value(
        self, receiver: Value, name: str, targs: tuple[Type, ...], env: Env, *, called: bool = False
    ) -> Value:
        """What ``receiver.name`` is."""
        if isinstance(receiver, Namespace):
            return self.lang.within(receiver.path, name, targs, env.at, self.index)
        #: Whether static members are what is asked for; None for either kind.
        static: bool | None = None if isinstance(receiver, Either) else False
        if isinstance(receiver, TypeName):
            static, t = True, receiver.type
        else:
            t = self.lang.receiver(value_type(receiver), name)
        if t is None:
            return None
        if t[0] == "t":
            return self._element_named(t, name)
        hits, unseen = self.index.members(t, name)
        found = self._found(hits, t, name, targs, static, unseen, called)
        if found is not None:
            return found
        if static:
            return Group(name, (), receiver, targs, unseen) if called else None
        if name == "Invoke" and self.index.function_type(t) is not None:
            return Held(t, None)
        # A property of a base nobody could read, likelier than a method named as a value.
        return None if unseen and not called else Group(name, (), t, targs, unseen)

    def _found(
        self,
        hits: tuple[Hit, ...],
        t: Type,
        name: str,
        targs: tuple[Type, ...],
        static: bool | None,
        unseen: bool,
        called: bool,
    ) -> Value:
        """The declared member *name* of *t*: a value, functions or a nested type."""
        held = self._held(hits, name, called)
        if held is not None:
            of = held.member.static if held.member is not None else None
            return held if static is None or of in (None, static) else None
        functions = tuple(h for h in hits if h.member.is_function)
        if functions:
            kept = tuple(
                h for h in functions if static is None or h.member.static in (None, static)
            )
            if not kept:
                holder = TypeName(t) if static else t
                return Group(name, (), holder, targs, unseen, functions)
            return Group(name, kept, t, targs, unseen)
        nested = self.index.nested(t, name, len(targs)) if static is not False else None
        if nested is None:
            return None
        info, outer = nested
        return TypeName(("c", info.key, outer + targs))

    @staticmethod
    def _element_named(t: tuple[Any, ...], name: str) -> Type:
        _, elems, names = t
        if names and name in names:
            found: Type = elems[names.index(name)]
            return found
        number = name.removeprefix("Item")
        if number.isdigit() and 0 < int(number) <= len(elems):
            numbered: Type = elems[int(number) - 1]
            return numbered
        return None

    def _read_index(self, expr: Any, env: Env, _wanted: Type) -> Value:
        t = self.lang.receiver(self.value(expr[1], env), "")
        args = self._arguments(expr[2], env)
        if t is None:
            return None
        if t[0] == "a":
            return t[1]
        hits = self.index.members(t, "this[]").hits
        choice = self._overloads.choose(hits, args, ()) if hits else None
        return choice.ret if choice is not None else None

    # -- Calls -------------------------------------------------------------

    def _arguments(self, written: Iterable[Any], env: Env) -> list[Argument]:
        return [
            Argument(label, self._argument(expr, env), _integer(expr))
            for label, _mode, expr in written
        ]

    def _argument(self, expr: Expr, env: Env) -> Value:
        """An argument's value, or the argument itself where the parameter types it."""
        if expr is not None and _is_open(expr):
            return Deferred(expr, env)
        value = self.read(expr, env)
        if isinstance(value, Either):
            return value.type
        return None if isinstance(value, (TypeName, Namespace)) else value

    def _settle(self, args: Iterable[Argument], wanted: Iterable[Type]) -> None:
        """Read the arguments left open, now that what each goes to is known."""
        for arg, t in zip(args, wanted, strict=False):
            if isinstance(arg.value, Deferred):
                self._read_open(arg.value, t)

    def _read_open(self, value: Deferred, wanted: Type) -> None:
        if value.expr[0] == "lambda":
            function = self.index.function_type(wanted)
            inputs, returns = (function[1], function[2]) if function is not None else ((), None)
            self.lambda_result(value, inputs, returns)
        else:
            self.given(value.expr, value.env, wanted)

    def _read_outvar(self, expr: Any, env: Env, wanted: Type) -> Value:
        t = self.index.resolve(expr[2], env.at) or wanted
        env.names[expr[1]] = t
        return t

    def _choose(
        self, hits: Iterable[Hit], args: list[Argument], group: Group, receiver: Type = None
    ) -> Choice | None:
        """:meth:`Overloads.choose`, its readings of lambdas kept off the record."""
        recording, self._recording = self._recording, False
        try:
            return self._overloads.choose(
                tuple(hits), args, group.targs, receiver, extension=receiver is not None
            )
        finally:
            self._recording = recording

    def _read_call(self, expr: Any, env: Env, _wanted: Type) -> Value:
        _, callee, written = expr
        form = callee[0] if callee is not None else None
        site = callee[-1] if form in ("name", "member") else None
        if form == "name":
            target = self._named(callee, env, called=True)
        elif form == "member":
            target = self._selected(callee, env, called=True)
        else:
            target = self.read(callee, env)
        if isinstance(target, Group):
            return self._call_group(target, site, written, env)
        held = target if isinstance(target, Held) else Held(value_type(target), None)
        function = self.index.function_type(held.type)
        args = self._arguments(written, env)
        if function is not None:
            self._settle(args, function[1])
            if held.member is not None:
                self._answer_members(site, (held.member,))
            else:
                self.answer(site, OUTSIDE)
            returned: Type = function[2]
            return returned
        if held.member is not None:
            # Its type is not read, but whatever it holds is what runs.
            self._answer_members(site, (held.member,))
            return self._unread_call(args)
        return self._call_unknown(callee, args)

    def _call_unknown(self, callee: Expr, args: list[Argument]) -> Value:
        """A call of something whose declaration was not found."""
        if callee is None or callee[0] not in ("name", "member"):
            return self._unread_call(args)
        by_member = callee[0] == "member"
        universal = by_member and self.lang.is_universal(callee[2])
        unknown = Answer(unknown="receiver" if by_member else "name")
        self.answer(callee[-1], OUTSIDE if universal else unknown)
        return self._unread_call(args)

    def _call_group(self, group: Group, site: int | None, written: Any, env: Env) -> Value:
        args = self._arguments(written, env)
        choice = self._choose(group.hits, args, group) if group.hits else None
        if choice is None:
            choice, certain = self._choose_extension(group, args, env)
            if choice is not None and not certain:
                doubtful = (*(Hit(m, {}, 0) for m in choice.members), *group.doubtful)
                self.answer(site, _open("member", doubtful))
                return self._unread_call(args)
        if choice is not None:
            self._settle(args, choice.wanted)
            self._answer_members(site, choice.members)
            ret: Type = choice.ret
            return ret
        if not group.hits and group.unseen:
            universal = self.lang.is_universal(group.name)
            self.answer(site, OUTSIDE if universal else _open("member", group.doubtful))
            return self._unread_call(args)
        self._settle(args, (None,) * len(args))
        symbols = tuple(h.member.decl.symbol_id for h in group.hits if not h.member.library)
        if symbols and not group.unseen and len(symbols) == len(group.hits):
            self._answer_symbols(site, symbols)
        else:
            self.answer(site, _open("member", group.hits or group.doubtful))
        return None

    def _choose_extension(
        self, group: Group, args: list[Argument], env: Env
    ) -> tuple[Choice | None, bool]:
        """The extension the call may run, and whether nothing else can be meant: a type
        nobody read may have a member of the name itself."""
        holder = group.receiver
        receiver = holder.type if isinstance(holder, TypeName) else value_type(holder)
        if receiver is None or self.lang.is_universal(group.name, len(args)):
            return None, True
        extensions = self.index.extensions(group.name, env.at)
        # Only a member written for the type itself is called on its name.
        on_type = isinstance(holder, TypeName)
        hits = [Hit(m, {}, 0) for m in extensions if m.extends_type == on_type]
        if not hits:
            return None, True
        if not self.lang.may_have(receiver, group.name, len(args), self.index, static=on_type):
            return self._choose(hits, args, group, receiver), True
        own = [h for h in hits if self._is_written_for(h.member, receiver)]
        choice = self._choose(own, args, group, receiver) if own else None
        if choice is not None:
            return choice, True
        return self._choose(hits, args, group, receiver), False

    def _is_written_for(self, member: MemberInfo, t: tuple[Any, ...]) -> bool:
        """Whether the extension *member* is written for *t* itself, or for the type nobody
        read that it derives from."""
        first = self.index.signature(member).params[0]
        written = self.index.bounds(first) if first is not None and first[0] == "v" else (first,)
        near = self.index.bounds(t) if t[0] == "v" else (t,)
        unread = (a.type for a in self.index.ancestors(t).chain if a.type and a.type[0] == "x")
        return any(
            w is not None
            and n is not None
            and w[0] == n[0]
            and w[0] in ("c", "x")
            and same_name(w, n)
            for n in (*near, *unread)
            for w in written
        )

    def _unread_call(self, args: list[Argument]) -> Value:
        """A call of something nobody read: what it gives is not known."""
        self._settle(args, (None,) * len(args))
        return None

    # -- Construction ------------------------------------------------------

    def _read_new(self, expr: Any, env: Env, wanted: Type) -> Value:
        _, written, args, fields, site = expr
        t = self.index.resolve(written, env.at) if written is not None else wanted
        self.construct(t, args, env, site)
        if fields is not None:
            self.read(fields, env, t)
        return t

    def _read_construct(self, expr: Any, env: Env, _wanted: Type) -> Value:
        _, which, args, site = expr
        owner = env.at.owner
        own = owner.instance if owner is not None else None
        self.construct(own if which == "this" else self._base_class(env), args, env, site)
        return None

    def construct(self, t: Type, written: Any, env: Env, site: int | None) -> None:
        info = self.index.info(t)
        args = self._arguments(written, env)
        if info is None or t is None:
            self._settle(args, (None,) * len(args))
            outside = t is not None and t[0] == "x"
            return self.answer(site, OUTSIDE if outside else Answer(unknown="name"))
        if self.lang.callable_member(info) is not None:
            self._settle(args, (t,) * len(args))
            if info.library:
                return self.answer(site, OUTSIDE)
            return self._answer_symbols(site, (info.symbol_id,))
        self.index.log.ask(("member", info.key, ".ctor"))
        fixed = info.bindings(t)
        hits = tuple(Hit(m, fixed, 0) for m in info.members.get(".ctor", ()))
        choice = self._choose(hits, args, Group(".ctor", hits)) if hits else None
        self._settle(args, choice.wanted if choice is not None else (None,) * len(args))
        if info.library:
            self.answer(site, OUTSIDE)
        elif choice is not None:
            self._answer_members(site, choice.members)
        elif not written or not hits:
            # No constructor is written for it: the type stands for the one it has.
            self._answer_symbols(site, (info.symbol_id,))
        else:
            self._answer_symbols(site, (h.member.decl.symbol_id for h in hits))

    # -- Lambdas -----------------------------------------------------------

    def _read_lambda(self, expr: Any, env: Env, wanted: Type) -> Value:
        value = Deferred(expr, env)
        self._read_open(value, wanted)
        if wanted is None:
            return value
        takes_any = wanted[0] in ("v", "x") or wanted == self.lang.root
        if takes_any or self.index.function_type(wanted) is not None:
            return wanted
        # Not what its place asks for, which rules out an overload that asks for it.
        return ("f", (None,) * len(expr[1] or ()), None, False, None)

    def lambda_result(
        self, lambda_: Deferred, params: tuple[Value, ...], returns: Type
    ) -> tuple[Type, bool]:
        """What the body gives with parameters of these types, and whether any value."""
        _, names, body, block, waits, ends = lambda_.expr
        env = lambda_.env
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

    # -- Statements --------------------------------------------------------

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
        for hit in self.index.members(t, "Deconstruct").hits:
            params = self.index.signature(hit.member).params
            if len(params) == count:
                return tuple(substitute(p, hit.bindings) for p in params)
        info = self.index.info(t)
        for made in info.members.get(".ctor", ()) if info is not None else ():
            params = self.index.signature(made).params
            positional = info is not None and info.kind == "record" and "primary" in made.decl.mods
            if positional and info is not None and len(params) == count:
                return tuple(substitute(p, info.bindings(t)) for p in params)
        return None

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

    # -- Patterns ----------------------------------------------------------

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


def _open(unknown: str, between: Iterable[Hit]) -> Answer:
    """No answer, with the repo's symbols it could have been."""
    symbols = (h.member.decl.symbol_id for h in between if not h.member.library)
    return Answer(unknown=unknown, candidates=tuple(dict.fromkeys(s for s in symbols if s)))


def _integer(expr: Expr) -> int | None:
    """The integer *expr* writes out."""
    return expr[2] if expr is not None and expr[0] == "lit" and len(expr) > 2 else None


def _is_open(expr: tuple[Any, ...]) -> bool:
    """Whether the type of *expr* comes from the parameter it goes to."""
    form = expr[0]
    if form in _OPEN_FORMS or (form == "new" and expr[1] is None):
        return True
    if form == "outvar":
        return expr[2] is None
    if form == "choice":
        return any(arm is not None and _is_open(arm) for arm in expr[2])
    if form == "binary":
        return expr[1] == "??" and expr[3] is not None and _is_open(expr[3])
    if form == "switch":
        return any(arm is not None and _is_open(arm) for _, _, arm in expr[2])
    return False
