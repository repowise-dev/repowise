"""What a Swift name or call reaches.

A call is tried on one :class:`Level` after the other, the nearest scope first: local
functions, the members of the types around, then what the module and its imports declare.
The first level with a function that takes the arguments answers it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import replace
from functools import cached_property
from typing import TYPE_CHECKING, Any, NamedTuple, TypeVar

from ....parser.flow.swift import BEHIND, EQUAL, INIT, LOCAL, SELF, TWICE, labels_of
from ....parser.flow.swift_body import TRAILING
from ...evaluate import OUTSIDE, Answer
from ...facts import Expr
from ...index import Index, MemberInfo, TypeInfo
from ...relate import FREE
from ...types import Type, substitute
from ...values import Deferred, Group, Hit, Namespace, TypeName, Value
from ...walk import Env, Walker
from .choosing import Chooser, Fit, Given, Overloads
from .known import (
    ABOVE,
    BUILDERS,
    GIVES,
    OF_APPLE,
    ONE_OF_ITSELF,
    PARTS,
    classes_above,
    is_optional,
    is_unsure,
    of_library,
    optional,
    stripped,
    unsure,
)
from .names import FAR, names_a_type
from .program import Program
from .relations import SwiftRelations, starts_with_dot

if TYPE_CHECKING:
    from .choosing import Param

__all__ = ["Caller", "Level", "Param"]

T = TypeVar("T")

#: The kinds of a member that a call runs.
_RUN = frozenset({"function", "case", "constructor"})
#: The functions of a scope, and the first variable or property.
_Part = tuple[Sequence[Hit], Hit | None]
#: What the place of an argument asks for that a function of Apple's takes: a type of theirs.
OF_THEIRS: Type = ("x", "?", ())


class Level(NamedTuple):
    """What a called name means in one scope."""

    hits: Sequence[Hit] = ()
    #: The value of a variable or property of that name, in a tuple of one.
    values: tuple[Type, ...] = ()
    #: The type of that name, which a call makes one of.
    type: Type = None


class Caller(Walker):
    def __init__(self, index: Index, member: MemberInfo, program: Program) -> None:
        super().__init__(index, member)
        self.program = program
        self.path = member.place.path
        #: Where the body stands: among the types it declares, if it declares any.
        marks = [m for m in member.decl.mods if m.startswith(LOCAL)]
        self.place = replace(member.place, space=marks[0]) if marks else member.place
        self.waits = False

    @cached_property
    def relations(self) -> SwiftRelations:  # type: ignore[override]
        rigid = {p[1] for p in self.member.place.params.values() if p is not None}
        owner = self.member.place.owner
        while owner is not None:
            rigid.add(owner.key)
            owner = owner.outer
        made = SwiftRelations(self.index, frozenset(rigid))
        made.program = self.program
        return made

    @cached_property
    def chooser(self) -> Chooser:
        return Chooser(self.relations, self.program, self)  # type: ignore[arg-type]

    # -- Members -----------------------------------------------------------

    def is_visible(self, member: MemberInfo) -> bool:
        return self.program.names.sees(self.path, member) is not None

    def members(self, t: Type, name: str) -> list[Hit]:
        """The members *name* a *t* has, those of its value where it may be missing."""
        if t is None:
            return []
        hits = self._once(
            ("sw seen", t, name),
            lambda: self._run_by(t, self._seen(self.index.members(t, name).hits)),
        )
        if not hits and is_optional(t):
            return self.members(t[2][0], name)
        return hits

    def with_member(self, t: Type, name: str) -> Type:
        """*t* as what it has to be to have the member *name*, where it may be optional."""
        if t is None or not is_unsure(t):
            return t
        missing = optional(t[1])
        its_own = self.index.members(missing, name).hits and not self.members(t[1], name)
        return missing if its_own else t[1]

    def _run_by(self, t: Any, hits: list[Hit]) -> list[Hit]:
        """*hits* on a *t*. What a protocol of the repo asks of a type of a library, that type
        has: such a function says what a call gives, but another one runs."""
        if t[0] != "x" and not self._is_library(t):
            return hits
        return [
            hit._replace(member=replace(hit.member, library=True)) if self._is_its_own(t, hit) else hit
            for hit in hits
        ]

    def _is_its_own(self, t: Any, hit: Hit) -> bool:
        owner, decl = hit.member.owner, hit.member.decl
        protocol = self.program.protocol_of(owner.key) if owner is not None else None
        if hit.member.library or protocol is None or protocol.library or not hit.member.is_function:
            return False
        if protocol is owner:
            return True
        # A body the protocol gives runs only where the type has none of its own.
        labels = labels_of(p.name for p in decl.params)
        above = classes_above(t[1]) if t[0] == "x" else ()
        return any(of in above and labels == own for of, own in OF_APPLE.get(decl.name, ()))

    def _once(self, key: tuple[Any, ...], make: Callable[[], list[T]]) -> list[T]:
        """What *make* gives, made once for all calls in the file: most names are called
        several times on the same type."""
        return self.index.answer_in(self.path, (*key, self.path), make, [])

    def of_kind(self, t: Type, name: str, kind: str) -> list[Hit]:
        """The members *name* of a *t* that are declared as a *kind*."""
        key = ("sw kind", t, name, kind)

        def made() -> list[Hit]:
            held = [h for h in self.members(t, name) if h.member.decl.kind == kind]
            return Overloads(held, (*key, self.path))

        return self._once(key, made)

    def _seen(self, hits: Iterable[Hit]) -> list[Hit]:
        return [h for h in hits if self.is_visible(h.member)]

    def reached(self, t: Type, name: str, static: bool) -> list[Level]:
        """The members *name* of a value, or of the type *t* itself where *static*."""
        key = ("sw reached", t, name, static)

        def made() -> list[_Part]:
            hits = self.members(t, name)
            held = [h for h in hits if _is_static(h) == static] or hits
            return self._parted(held, (*key, self.path))

        return self._levels(self._once(key, made))

    def held(self, hit: Hit) -> Type:
        """What the property *hit* holds."""
        t = self.program.returned(hit.member)
        return self.program.reduced(substitute(t, hit.bindings))

    def function_value(self, hit: Hit) -> Type:
        """The function *hit* as a value."""
        params = self.index.signature(hit.member).params
        given = tuple(self.program.reduced(substitute(p, hit.bindings)) for p in params)
        return ("f", given, self.held(hit), False, None)

    def has_static(self, t: Type, name: str, *, called: bool) -> bool | None:
        """Whether ``.name``, or a call of it, can stand for a *t*, None where nobody can
        tell."""
        if t is None or t[0] not in ("c", "v", "p", "i"):
            return None if t is None or t[0] == "x" else False
        if name == INIT:
            return True
        hits = self.index.members(t, name).hits
        for hit in hits:
            # A case with a value of its own is always called, one without never.
            plain = "case" in hit.member.decl.mods
            if not plain if called else hit.member.decl.kind != "case":
                return True
        if any("case" in (h.member.decl.kind, *h.member.decl.mods) for h in hits):
            return False
        chain = self.index.ancestors(t)
        library = any(info is not None and info.library for _, info, _ in chain.chain)
        return None if chain.unseen or library else False

    def select(self, receiver: Value, name: str, env: Env) -> Value:
        """What ``receiver.name`` is, read as a value."""
        if isinstance(receiver, Namespace):
            return self._global(name, env)
        if isinstance(receiver, TypeName):
            return self._select_static(receiver.type, name)
        t = self.with_member(self.type_of(receiver), name)
        if name == "self":
            return t
        if t is not None and t[0] == "y":
            return self.select(TypeName(t[1]), name, env)
        t = stripped(t) if t is not None and not self.members(t, name) else t
        if t is not None and t[0] == "t":
            return self._element(t, name)
        return self._member(t, name) or self._given(t, name)

    def _select_static(self, t: Type, name: str) -> Value:
        """What ``T.name`` is."""
        if name == "self":
            return ("y", t) if t is not None else None
        inner = self.program.inside(t, name, ()) if t else None
        if inner is not None and names_a_type(name):
            return TypeName(inner)
        return self._member(t, name) or self._given_static(t, name)

    def _member(self, t: Type, name: str) -> Value:
        hits = self.members(t, name)
        values = [hit for hit in hits if hit.member.is_value]
        if values and self.program.is_shared(t):
            # Each of the classes may hold another type by the name.
            held = {self.held(hit) for hit in values}
            return held.pop() if len(held) == 1 else None
        if values:
            return self.held(values[0])
        run = tuple(h for h in hits if h.member.decl.kind in _RUN)
        return Group(name, run, t) if run else None

    @staticmethod
    def _element(t: Any, name: str) -> Type:
        if name.isdigit():
            return t[1][int(name)] if int(name) < len(t[1]) else None
        names = t[2] or ()
        return t[1][names.index(name)] if name in names else None

    def _given(self, t: Type, name: str) -> Type:
        """What every ``enum`` with a raw type has without writing it, and a class of Apple's
        or one derived from it."""
        if (held := PARTS.get(name)) is not None and t is not None:
            return self._of_apples(t, held)
        info = self.index.info(t)
        if info is None or info.kind != "enum" or name != "rawValue":
            return None
        bases = self.index.bases(info)
        return bases[0] if bases else None

    def _of_apples(self, t: Type, held: Mapping[str, str]) -> Type:
        """What *held* names for the nearest type of Apple's that a *t* is or derives from."""
        line = self.index.ancestors(t).chain
        of = (held[at[1]] for at, _, _ in line if at is not None and at[0] == "x" and at[1] in held)
        return of_library(found) if (found := next(of, None)) is not None else None

    def _given_static(self, t: Type, name: str) -> Type:
        info = self.index.info(t)
        if t is not None and t[0] == "x" and name in ONE_OF_ITSELF:
            return t
        if info is None or info.kind != "enum" or name != "allCases":
            return None
        return self.index.resolve(("n", "Array", (("n", "Self", (), None),), None), self._inside(info))

    def _inside(self, info: TypeInfo) -> Any:
        path, line, _ = info.fragments[0]
        return self.index._inside(info, path, line)

    # -- Names -------------------------------------------------------------

    def is_static(self) -> bool:
        return "static" in self.member.decl.mods

    def _around(self, env: Env) -> Iterator[Type]:
        """The types around, the innermost first."""
        owner = env.at.owner
        while owner is not None and owner.kind != "package":
            yield self.program.itself(owner)
            owner = owner.outer

    def _global(self, name: str, env: Env) -> Value:
        for _, member in self.program.names.members(name, self.path, self.index):
            if member.is_value:
                return self.program.returned(member)
            return Group(name, (Hit(member, {}, 0),))
        t = self.index.resolve(("n", name, (), None), env.at)
        if t is None:
            return None
        if t[0] != "x":
            return TypeName(t)
        if name in self.program.names.modules:
            return Namespace(name)
        return TypeName(t) if names_a_type(name) else None

    def found_name(self, name: str, env: Env) -> Value:
        """What a free *name* that is no variable is."""
        for t in self._around(env):
            found = self._member(t, name)
            if found is None and name in PARTS:
                found = self._given(t, name)
            if found is not None:
                return found
            if self.members(t, name):
                return None
        return self._global(name, env)

    def levels(self, name: str, env: Env) -> Iterator[Level]:
        """What a call of *name* without a receiver may run."""
        found, value = env.find(name)
        if found:
            if isinstance(value, Group):
                yield Level(value.hits)
            else:
                yield Level(values=(self.type_of(value),))
        static = self.is_static()
        for t in self._around(env):
            yield from self.reached(t, name, static)
            static = True
        ranked = self.program.names.members(name, self.path, self.index)

        def free() -> list[_Part]:
            hits = [Hit(m, {}, rank) for rank, m in ranked]
            near = [h for h in hits if h.depth <= FAR]
            return [_part(near, (*key, self.path, 0)), _part(hits[len(near) :], (*key, self.path, 1))]

        if ranked:
            key = ("sw reached", None, name, True)
            yield from self._levels(self._once(key, free))
        made = self.index.resolve(("n", name, (), None), env.at)
        if made is not None and (made[0] != "x" or names_a_type(name)):
            yield Level(type=made)

    def _parted(self, hits: Sequence[Hit], key: tuple[Any, ...] = ()) -> list[_Part]:
        """The members *hits*, those of modules nobody imports behind the others. *key*:
        what they are kept under, if they are."""
        if len(hits) < 2:
            return [_part(hits, (*key, 0) if key else key)] if hits else []
        far = [h for h in hits if self.program.names.is_far(self.path, h.member)]
        if not far:
            return [_part(hits, (*key, 0) if key else key)]
        near = [h for h in hits if h not in far]
        return [_part(near, (*key, 0) if key else key), _part(far, (*key, 1) if key else key)]

    def _levels(self, parts: Iterable[_Part]) -> list[Level]:
        """*parts* with what their values hold, which may be asked while that is worked out."""
        return [Level(run, () if at is None else (self.held(at),)) for run, at in parts]

    # -- Calls -------------------------------------------------------------

    def arguments_of(self, written: Iterable[Any], env: Env) -> list[Given]:
        given: list[Given] = []
        for label, mode, expr in written:
            if is_open_form(expr):
                given.append(Given(label, mode, None, Deferred(expr, env)))
                continue
            value = self.read(expr, env)
            functions = value.hits if isinstance(value, Group) else ()
            t = None if functions else self.type_of(value)
            given.append(Given(label, mode, t, None, functions))
        return given

    def run(
        self,
        levels: Iterable[Level],
        name: str,
        site: int | None,
        args: list[Given],
        env: Env,
        wanted: Type = None,
        *,
        on: Type = None,
    ) -> Type:
        """Answers a call of *name*, on an *on* if it has a receiver, with the first of *levels* that takes *args*."""
        misfits: list[Hit] = []
        unread = False
        for level in levels:
            if level.hits:
                self.spend(len(level.hits))
                fits = self.chooser.fitting(level.hits, args, (), wanted)
                if fits:
                    best = self._best(fits, args, wanted)
                    if self._may_be_outside(best, args):
                        self.settle(args)
                        self.answer(site, Answer(unknown="member", candidates=_symbols(f.hit for f in best)))
                        return None
                    gives = self.settled(best, site, args)
                    return self._of_subclass(on, best) or gives
                misfits += level.hits
            for t in level.values:
                done, gives = self._run_value(t, site, args, env, wanted)
                if done:
                    return gives
                unread = unread or t is None
            if level.type is not None and not misfits:
                return self.construct(level.type, site, args, env, wanted)
        if unread:
            # A closure somebody else wrote runs, whatever it is.
            self.settle(args)
            self.answer(site, OUTSIDE)
            return None
        return self._misfit(name, misfits, site, args, on)

    def _best(self, fits: list[Fit], args: list[Given], wanted: Type = None) -> list[Fit]:
        fewest = min(fit.converted for fit in fits)
        fits = [fit for fit in fits if fit.converted == fewest]
        if wanted is not None and len(fits) > 1:
            fits = [f for f in fits if self._may_give(f.ret, wanted)] or fits
        return self.chooser.best(fits, args, waits=self.waits)

    def _may_be_outside(self, best: list[Fit], args: Sequence[Given]) -> bool:
        """Whether *best* are of an extension of an outside type that may have one of its own
        for just these arguments, which would run instead: *best* convert an argument, leave
        out a parameter, or nobody knows what an argument is. None of others takes a type of
        the repo."""
        if (first := best[0].member.owner) is None or first.kind != "impl":
            return False
        unread = {i for i, a in enumerate(args) if a.type is None and a.open is None and not a.functions}
        return all(
            (owner := fit.member.owner) is not None
            and owner.kind == "impl"
            and (t := self.program.extended(owner)) is not None
            and (t[0] == "x" or (fit.converted and self._is_library(t)))
            and not any(map(self._is_own, fit.wanted, fit.scores))
            and (
                fit.converted
                or _has_a_twin(fit, t[1], args, any((t := stripped(fit.wanted[i])) and t[0] != "v" for i in unread))
            )
            for fit in best
        )

    def _is_own(self, wanted: Type, score: int) -> bool:
        """Whether an argument goes to a type of the repo, and somebody read that it does."""
        info = self.index.info(stripped(wanted))
        return score != FREE and info is not None and not info.library

    def _may_give(self, ret: Type, wanted: Type) -> bool:
        return self.relations.converts(ret, wanted) is not None or (
            is_optional(ret) and self.relations.converts(stripped(ret), wanted) is not None
        )

    def _of_subclass(self, on: Type, best: list[Fit]) -> Type:
        """What a function a class declares to give ``Self`` gives on an *on*."""
        info = self.index.info(on)
        if info is None or info.kind != "class":
            return None
        rets = {fit.member.decl.ret for fit in best}
        return on if rets == {SELF} else optional(on) if rets == {("opt", SELF)} else None

    def _run_value(
        self, t: Type, site: int | None, args: list[Given], env: Env, wanted: Type
    ) -> tuple[bool, Type]:
        """A call of a value of the type *t*. That of a closure runs no declaration."""
        t = stripped(t)
        if t is None:
            return False, None
        if t[0] == "f":
            params = t[1] or ()
            for i, arg in enumerate(args):
                if arg.open is not None:
                    self.open_type(arg.open, params[i] if i < len(params) else None)
            self.answer(site, OUTSIDE)
            return True, t[2]
        if t[0] == "y":
            return True, self.construct(t[1], site, args, env, wanted)
        hits = [h for h in self.members(t, "callAsFunction") if h.member.is_function]
        fits = self.chooser.fitting(hits, args, (), wanted) if hits else []
        if fits:
            return True, self.settled(self._best(fits, args, wanted), site, args)
        return False, None

    def implied(self, name: str, args: Sequence[Given], of_apple: bool) -> Type:
        """The type that ``.name(args)`` makes one of where nobody knows what its place asks
        for: the only one of the repo's code with such a static function. None where a case
        or the library may be meant. *of_apple*: the place is one of Apple's, which asks for
        a type of theirs."""
        found: set[Type] = set()
        cases: list[Type] = []
        for owner in self.index.declaring(name):
            t = self.program.itself(owner)
            for member in self.index.own(owner, name):
                if self.chooser.placed(member, args) is None or not self.is_visible(member):
                    continue
                if member.decl.kind == "case":
                    cases.append(t)
                elif (
                    "static" in member.decl.mods
                    and stripped(self.program.returned(member)) in self._itself(owner, t)
                    and (not of_apple or (t is not None and t[0] == "x"))
                ):
                    found.add(t)
        if len(found) != 1 or name in self._library_statics():
            return None
        t = found.pop()
        return t if all(self._stands_for(case, t) for case in cases) else None

    def _itself(self, owner: TypeInfo, t: Type) -> tuple[Type, ...]:
        """The types that mean one of *owner* in it, which is a *t*: what it says that
        ``Self`` is too (``extension ButtonStyle where Self == Big``)."""
        own = ("v", owner.key, "Self")
        return (t, own, *self.index.bounds(("v", owner.key, f"{EQUAL}Self")))

    def _stands_for(self, case: Type, t: Type) -> bool:
        """Whether the ``enum`` *case* is one of the protocol whose static function *t* has:
        its case of that name is the function."""
        protocol = self.program.protocol_of(t[1]) if t is not None and t[0] == "v" else None
        line = self.index.ancestors(case).chain
        return protocol is not None and any(info is protocol for _, info, _ in line)

    def _library_statics(self) -> frozenset[str]:
        def compute() -> frozenset[str]:
            return frozenset(
                name
                for info in self.index.types.values()
                if info.library
                for name, held in info.members.each()
                if any(m.decl.kind == "case" or "static" in m.decl.mods for m in held)
            )

        return self.index.answer(("sw library statics",), compute, frozenset())

    def another(self, t: Type, name: str) -> Type:
        """What the method *name* of a *t* gives that nobody has read: a view, where *t* is known to
        be a view of SwiftUI, and so for its scenes, gestures and what fills a toolbar."""
        if t is None or t[0] not in ("c", "v", "x", "i"):
            return None
        if (held := GIVES.get(name)) is not None and (found := self._of_apples(t, held)) is not None:
            return found
        line = (at for at, _, _ in self.index.ancestors(t).chain)
        return t if t in BUILDERS else next((at for at in line if at in BUILDERS), None)

    def is_of_apple(self, t: Type) -> bool:
        """Whether *t* is a type of Apple's frameworks that is known by its name."""
        return t is not None and t[0] == "x" and (t[1] in ABOVE or t in BUILDERS)

    def _misfit(
        self, name: str, misfits: list[Hit], site: int | None, args: list[Given], on: Type
    ) -> Type:
        """Answers a call that no function of the *name* takes."""
        self.settle(args, [OF_THEIRS] * len(args) if self.is_of_apple(on) else ())
        own = [h for h in misfits if not h.member.library]
        near = self._placing(own, args)
        maybe = [h for h in near if not self.chooser.refuses(h.member, args)] if near else near
        symbols = tuple(dict.fromkeys(h.member.decl.symbol_id for h in near))
        outside = on is not None and (on[0] == "x" or self._is_library(on))
        if len(symbols) == 1 and symbols[0] is not None and not outside:
            # Nothing else has the labels, so an argument was read wrong.
            self.answer(site, Answer(symbols))
            return self.held(near[0])
        if outside and maybe and not self._is_theirs_by_labels(name, misfits, args, on):
            self.answer(site, _untaken(maybe))
        else:
            self.answer(site, self._why_none(name, misfits, own, on, outside))
        return None

    def _placing(self, hits: Iterable[Hit], args: Sequence[Given]) -> list[Hit]:
        """Those of *hits* that the labels of *args* go to."""
        return [h for h in hits if self.chooser.placed(h.member, args) is not None]

    def _is_theirs_by_labels(
        self, name: str, misfits: Iterable[Hit], args: Sequence[Given], on: Type
    ) -> bool:
        """Whether the library type *on* is known to have a function *name* that is called
        with the labels of *args*."""
        placed = self._placing(misfits, args)
        if any(h.member.library or _calls_a_twin(h.member, args) for h in placed):
            return True
        above = classes_above(on[1]) if on is not None and on[0] == "x" else ()
        return any(of in above and _takes(other, args) for of, other in OF_APPLE.get(name, ()))

    def _why_none(
        self, name: str, misfits: list[Hit], own: list[Hit], on: Type, outside: bool
    ) -> Answer:
        """What a call that no function of the repo takes is said to run."""
        if outside and not misfits and (beside := self._on_outside_protocols(name)):
            # The outside type may be one of the protocol: nobody has read that.
            return Answer(unknown="member", candidates=beside)
        if outside or not self.index.runs_own(name) or (misfits and not own):
            return OUTSIDE
        return _undecided(_symbols(own), on)

    def _on_outside_protocols(self, name: str) -> tuple[str, ...]:
        """What the repo declares as *name* in extensions of protocols of others."""

        def compute() -> tuple[str, ...]:
            found: list[str] = []
            for owner in self.index.declaring(name):
                t = self.program.extended(owner) if owner.kind == "impl" else None
                info = self.index.info(t)
                if t is not None and (t[0] == "x" or (info is not None and info.library and info.kind == "protocol")):
                    found += [m.decl.symbol_id for m in self.index.own(owner, name) if m.decl.symbol_id]
            return tuple(dict.fromkeys(found))

        return self.index.answer(("sw beside", name), compute, ())

    def _is_library(self, t: Type) -> bool:
        info = self.index.info(t)
        return info is not None and info.library

    def settle(self, args: Sequence[Given], wanted: Sequence[Type] = ()) -> None:
        """Read the arguments left open, now that what each goes to is known."""
        for i, arg in enumerate(args):
            if arg.open is not None:
                self.open_type(arg.open, wanted[i] if i < len(wanted) else None)

    def settled(self, best: list[Fit], site: int | None, args: list[Given]) -> Type:
        first, *others = best
        self._answer_members(site, (fit.member for fit in best))
        agreed = first.wanted
        if others:
            agreed = [
                t if all(other.wanted[i] == t for other in others) else None
                for i, t in enumerate(first.wanted)
            ]
        self.settle(args, agreed)
        return first.ret if all(other.ret == first.ret for other in others) else None

    def _answer_members(
        self, site: int | None, members: Iterable[MemberInfo], closed: bool = True
    ) -> None:
        """A case of an ``enum`` runs no function, so it is as good as outside."""
        if site is None or not self._recording:
            return
        found = tuple(m for m in members if m.decl.kind != "case")
        # A bare init is not a call to a member function. Only construct resolves it.
        if found and all(m.decl.kind == "constructor" and not m.library for m in found):
            self.answer(site, Answer(unknown="no_symbol", closed=closed))
            return
        super()._answer_members(site, found, closed)

    # -- Construction ------------------------------------------------------

    def construct(
        self, t: Type, site: int | None, args: list[Given], env: Env, wanted: Type = None
    ) -> Type:
        """A call of the name of the type *t*, which runs an initializer of it."""
        if t is None:
            self.settle(args)
            self.answer(site, Answer(unknown="name"))
            return None
        info = self.index.info(t)
        hits = self.of_kind(self._generic(t, info), INIT, "constructor")
        fits = self.chooser.fitting(hits, args, (), stripped(wanted), t[1] if info else None)
        best = self._best(fits, args) if fits else []
        if hits and not best and self._is_theirs(info):
            # ``List { }`` of SwiftUI, and no ``List(id:)`` of another module of the repo.
            self.answer(site, OUTSIDE)
            self.settle(args)
            return ("x", info.name, ())
        made = [fit.member for fit in best] or [h.member for h in hits]
        held = self._unsettled(t, info, hits, best, args)
        answer = held or self._made_by(t, info, made, bool(best))
        if answer.symbols and (initializer := _initializer_id(best, args)):
            answer = replace(answer, initializer_id=initializer)
        self.answer(site, answer)
        if best:
            gives = self._made(t, self.settled(best, None, args))
            return unsure(stripped(gives)) if self._may_fail(fits, args) else gives
        self.settle(args)
        return t

    def _unsettled(
        self, t: Type, info: TypeInfo | None, hits: list[Hit], best: list[Fit], args: list[Given]
    ) -> Answer | None:
        """The open answer of a construction that may run an initializer of the library as well
        as one of the *hits*, or that none of those takes."""
        if best:
            if not self._may_be_outside(best, args):
                return None
            return Answer(unknown="member", candidates=_symbols(fit.hit for fit in best))
        near = self._placing(hits, args) if info is None or info.library else []
        near = [h for h in near if not self.chooser.refuses(h.member, args)]
        if not near or self._is_theirs_by_labels(INIT, near, args, t):
            return None
        return _untaken(near)

    def _may_fail(self, fits: list[Fit], args: Sequence[Given]) -> bool:
        """Whether some of the initializers *fits* give an optional and some do not, and an
        argument nobody read says which one runs."""
        if len({is_optional(fit.ret) for fit in self.chooser.not_overridden(fits)}) < 2:
            return False
        generic = any(fit.member.decl.tparams for fit in fits)
        return any(
            arg.open is None
            and not arg.functions
            and (arg.type is None or (generic and arg.type[0] in ("x", "p")))
            for arg in args
        )

    def _made(self, t: Type, gives: Type) -> Type:
        """*t*, or an optional of it where the initializer that *gives* may fail."""
        if gives is None or stripped(gives) is None or stripped(gives)[1:2] != t[1:2]:
            return optional(t) if is_optional(gives) else t
        return gives

    def _is_theirs(self, info: TypeInfo | None) -> bool:
        """Whether *info* has a name of Apple, whose type this file sees as well."""
        if info is None or info.library or info.name not in ABOVE:
            return False
        return not self.program.names.hides_library(self.path, info)

    def _generic(self, t: Any, info: TypeInfo | None) -> Type:
        """*t* with its own type parameters where nothing is written for them: what the
        call or its place says of them is read off those."""
        if info is None or not info.params or t[0] != "c" or None not in t[2]:
            return t
        pairs = zip(t[2], self.index.parameters(info), strict=False)
        return ("c", t[1], tuple(p if held is None else held for held, p in pairs))

    def _made_by(
        self, t: Any, info: TypeInfo | None, made: list[MemberInfo], certain: bool
    ) -> Answer:
        """What a construction reaches: the type itself, which stands for all of its
        initializers, or the extension of an outside type that declares the one."""
        if info is not None and not info.library:
            return Answer((info.symbol_id,)) if info.symbol_id else Answer(unknown="no_symbol")
        if t[0] in ("v", "p"):
            return self._made_above(made)
        own = tuple(dict.fromkeys(m.owner.symbol_id for m in made if not m.library and m.owner))
        if not certain or not own or any(m.library for m in made):
            return OUTSIDE
        return Answer((own[0],)) if len(own) == 1 and own[0] else Answer(unknown="overload")

    def _made_above(self, made: list[MemberInfo]) -> Answer:
        """The same for a type parameter: the one type that declares the initializer."""
        owners = dict.fromkeys(self._declaring(m) for m in made)
        symbols = tuple(s for s in owners if s is not None)
        if len(symbols) > 1:
            return Answer(unknown="overload", candidates=symbols)
        return Answer(symbols) if symbols else OUTSIDE

    def _declaring(self, member: MemberInfo) -> str | None:
        """The symbol of the type *member* is declared in or for."""
        owner = member.owner
        if owner is not None and owner.kind == "impl":
            owner = self.index.info(self.program.extended(owner)) or owner
        return owner.symbol_id if owner is not None and not owner.library else None

    # -- Open arguments ----------------------------------------------------

    def open_type(self, value: Deferred, wanted: Type) -> Type:
        raise NotImplementedError

    def trial(self, value: Deferred, function: Any) -> Type:
        """What a closure gives as *function*, kept off the record."""
        recording, self._recording = self._recording, False
        try:
            return self.open_type(value, function)
        finally:
            self._recording = recording


