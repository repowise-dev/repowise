"""What a Kotlin name or call reaches: the implicit receivers, then the file's scopes.

Each scope is one :class:`Scoped` level, the nearest first. The first level with a
function that takes the arguments answers a call, whatever stands behind it.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from functools import cached_property
from typing import TYPE_CHECKING, Any, NamedTuple

from ...evaluate import OUTSIDE, Answer, Evaluator
from ...facts import REST, Expr, Member, Param
from ...frontend import Place
from ...index import Index, MemberInfo, TypeInfo
from ...types import Type, erase, is_open, substitute
from ...values import Deferred, Group, Hit, Namespace, TypeName, Value
from ...walk import Env
from .choosing import Chooser, Fit, Given, Target
from .known import LIST
from .names import Level, applied, companions, is_neighbour, nested

if TYPE_CHECKING:
    from .frontend import Kotlin

#: The argument forms that a parameter types.
_OPEN = frozenset({"lambda", "ref"})


class Held(NamedTuple):
    """A value a call may run: its type, and the property that holds it."""

    type: Type
    symbol: str | None = None


class Scoped(NamedTuple):
    """What a called name means in one scope."""

    targets: Sequence[Target] = ()
    #: What properties of the name hold, whose ``invoke`` the call runs.
    values: Sequence[Held] = ()
    #: An interface a lambda is made into (``Runnable { }``).
    sam: TypeInfo | None = None
    #: The full name of something outside the repo that the file imports.
    outside: str | None = None


class Caller(Evaluator):
    def __init__(self, index: Index, member: MemberInfo, lang: Kotlin) -> None:
        super().__init__(index, member)
        self.kt = lang
        self.path = member.place.path
        #: The members of the classes inside this body that write no type, by id: where
        #: they stand and what they hold.
        self.inside: dict[str, tuple[Env, Expr]] = {}
        self._inferred: dict[str, Type] = {}

    @cached_property
    def chooser(self) -> Chooser:
        return Chooser(self.relations, self.kt)

    def open_type(self, value: Deferred, wanted: Type) -> Type:
        """The type of a lambda or a reference where a *wanted* is asked for."""
        raise NotImplementedError

    # -- What members hold -------------------------------------------------

    def returned(self, member: MemberInfo) -> Type:
        held = self.inside.get(member.id)
        if held is None:
            return self.kt.returned(member, self.index)
        if member.id not in self._inferred:
            # One that needs itself is not known.
            self._inferred[member.id] = None
            recording, self._recording = self._recording, False
            try:
                self._inferred[member.id] = self.value_held(held[1], held[0])
            finally:
                self._recording = recording
        return self._inferred[member.id]

    def value_held(self, value: Expr, env: Env) -> Type:
        """The type of what stands behind a ``=`` or a ``by``."""
        if value is not None and value[0] == "return":
            value = value[1]
        return self.value(value, env)

    def held(self, hit: Hit) -> Type:
        return substitute(self.returned(hit.member), hit.bindings)

    def instance(self, value: TypeName) -> Type:
        """The object the name of a type stands for as a value: itself or its companion."""
        info = self.index.info(value.type)
        if info is None:
            return None
        if info.kind in ("object", "companion"):
            return value.type
        for companion in companions(info):
            return self.index.instance(companion)
        return None

    def type_of(self, value: Value) -> Type:
        if isinstance(value, TypeName):
            return self.instance(value)
        return value if isinstance(value, tuple) else None

    def is_visible(self, member: MemberInfo, at: Place) -> bool:
        """Whether a private *member* is one of a class around *at*."""
        if "private" not in member.decl.mods or member.owner is None:
            return True
        if member.owner.kind == "package":
            return member.place.path == at.path
        around = at.owner
        while around is not None:
            if around is member.owner:
                return True
            around = around.outer
        # A companion's private members are its class's too.
        outer = member.owner.outer if member.owner.kind == "companion" else None
        around = at.owner
        while around is not None and outer is not None:
            if around is outer:
                return True
            around = around.outer
        return False

    def statics(self, t: Any, name: str) -> tuple[list[Hit], list[TypeInfo]]:
        """What the class of *t* gives without an instance as *name*: its members and the
        types inside it, its companion's and those of the classes above it."""
        hits: list[Hit] = []
        types: list[TypeInfo] = []
        for _, info, _ in self.index.ancestors(("c", *t[1:])).chain:
            if info is None:
                continue
            hits += [Hit(m, {}, 0) for m in self.index.own(info, name) if m.static is not False]
            if not types:
                self.index.log.ask(("type", name))
                types = nested(info, name)
            for companion in companions(info):
                hits += self.index.members(self.index.instance(companion), name).hits
        return hits, types

    # -- The scopes of a call ----------------------------------------------

    def free(self, name: str, env: Env) -> Iterator[Scoped]:
        """What a call of *name* without a receiver may run."""
        receivers = env.at.receivers
        values = [r for r in receivers if r is not None and r[0] != "o"]
        extending: list[list[Hit]] = []
        for r in filter(None, receivers):
            hits, types = self._within(r, name)
            extending.append([h for h in hits if h.member.decl.receiver is not None])
            yield self._scoped(hits, env)
            for info in types:
                yield from self.constructed(info, env)
        # Any extension may be written for a receiver nobody could type.
        untyped = [None] * (None in receivers)
        for hits in filter(None, extending):
            yield from (self._extending(hits, r, env) for r in values + untyped)
        levels = self.kt.names.levels(name, env.at, self.index)
        # What a receiver in scope is given comes before a function without one.
        for r in values:
            for level in levels:
                yield self._extending([Hit(m, {}, 0) for m in level.members], r, env)
        for level in levels:
            for r in untyped:
                yield self._extending([Hit(m, {}, 0) for m in level.members], r, env)
            yield from self._made(level, env)

    def _within(self, r: Any, name: str) -> tuple[Sequence[Hit], Sequence[TypeInfo]]:
        """The members and the types that the receiver *r* has as *name*."""
        return self.statics(r, name) if r[0] == "o" else (self.index.members(r, name).hits, ())

    def _made(self, level: Level, env: Env) -> Iterator[Scoped]:
        """The functions without a receiver and the constructors of one *level*."""
        scoped = self._scoped([Hit(m, {}, 0) for m in level.members], env)
        if level.unread:
            scoped = scoped._replace(values=(*scoped.values, Held(None)))
        further: list[Scoped] = []
        targets = list(scoped.targets)
        for info in level.types:
            first, *rest = [*self.constructed(info, env), Scoped()]
            targets += first.targets
            further += [first._replace(targets=()), *rest]
        yield Scoped(targets, scoped.values, outside=level.outside)
        yield from further

    def on(self, t: Type, name: str, env: Env) -> Iterator[Scoped]:
        """What ``x.name(...)`` may run on a *t*."""
        yield self._scoped(self.index.members(t, name).hits, env)
        found, local = env.find(name)
        if found and isinstance(local, Group):
            yield self._extending(local.hits, t, env)
        elif found and _extends(self.type_of(local)):
            yield Scoped(values=(Held(self.type_of(local)),))
        yield from self._in_scope_on(t, name, env)
        for level in self.kt.names.levels(name, env.at, self.index):
            scoped = self._extending([Hit(m, {}, 0) for m in level.members], t, env)
            unread = (Held(None),) if level.unread else ()
            yield scoped._replace(values=unread, outside=level.outside)

    def _in_scope_on(self, t: Type, name: str, env: Env) -> Iterator[Scoped]:
        """What the receivers in scope declare as extensions *name* of a *t*."""
        receivers = [r for r in env.at.receivers if r is not None]
        for r in receivers:
            if r[0] == "o":
                yield self._extending(self.statics(r, name)[0], t, env)
        for r in receivers:
            if r[0] == "o":
                continue
            hits = self.index.members(r, name).hits
            held = [self._value_of(h) for h in hits if h.member.is_value]
            yield self._extending(hits, t, env)._replace(
                values=[v for v in held if _extends(v.type)]
            )

    def _scoped(self, hits: Iterable[Hit], env: Env) -> Scoped:
        """The functions of *hits* that extend nothing, and what its properties hold."""
        targets, values = [], []
        for hit in hits:
            member = hit.member
            if member.decl.receiver is not None or not self.is_visible(member, env.at):
                continue
            if member.is_function:
                targets.append(Target(hit))
            elif member.is_value and not targets:
                values.append(self._value_of(hit))
        return Scoped(targets, values)

    def _value_of(self, hit: Hit) -> Held:
        return Held(self.held(hit), hit.member.decl.symbol_id)

    def _extending(self, hits: Iterable[Hit], receiver: Type, env: Env) -> Scoped:
        return Scoped(
            [
                Target(hit, receiver, extends=True)
                for hit in hits
                if hit.member.decl.receiver is not None
                and hit.member.is_function
                and self.is_visible(hit.member, env.at)
            ]
        )

    def constructed(self, info: TypeInfo, env: Env) -> Iterator[Scoped]:
        """What a call of the name of *info* runs."""
        if info.kind == "typealias":
            t = self.kt.names.expanded(info, (), self.index)
            target = self.index.info(t)
            if target is None:
                if t is not None and t[0] == "x":
                    yield Scoped(outside=t[1])
                return
            info = target
        self.index.log.ask(info.asked)
        if info.kind in ("object", "companion"):
            yield self._invoking(self.index.instance(info), env)
            return
        if info.kind == "interface":
            yield Scoped(sam=info)
        else:
            made = self.kt.constructors(info, self.index) or (self._implied(info),)
            yield Scoped(
                [Target(Hit(m, {}, 0), made=info) for m in made if self.is_visible(m, env.at)]
            )
        for companion in companions(info):
            yield self._invoking(self.index.instance(companion), env)

    def _invoking(self, t: Type, env: Env) -> Scoped:
        """The members of *t* that a call of a value of it runs."""
        return _operators(self._scoped(self.index.members(t, "invoke").hits, env))

    def _implied(self, info: TypeInfo) -> MemberInfo:
        """The constructor of a class that nobody read one of."""
        path, line, _ = info.fragments[0]
        written = Member(
            ".ctor",
            "constructor",
            (Param("arguments", None, REST),),
            symbol_id=info.symbol_id,
        )
        place = Place(path, line, info.space, info)
        return self.index.member_at(f"{info.key}::.ctor", written, info, place, info.home)

    # -- Calls -------------------------------------------------------------

    def arguments_of(self, written: Iterable[Any], env: Env) -> list[Given]:
        given = []
        for label, mode, expr in written:
            if expr is not None and expr[0] in _OPEN:
                given.append(Given(label, mode, None, Deferred(expr, env)))
                continue
            literal = expr is not None and expr[0] == "lit" and len(expr) > 2
            given.append(Given(label, mode, self.value(expr, env), None, literal))
        return given

    def run(
        self,
        scopes: Iterable[Scoped],
        site: int | None,
        args: list[Given],
        targs: tuple[Type, ...],
        env: Env,
        wanted: Type = None,
        *,
        strict: bool = False,
    ) -> tuple[bool, Type]:
        """Answers the call with the first of *scopes* that takes *args*: whether one
        did, and what it gives. *strict*: something nobody read may have the name too, so
        a lone function or value that does not take them is not what is meant."""
        misfits: dict[str | None, Target] = {}
        #: Those of them that at least take this many arguments, by these names.
        near: list[Target] = []
        #: Values a call can run, but not with these arguments.
        refused: list[Held] = []
        #: Whether a value of the name has a type nobody could say.
        unread = False
        scopes = iter(scopes)
        for scope in scopes:
            if scope.targets:
                self.spend(len(scope.targets))
                fits = self.chooser.fitting(scope.targets, args, targs)
                if fits:
                    best = self.chooser.best(fits, args, self.path)
                    farther = self._farther(best, scopes, args, targs)
                    return True, self._settled(best, site, args, env, wanted, farther)
                own = [t for t in scope.targets if not (t.member.library or t.extends)]
                misfits.update((t.symbol, t) for t in own)
                near += self.chooser.countable(own, args)
            unread = unread or any(value.type is None for value in scope.values)
            done, given = self._run_other(scope, site, args, env, wanted)
            if done:
                return True, given
            refused += filter(self._is_called, scope.values)
        if unread:
            return self.invoked(None, site, args, env)
        if strict or not (misfits or refused):
            return False, None
        if misfits:
            return True, self._misfit(misfits, [] if refused else near, site, args)
        return True, self._refused(list(dict.fromkeys(refused)), site, args, env, wanted)

    def _farther(
        self, best: list[Fit], scopes: Iterable[Scoped], args: list[Given], targs: tuple[Type, ...]
    ) -> list[Fit]:
        """The library's functions in *scopes* that may be meant instead of *best*, which
        take the arguments only as far as anybody read them."""
        if not any(self.chooser.leans(fit, args) for fit in best):
            return []
        library = [t for s in scopes for t in s.targets if t.member.library]
        return self.chooser.fitting(library, args, targs)

    def _open_between(self, fits: Iterable[Fit], site: int | None, args: list[Given]) -> Type:
        self.settle(args)
        symbols = dict.fromkeys(f.target.symbol for f in fits if f.target.symbol is not None)
        self.answer(site, Answer(unknown="overload", candidates=tuple(symbols)))
        return None

    def _is_called(self, value: Held) -> bool:
        return self.index.function_type(value.type) is not None

    def _run_other(
        self, scope: Scoped, site: int | None, args: list[Given], env: Env, wanted: Type
    ) -> tuple[bool, Type]:
        """Answers the call with what *scope* holds besides functions."""
        for value in scope.values:
            if value.type is not None:
                done, given = self.invoked(
                    value.type, site, args, env, wanted, value.symbol, exact=True
                )
                if done:
                    return True, given
        if scope.sam is not None and (made := self._sam(scope.sam, site, args)) is not None:
            return True, made
        if scope.outside is None:
            return False, None
        self.answer(site, OUTSIDE)
        self.settle(args)
        is_type = scope.outside.rpartition(".")[2][:1].isupper()
        return True, ("x", scope.outside, ()) if is_type else None

    def _refused(
        self, held: list[Held], site: int | None, args: list[Given], env: Env, wanted: Type
    ) -> Type:
        """Answers a call that none of the values *held* takes, as :meth:`_misfit` does."""
        only = held[0]
        function = only.type is not None and only.type[0] == "f"
        if len(held) == 1 and not (function and not self.chooser.counts(only.type, args)):
            # Nothing else has the name, so an argument was read wrong.
            return self.invoked(only.type, site, args, env, wanted, only.symbol)[1]
        self.settle(args)
        symbols = tuple(value.symbol for value in held if value.symbol is not None)
        self.answer(site, Answer(unknown="overload", candidates=symbols))
        return None

    def _misfit(
        self,
        misfits: dict[str | None, Target],
        near: list[Target],
        site: int | None,
        args: list[Given],
    ) -> Type:
        """Answers a call that no function of the name takes: *misfits*, by their symbols."""
        self.settle(args)
        symbols = tuple(s for s in misfits if s is not None)
        if len(misfits) == 1 and symbols and near:
            # Nothing else has the name, so an argument was read wrong.
            self.answer(site, Answer(symbols))
            only = near[0]
            if only.made is not None:
                return applied(only.made, (), self.index)
            return erase(self.returned(only.member), only.member.id)
        self.answer(site, Answer(unknown="overload", candidates=symbols))
        return None

    def invoked(
        self,
        t: Type,
        site: int | None,
        args: list[Given],
        env: Env,
        wanted: Type = None,
        symbol: str | None = None,
        *,
        exact: bool = False,
    ) -> tuple[bool, Type]:
        """A call of a value of the type *t*, which runs its ``invoke``. That of a
        function is no declaration, so the call reaches the property *symbol* holding it.
        *exact*: something else may have the name, so the arguments have to fit."""
        if t is None:
            self.settle(args)
            self.answer(site, Answer(unknown="value"))
            return True, None
        if t[0] == "f":
            if exact and not self.chooser.takes(t, args):
                return False, None
            # Called like an extension it leaves the receiver out.
            params = (t[1] or ())[max(len(t[1] or ()) - len(args), 0) if t[3] else 0 :]
            for i, arg in enumerate(args):
                if arg.open is not None:
                    self.open_type(arg.open, params[i] if i < len(params) else None)
            self.answer(site, Answer((symbol,)) if symbol is not None else OUTSIDE)
            return True, t[2]
        if t[0] == "x":
            self.settle(args)
            self.answer(site, OUTSIDE)
            return True, None
        scopes = [_operators(scope) for scope in self.on(t, "invoke", env)]
        if not any(scope.targets for scope in scopes):
            return False, None
        return self.run(scopes, site, args, (), env, wanted, strict=exact)

    def _sam(self, info: TypeInfo, site: int | None, args: list[Given]) -> Type:
        """``Runnable { }``: the interface stands for what a lambda is made into."""
        if len(args) != 1 or (args[0].open is None and not is_function(args[0].type)):
            return None
        t = applied(info, (), self.index)
        self.settle(args, (t,))
        self._answer_symbols(site, (info.symbol_id,)) if not info.library else self.answer(
            site, OUTSIDE
        )
        return t

    def settle(self, args: Sequence[Given], wanted: Sequence[Type] = ()) -> None:
        """Read the arguments left open where no function says what they go to."""
        for i, arg in enumerate(args):
            if arg.open is not None:
                self.open_type(arg.open, wanted[i] if i < len(wanted) else None)

    def _settled(
        self,
        best: list[Fit],
        site: int | None,
        args: list[Given],
        env: Env,
        wanted: Type,
        farther: Sequence[Fit] = (),
    ) -> Type:
        """Answers the call with *best*. *farther*: others that may be meant as well."""
        if farther:
            return self._open_between([*best, *farther], site, args)
        symbols = {fit.target.symbol for fit in best}
        if len(best) > 1:
            self._answer_members(site, (fit.target.member for fit in best))
            shared = [fit.wanted for fit in best]
            agreed = [
                w[0] if all(x == w[0] for x in w) else None for w in zip(*shared, strict=True)
            ]
            if len(symbols) > 1:
                self.settle(args, agreed)
                given = [self._given_by(fit) for fit in best]
                return given[0] if all(g == given[0] for g in given) else None
            best = best[:1]
        fit = best[0]
        self._answer_members(site, (fit.target.member,))
        own = fit.target.owner
        for i, arg in enumerate(args):
            if arg.open is None:
                continue
            asked = substitute(fit.wanted[i], fit.bound)
            made = self.open_type(arg.open, erase(asked, own))
            self.relations.unify(fit.wanted[i], made, own, fit.bound)
        given = self._given_by(fit)
        if wanted is not None and is_open(given):
            return self._completed(fit, wanted, given)
        return given

    def _given_by(self, fit: Fit) -> Type:
        target = fit.target
        if target.made is not None:
            params = self.index.parameters(target.made)
            return ("c", target.made.key, tuple(fit.bound.get(p) for p in params))
        t = substitute(self.returned(target.member), target.hit.bindings)
        return erase(substitute(t, fit.bound), target.member.id)

    def _completed(self, fit: Fit, wanted: Type, given: Type) -> Type:
        """What the call gives where only its place says a type argument (``emptyList()``)."""
        if fit.target.made is not None:
            params = self.index.parameters(fit.target.made)
            written: Type = ("c", fit.target.made.key, params)
        else:
            written = self.returned(fit.target.member)
        said: dict[Any, Type] = {}
        self.relations.unify(written, wanted, fit.target.owner, said)
        missing = {p: t for p, t in said.items() if fit.bound.get(p) is None}
        if not missing:
            return given
        fit.bound.update(missing)
        return self._given_by(fit)

    # -- Names -------------------------------------------------------------

    def found_name(self, name: str, env: Env) -> Value:
        """What a free *name* that is no variable is."""
        values = []
        for r in env.at.receivers:
            if r is None:
                continue
            if r[0] == "o":
                value = self.static_value(r, name)
                if value is not None:
                    return value
                continue
            values.append(r)
            for hit in self.index.members(r, name).hits:
                if hit.member.is_value and hit.member.decl.receiver is None:
                    return self.held(hit)
        for level in self.kt.names.levels(name, env.at, self.index):
            found, value = self._at_level(level, name, values)
            if found:
                return value
        if self.kt.names.is_package(name, self.index):
            return Namespace(name)
        if name[:1].isupper():
            t = self.kt.names.type(name, (), env.at, self.index)
            return TypeName(t) if t is not None else None
        return None

    def _at_level(self, level: Any, name: str, receivers: list[Type]) -> tuple[bool, Value]:
        """Whether *level* has a value or type of the *name*, and what it is."""
        for member in level.members:
            if member.is_value and member.decl.receiver is None:
                return True, self.returned(member)
        if level.types:
            return True, self._type_name(level.types)
        for r in receivers:
            t = self._extension_value([Hit(m, {}, 0) for m in level.members], r)
            if t is not None:
                return True, t
        if level.outside is None:
            return level.unread, None
        return True, TypeName(("x", level.outside, ())) if name[:1].isupper() else None

    def _type_name(self, types: Sequence[TypeInfo]) -> Value:
        if len(types) != 1:
            return None
        t = self.kt.names.expanded(types[0], (), self.index)
        return TypeName(t) if t is not None else None

    def static_value(self, t: Any, name: str) -> Value:
        """``Outer.name`` read as a value: an entry, a type inside, a companion's property."""
        hits, types = self.statics(t, name)
        for hit in hits:
            if hit.member.is_value and hit.member.decl.receiver is None:
                return self.held(hit)
        return self._type_name(types) if types else self._of_enum(t, name)

    def _of_enum(self, t: Any, name: str) -> Type:
        """What every ``enum class`` has without writing it."""
        info = self.index.types.get(t[1])
        if info is None or info.kind != "enum":
            return None
        return ("c", LIST, (("c", *t[1:]),)) if name == "entries" else None

    def _extension_value(self, hits: Iterable[Hit], receiver: Type) -> Type:
        """The type of the extension property among *hits* that is written for *receiver*."""
        for hit in hits:
            member = hit.member
            if not member.is_value or member.decl.receiver is None:
                continue
            first = substitute(self.index.signature(member).params[0], hit.bindings)
            bound: dict[Any, Type] = {}
            self.relations.unify(first, receiver, member.id, bound)
            if self.relations.converts(receiver, substitute(first, bound)) is None:
                continue
            return erase(substitute(self.held(hit), bound), member.id)
        return None

    def value_on(self, t: Type, name: str, env: Env) -> Type:
        """The type of the property *name* of a *t*."""
        if t is None:
            return None
        for hit in self.index.members(t, name).hits:
            if hit.member.is_value and hit.member.decl.receiver is None:
                return self.held(hit)
        for r in env.at.receivers:
            if r is not None and r[0] != "o":
                found = self._extension_value(self.index.members(r, name).hits, t)
                if found is not None:
                    return found
        for level in self.kt.names.levels(name, env.at, self.index):
            found = self._extension_value([Hit(m, {}, 0) for m in level.members], t)
            if found is not None:
                return found
        return None

    def operator(self, t: Type, name: str, args: Sequence[Type], env: Env) -> Type:
        """What an operator the language calls by itself gives, off the record."""
        if t is None or t[0] == "x":
            return None
        recording, self._recording = self._recording, False
        try:
            given = [Given(None, None, a) for a in args]
            return self.run(self.on(t, name, env), None, given, (), env)[1]
        finally:
            self._recording = recording


#: What marks a function that an operator may run. An override does not repeat it.
_OPERATOR = frozenset({"operator", "override"})


def _operators(scope: Scoped) -> Scoped:
    """Without the functions that are no operators. Any Java function may be one."""
    return scope._replace(
        targets=[
            t
            for t in scope.targets
            if t.member.library
            or not _OPERATOR.isdisjoint(t.member.decl.mods)
            or (t.member.owner is not None and is_neighbour(t.member.owner))
        ]
    )


def _extends(t: Type) -> bool:
    """Whether *t* is a function type with a receiver, whose values go as extensions."""
    return t is not None and t[0] == "f" and bool(t[3])


def is_function(t: Type) -> bool:
    return t is None or t[0] == "f"
