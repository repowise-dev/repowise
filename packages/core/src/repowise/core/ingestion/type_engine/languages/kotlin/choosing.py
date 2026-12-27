"""Which of the functions in one scope a Kotlin call runs.

The arguments are placed first (by name, in a ``vararg``, a lambda behind the
parentheses last), then each has to convert, then the more specific function wins. Where
two still differ in something nobody could read, both stay and the call is refused.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NamedTuple

from ...facts import REST, Param
from ...index import Index, MemberInfo, TypeInfo
from ...relate import FREE, SAME, Bindings, Relations, same_name
from ...types import Type, agrees, erase, substitute
from ...values import Deferred, Hit
from .known import ANY, INT, NUMBERS, UNSIGNED
from .names import is_neighbour

if TYPE_CHECKING:
    from .frontend import Kotlin

#: How an argument stands behind the parentheses.
TRAILING = "{"
#: The modifiers of a function declared a second time, without its defaults.
_REPEATS = frozenset({"override", "actual"})
SPREAD = "*"


class Given(NamedTuple):
    """One argument of a call."""

    label: str | None
    mode: str | None
    type: Type
    #: What its parameter types: a lambda or a ``Foo::bar``.
    open: Deferred | None = None
    #: Whether it is an integer written out, which goes as any number type.
    literal: bool = False


class Target(NamedTuple):
    """A function a call may run."""

    hit: Hit
    #: What an extension is called on.
    receiver: Type = None
    extends: bool = False
    #: The class a constructor makes one of.
    made: TypeInfo | None = None

    @property
    def member(self) -> MemberInfo:
        return self.hit.member

    @property
    def params(self) -> Sequence[Param]:
        """What the arguments go to, which is not the receiver."""
        return self.hit.member.decl.params[1 if self.extends else 0 :]

    @property
    def symbol(self) -> str | None:
        return self.hit.member.decl.symbol_id

    @property
    def owner(self) -> str:
        """The owner of the type parameters the call fixes."""
        return self.made.key if self.made is not None else self.hit.member.id


@dataclass(slots=True)
class Fit:
    """A target that takes the arguments."""

    target: Target
    #: Per argument, the type of the parameter it goes to, and how far from it it is.
    wanted: list[Type]
    scores: list[int]
    bound: Bindings
    receiver: Type
    distance: int
    #: How many parameters no argument went to, and whether one took several.
    unfilled: int
    spread: bool


class Chooser:
    def __init__(self, relations: Relations, lang: Kotlin) -> None:
        self._relate = relations
        self._index: Index = relations.index
        self._lang = lang

    def fitting(
        self, targets: Sequence[Target], args: Sequence[Given], targs: tuple[Type, ...]
    ) -> list[Fit]:
        return [fit for t in targets if (fit := self._fit(t, args, targs)) is not None]

    def best(self, fits: list[Fit], args: Sequence[Given], path: str) -> list[Fit]:
        """Those of *fits* no other one is better than."""
        if len(fits) < 2:
            return fits
        fits = self._not_overridden(fits)
        left = [f for f in fits if not any(o is not f and self._better(o, f, args) for o in fits)]
        if len(left) < 2:
            return left or fits
        # One declaration of several files: the one the file sees most directly.
        ranks = [self._lang.names.rank(path, f.target.member) for f in left]
        seen = [r for r in ranks if r is not None]
        if not seen:
            return left
        nearest = [f for f, r in zip(left, ranks, strict=True) if r == min(seen)]
        return nearest if self._same(left) else left

    # -- Does it take the arguments ----------------------------------------

    def countable(self, targets: Sequence[Target], args: Sequence[Given]) -> list[Target]:
        """Those of *targets* that take this many arguments, by these names."""
        return [t for t in targets if self.placed(t, args) is not None]

    def placed(self, target: Target, args: Sequence[Given]) -> list[int] | None:
        """The parameter of *target* each argument goes to, None where they do not fit."""
        member = target.member
        params = target.params
        placed = place(params, args)
        if placed is None and not _REPEATS.isdisjoint(member.decl.mods):
            placed = place(self._defaulted(member, params), args)
        return placed

    @staticmethod
    def counts(function: Any, args: Sequence[Given]) -> bool:
        """Whether a value of the type *function* takes this many arguments. One that is
        written like an extension has its receiver in front of them or as the first."""
        params = function[1]
        return params is None or len(params) - len(args) in (0, 1 if function[3] else 0)

    def takes(self, function: Any, args: Sequence[Given]) -> bool:
        """Whether a value of the type *function* is called with *args*."""
        params = function[1]
        if params is None or not self.counts(function, args):
            return params is None
        missing = len(params) - len(args)
        return all(
            arg.label is None and arg.mode != SPREAD and self._score(arg, to) is not None
            for arg, to in zip(args, params[missing:], strict=True)
        )

    def _fit(self, target: Target, args: Sequence[Given], targs: tuple[Type, ...]) -> Fit | None:
        member, own, params = target.member, target.owner, target.params
        placed = self.placed(target, args)
        if placed is None:
            return None
        declared: Sequence[Type] = self._index.signature(member).params
        if target.hit.bindings:
            declared = [substitute(t, target.hit.bindings) for t in declared]
        first: Type = None
        if target.extends:
            first, declared = declared[0], declared[1:]
        holders = self._index.parameters(target.made) if target.made is not None else member.params
        bound: Bindings = {}
        if targs:
            if len(targs) != len(holders):
                return None
            bound = dict(zip(holders, targs, strict=True))
        distance = self._distance(target, first, bound) if target.extends else SAME
        if distance is None:
            return None
        wanted = [declared[i] for i in placed]
        scores = self._scores(params, placed, args, wanted, bound, own)
        if scores is None or (holders and not self._keeps_bounds(target, holders, bound)):
            return None
        return Fit(
            target,
            wanted,
            scores,
            bound,
            first,
            distance,
            len(params) - len(set(placed)),
            any(params[i].mode == REST for i in placed),
        )

    def _distance(self, target: Target, first: Type, bound: Bindings) -> int | None:
        """How far the receiver of the extension *target* is from *first*, the type it extends."""
        self._relate.unify(first, target.receiver, target.owner, bound)
        if first is None and target.receiver is not None and target.receiver[0] != "x":
            return None
        return self._relate.converts(target.receiver, substitute(first, bound))

    def _defaulted(self, member: MemberInfo, params: Sequence[Param]) -> list[Param]:
        """*params* with the defaults of the function *member* overrides or is the
        ``actual`` of, which it does not repeat."""

        def compute() -> tuple[bool, ...]:
            return tuple(map(any, zip(*self._lang.repeated(member, self._index), strict=False)))

        held = self._index.answer(("kt defaults", member.id), compute, ())
        extra = len(member.decl.params) - len(params)
        return [
            p._replace(default=_DEFAULT) if given else p
            for p, given in zip(params, held[extra:] or (False,) * len(params), strict=True)
        ]

    def _scores(
        self,
        params: Sequence[Param],
        placed: list[int],
        args: Sequence[Given],
        wanted: list[Type],
        bound: Bindings,
        own: str,
    ) -> list[int] | None:
        for i, arg in enumerate(args):
            if arg.mode == SPREAD and params[placed[i]].mode != REST:
                return None
            if arg.open is None and wanted[i] is not None:
                if arg.mode == SPREAD:
                    self._relate.unify(wanted[i], self._lang.held_by(arg.type), own, bound)
                else:
                    self._relate.unify(wanted[i], arg.type, own, bound)
        scores: list[int] = []
        for i, arg in enumerate(args):
            score = self._score(arg, substitute(wanted[i], bound))
            if score is None and self._widened(wanted[i], arg.type, bound, own):
                score = self._relate.converts(arg.type, substitute(wanted[i], bound))
            if score is None:
                return None
            scores.append(score)
        return scores

    def _score(self, arg: Given, to: Type) -> int | None:
        """How well *arg* goes to a parameter of the type *to*, None where it does not."""
        if arg.open is not None:
            return SAME if self._takes_function(arg.open, to) else None
        if arg.mode == SPREAD or arg.type is None or to is None:
            return FREE
        if arg.literal and to in _LITERALS:
            return SAME if to == INT else 1
        if arg.type[0] == "f" and self._is_java_interface(to):
            return FREE
        return self._relate.converts(arg.type, to)

    def _widened(self, wanted: Type, given: Type, bound: Bindings, own: str) -> bool:
        """Binds what *wanted* mentions to a type an earlier argument and *given* share."""
        said: Bindings = {}
        self._relate.unify(wanted, given, own, said)
        changed = {p: t for p, t in said.items() if bound.get(p) != t}
        for p, t in changed.items():
            bound[p] = common(self._relate, bound.get(p), t)
        return bool(changed)

    def _takes_function(self, value: Deferred, wanted: Type) -> bool:
        """Whether a parameter of the type *wanted* takes a lambda of this shape."""
        function = self._index.function_type(wanted)
        if function is None:
            return self._lang.may_be_function(wanted) or self._is_java_interface(wanted)
        if value.expr[0] != "lambda" or function[1] is None:
            return True
        count = len(function[1]) - bool(function[3])
        names = value.expr[1]
        return count <= 1 if names is None else len(names) in (count, len(function[1]))

    def _is_java_interface(self, t: Type) -> bool:
        """Whether a function may go where the Java type *t* is asked for."""
        info = self._index.info(t)
        return info is not None and info.kind == "interface" and is_neighbour(info)

    def _keeps_bounds(self, target: Target, holders: Sequence[Type], bound: Bindings) -> bool:
        for param in holders:
            t = bound.get(param)
            if t is None or param is None:
                continue
            for limit in self._index.bounds(param):
                if limit is not None and limit[0] == "v":
                    # What an argument bound it to may be narrower than what is meant.
                    continue
                to = substitute(substitute(limit, target.hit.bindings), bound)
                if self._relate.converts(t, to) is None:
                    return False
        return True

    @staticmethod
    def leans(fit: Fit, args: Sequence[Given]) -> bool:
        """Whether *fit* takes *args* only as far as anybody read their types."""
        to, given = fit.receiver, fit.target.receiver
        if to is not None and to[0] == "x" and given is not None and given[0] == "c":
            return fit.distance == FREE
        return any(
            arg.type is None and arg.open is None and p is not None and p[0] == "c" and p != ANY
            for arg, p in zip(args, fit.wanted, strict=True)
        )

    # -- Which is better ---------------------------------------------------

    def _not_overridden(self, fits: list[Fit]) -> list[Fit]:
        """*fits* without a member that a nearer one with the same parameters overrides."""
        kept: list[Fit] = []
        for fit in sorted(fits, key=lambda f: f.target.hit.depth):
            depth = fit.target.hit.depth
            if not any(
                depth > k.target.hit.depth
                and not k.target.extends
                and not fit.target.extends
                and len(k.target.member.decl.params) == len(fit.target.member.decl.params)
                and all(map(self._equal, k.wanted, fit.wanted))
                for k in kept
            ):
                kept.append(fit)
        return kept

    def _same(self, fits: list[Fit]) -> bool:
        """Whether *fits* are declarations of one signature."""
        first = fits[0]
        return all(
            len(f.target.member.decl.params) == len(first.target.member.decl.params)
            and f.target.extends == first.target.extends
            and all(map(self._equal, f.wanted, first.wanted))
            and self._equal(f.receiver, first.receiver)
            for f in fits[1:]
        )

    def _equal(self, a: Type, b: Type) -> bool:
        if agrees(a, b):
            return True
        if a is None or b is None or a[0] != b[0]:
            return False
        if a[0] == "x":
            return same_name(a, b)
        if a[0] == "f":
            # Each function names its own type parameters in what it takes.
            one, two = (*(a[1] or ()), a[2]), (*(b[1] or ()), b[2])
            return len(one) == len(two) and all(map(self._equal, one, two))
        return a[0] == "v" or (a[0] == "c" and a[1].partition("|")[2] == b[1].partition("|")[2])

    def _better(self, a: Fit, b: Fit, args: Sequence[Given]) -> bool:
        won = False
        pairs = [
            (p, q, arg.type is None and arg.open is None, s, t)
            for p, q, arg, s, t in zip(a.wanted, b.wanted, args, a.scores, b.scores, strict=True)
        ]
        if a.target.extends and b.target.extends:
            untyped = a.target.receiver is None
            pairs.append((a.receiver, b.receiver, untyped, a.distance, b.distance))
        for p, q, unknown, near, far in pairs:
            way = self._nearer(
                erase(p, a.target.owner), erase(q, b.target.owner), unknown, near, far
            )
            if way < 0:
                return False
            won = won or way > 0
        if won:
            return True
        one, two = a.target.member.decl, b.target.member.decl
        if bool(one.tparams) != bool(two.tparams):
            return not one.tparams
        if a.spread != b.spread:
            return not a.spread
        return a.unfilled < b.unfilled

    def _nearer(self, p: Type, q: Type, unknown: bool, near: int, far: int) -> int:
        """1 where the parameter type *p* is more specific than *q*, -1 where it is not
        or nobody can tell."""
        if p == q:
            return 0
        if p is None or q is None:
            # A type parameter without a limit takes anything, so the other is nearer.
            return 0 if unknown else int(q is None) - int(p is None)
        if agrees(p, q):
            return 0
        if unknown:
            return -1
        if {p, q} <= _LITERALS and near != far:
            return 1 if near < far else -1
        return self._between(p, q, near, far)

    def _between(self, p: Type, q: Type, near: int, far: int) -> int:
        """The same for two types that are known and differ, by which converts to which."""
        up, down = self._relate.converts(p, q), self._relate.converts(q, p)
        if up is not None and (down is None or q == ANY):
            return 1
        if up is None and down is None:
            return 1 if near < far else -1
        if up is None or down is None:
            return -1
        # Neither says which: two types nobody read. The one that is the argument's wins.
        return (near < far) - (near > far) if up == down == FREE else 0


def common(relations: Relations, a: Type, b: Type) -> Type:
    """The nearest type both *a* and *b* are, None where nobody can say."""
    if a is None or b is None or a == b:
        return a if a == b else None
    if relations.converts(a, b) not in (None, FREE):
        return b
    if relations.converts(b, a) not in (None, FREE):
        return a
    for found, info, _ in relations.index.ancestors(a).chain[1:]:
        if info is None or found == ANY:
            continue
        if relations.converts(b, found) not in (None, FREE):
            return found
    return None


#: Stands for a default another declaration writes.
_DEFAULT = ("null",)
_LITERALS = frozenset({*NUMBERS, *UNSIGNED})


def place(params: Sequence[Param], args: Sequence[Given]) -> list[int] | None:
    """The parameter each argument goes to, None where the count or a name does not fit."""
    last, at = len(params) - 1, 0
    placed: list[int] = []
    filled: set[int] = set()
    for arg in args:
        if arg.mode == TRAILING:
            if last < 0 or (last in filled and params[last].mode != REST):
                return None
            to = last
        elif arg.label is not None:
            found = next((i for i, p in enumerate(params) if p.name == arg.label), None)
            if found is None or found in filled:
                return None
            # What follows without a name goes on from here.
            to, at = found, found + 1
        elif at > last:
            return None
        else:
            to = at
            at += params[at].mode != REST
        placed.append(to)
        filled.add(to)
    left = (p for i, p in enumerate(params) if i not in filled)
    return placed if all(map(_may_be_left_out, left)) else None


def _may_be_left_out(param: Param) -> bool:
    return param.default is not None or param.mode == REST