def _part(hits: Sequence[Hit], key: tuple[Any, ...]) -> _Part:
    run = [h for h in hits if h.member.decl.kind in _RUN]
    value = next((h for h in hits if h.member.is_value), None)
    return Overloads(run, key), value


def _initializer_id(best: list[Fit], args: list[Given]) -> str | None:
    """Only a unique local fit with evidence of a call identifies an initializer."""
    if len(best) != 1 or best[0].member.library:
        return None
    # Label-only references like User.init(id:) and wholly unreadable arguments
    # both lack a value that would distinguish a call from a reference.
    if args and not any(a.type is not None or a.open or a.functions for a in args):
        return None
    return best[0].member.decl.symbol_id


def _symbols(hits: Iterable[Hit]) -> tuple[str, ...]:
    """The symbols of *hits*, that of its type for an initializer."""
    held = (
        h.member.owner.symbol_id
        if h.member.decl.kind == "constructor" and h.member.owner is not None
        else h.member.decl.symbol_id
        for h in hits
    )
    return tuple(dict.fromkeys(s for s in held if s is not None))


def _untaken(near: Iterable[Hit]) -> Answer:
    """What a call on an outside type is said to run whose labels go to *near*, functions of
    the repo that do not take its arguments. It compiles, so either nobody has read a
    function of theirs, or an argument was read wrong."""
    return Answer(unknown="member", candidates=_symbols(near))


def _undecided(between: tuple[str, ...], on: Type) -> Answer:
    reason = "overload" if between else "member" if on is not None else "name"
    return Answer(unknown=reason, candidates=between)


def _has_a_twin(fit: Fit, of: str, args: Sequence[Given], unread: bool) -> bool:
    """Whether the outside type *of* is known, or likely, to have one like the function *fit*
    of an extension that takes *args*."""
    decl = fit.member.decl
    if (unread or fit.unfilled) and _calls_a_twin(fit.member, args):
        return True
    if not fit.unfilled:
        return False
    if decl.name == INIT:
        # Every type may have one without arguments, and one without labels for what is unread.
        return not args or (fit.maybe and not _written_labels(args).replace("_:", ""))
    above = classes_above(of)
    return any(owner in above and _takes(other, args) for owner, other in OF_APPLE.get(decl.name, ()))


def _calls_a_twin(member: MemberInfo, args: Sequence[Given]) -> bool:
    """Whether the body of *member* calls one of its own name that is called as with *args*."""
    marks = (m for m in member.decl.mods if m.startswith(TWICE))
    return any(_takes(mark.removeprefix(TWICE), args) for mark in marks)


def _written_labels(args: Sequence[Given]) -> str:
    return labels_of(a.label for a in args if a.mode != TRAILING)


def _takes(labels: str, args: Sequence[Given]) -> bool:
    """Whether a function with *labels* is called with *args*. The labels of closures behind
    the parentheses are not written."""
    written = labels.count(":") + labels.count(BEHIND)
    return written == len(args) and labels.startswith(_written_labels(args))


def _is_static(hit: Hit) -> bool:
    return hit.member.decl.kind == "case" or "static" in hit.member.decl.mods


def is_open_form(expr: Expr) -> bool:
    """Whether the type of *expr* comes from where it goes."""
    if expr is None:
        return False
    form = expr[0]
    if form in ("lambda", "keypath"):
        return True
    if form in ("member", "call", "index", "chain", "unwrap", "dot"):
        return starts_with_dot(expr)
    if form in ("items", "tuple"):
        return any(map(is_open_form, expr[1]))
    if form == "pairs":
        return any(is_open_form(k) or is_open_form(v) for k, v in expr[1])
    if form == "choice":
        return any(map(is_open_form, expr[2]))
    return form == "coalesce" and is_open_form(expr[2])
