"""Which of several functions a call runs.

Argument count and names first, then the conversion of each argument, then the better
match. An argument whose type, or a part of it, is not known makes no candidate better,
so where candidates differ there the choice is refused, not guessed.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, NamedTuple, Protocol

from .facts import REST, Param
from .index import MemberInfo
from .relate import FREE, SAME, Bindings, Relations
from .types import (
    NULL,
    Type,
    agrees,
    erase,
    is_open,
    mentions,
    paired,
    parameters_in,
    substitute,
    takes,
)
from .values import Deferred, Group, Hit, Value, value_type


class Argument(NamedTuple):
    label: str | None
    value: Value
    #: The integer it is written as.
    constant: int | None = None


class LambdaReader(Protocol):
    def lambda_result(
        self, lambda_: Deferred, params: tuple[Value, ...], returns: Type
    ) -> tuple[Type, bool]:
        """What the body gives with parameters of these types, and whether any value."""

    def spend(self, steps: int) -> None:
        """Count *steps* towards the limit of the body."""


class Score(NamedTuple):
    distance: int
    #: What a lambda or a method group gives as this parameter.
    gives: Type = None
    #: Whether that, or a part of it, is not known.
    open: bool = False


@dataclass(slots=True)
class Candidate:
    """A function that takes the arguments."""

    hit: Hit
    #: Per argument, the type of the parameter it goes to.
    wanted: list[Type]
    bound: Bindings
    scores: list[Score]
    #: Its last parameter takes the rest of the arguments one by one.
    spread: bool
    #: How far the receiver of an extension is from what it is written for.
    receiver_distance: int

    @property
    def member(self) -> MemberInfo:
        return self.hit.member


class Choice(NamedTuple):
    members: tuple[MemberInfo, ...]
    #: Per argument, what the parameter wants where the members agree.
    wanted: tuple[Type, ...]
    #: What the call gives, where the members agree.
    ret: Type


class Overloads:
    def __init__(self, relations: Relations, reader: LambdaReader) -> None:
        self._relate = relations
        self._index = relations.index
        self._lang = relations.lang
        self._reader = reader

    def choose(
        self,
        hits: Sequence[Hit],
        args: Sequence[Argument],
        targs: tuple[Type, ...],
        receiver: Type = None,
        *,
        extension: bool = False,
    ) -> Choice | None:
        """The function of *hits* that takes *args*, or the several it could be. None
        when none does. *extension*: they extend the type *receiver*."""
        self._reader.spend(len(hits))
        fitting = [
            made
            for hit in hits
            if (made := self._candidate(hit, args, targs, receiver, extension)) is not None
        ]
        if not fitting:
            return None
        if not extension:
            fitting = self._nearest(fitting)
        best = self._distinct(self._unbeaten(fitting, args) or fitting)
        wanted = tuple(
            _shared([erase(c.wanted[i], c.member.id) for c in best]) for i in range(len(args))
        )
        return Choice(tuple(c.member for c in best), wanted, _shared(list(map(self._ret, best))))

    def _distinct(self, best: list[Candidate]) -> list[Candidate]:
        """*best* without those that declare a function another of them is."""
        if len(best) < 2:
            return best
        kept = self._lang.distinct([c.member for c in best])
        return [c for c in best if c.member in kept]

    def _unbeaten(self, fitting: list[Candidate], args: Sequence[Argument]) -> list[Candidate]:
        """Those no other one is better than."""
        unknown = [i for i, arg in enumerate(args) if _is_unknown(arg.value)]
        # Two that want different types of an unknown argument are not compared.
        rivals: dict[tuple[Type, ...], list[Candidate]] = {}
        for c in fitting:
            rivals.setdefault(tuple(c.wanted[i] for i in unknown), []).append(c)
        best: list[Candidate] = []
        for c in fitting:
            others = rivals[tuple(c.wanted[i] for i in unknown)]
            self._reader.spend(len(others))
            if not any(o is not c and self._better(o, c, args) for o in others):
                best.append(c)
        return best

    def _ret(self, c: Candidate) -> Type:
        written = substitute(self._index.signature(c.member).ret, c.hit.bindings)
        return erase(substitute(written, c.bound), c.member.id)

    def _nearest(self, fitting: list[Candidate]) -> list[Candidate]:
        """Without those an applicable member of a derived type hides."""
        nearest = min(c.hit.depth for c in fitting)
        above: set[str] = set()
        for c in fitting:
            if c.hit.depth == nearest and c.member.owner is not None:
                chain = self._index.ancestors(self._index.instance(c.member.owner)).chain
                above.update(a.info.key for a in chain if a.info is not None)
        return [
            c
            for c in fitting
            if c.hit.depth == nearest or c.member.owner is None or c.member.owner.key not in above
        ]

    # -- Does it take the arguments ----------------------------------------

    def _candidate(
        self,
        hit: Hit,
        args: Sequence[Argument],
        targs: tuple[Type, ...],
        receiver: Type,
        extension: bool,
    ) -> Candidate | None:
        member = hit.member
        params = member.decl.params[1:] if extension else member.decl.params
        if targs and len(targs) != len(member.decl.tparams):
            return None
        placed = _place(params, args)
        if placed is None:
            return None
        forms: tuple[bool, ...] = (False,)
        if params and params[-1].mode == REST:
            whole = len(args) == len(params) and len(params) - 1 in placed
            forms = (False, True) if whole else (True,)
        for spread in forms:
            made = self._applied(hit, args, targs, receiver, extension, placed, spread)
            if made is not None:
                return made
        return None

    def _applied(
        self,
        hit: Hit,
        args: Sequence[Argument],
        targs: tuple[Type, ...],
        receiver: Type,
        extension: bool,
        placed: list[int],
        spread: bool,
    ) -> Candidate | None:
        """*hit* called in one form, its type parameters inferred."""
        member, own = hit.member, hit.member.id
        declared = [substitute(t, hit.bindings) for t in self._index.signature(member).params]
        first = declared.pop(0) if extension else None
        bound: Bindings = dict(zip(member.params, targs, strict=False))
        wanted = [declared[i] for i in placed]
        if spread:
            last = len(declared) - 1
            inside = self._lang.element(declared[last], self._index)
            wanted = [inside if i == last else t for i, t in zip(placed, wanted, strict=True)]
        distance = SAME
        if extension:
            if not targs:
                self._relate.unify(first, receiver, own, bound)
            score = self._receiver_fits(receiver, substitute(first, bound))
            if score is None:
                return None
            distance = score
        infer = bool(member.decl.tparams) and not targs
        scores = self._scores(args, wanted, bound, own, infer)
        if scores is None or not self._keeps_bounds(member, hit, bound, [first, *declared], targs):
            return None
        if infer and not self._can_infer(member, args, wanted, first, bound):
            return None
        fixed = [substitute(t, bound) for t in wanted]
        return Candidate(hit, fixed, bound, scores, spread, distance)

    def _receiver_fits(self, receiver: Type, wanted: Type) -> int | None:
        if wanted is None:
            return None
        score = self._relate.converts(receiver, wanted)
        if score != FREE or receiver is None:
            return score
        # What an unread type derives from is open: another unread type or an interface
        # is likely enough, a class that was read is not.
        if wanted[0] == "x":
            return score if receiver[0] == "x" else None
        info = self._index.info(wanted)
        return score if info is None or info.kind == "interface" else None

    def _scores(
        self,
        args: Sequence[Argument],
        wanted: list[Type],
        bound: Bindings,
        own: str,
        infer: bool,
    ) -> list[Score] | None:
        """One score per argument, plain ones read first; None when one does not fit."""
        functions: list[int] = []
        for i, arg in enumerate(args):
            if isinstance(arg.value, Group) or _is_lambda(arg.value):
                functions.append(i)
            elif infer:
                self._relate.unify(wanted[i], value_type(arg.value), own, bound)
        scores: list[Score | None] = [None] * len(args)
        # A function whose inputs are fixed says most about the others.
        for i in sorted(functions, key=lambda i: self._open_inputs(wanted[i], own, bound)):
            score = self._function_fits(args[i].value, wanted[i], own, bound, infer)
            if score is None:
                return None
            scores[i] = score
        for i, arg in enumerate(args):
            if scores[i] is None:
                to = substitute(wanted[i], bound)
                distance = self._value_fits(arg.value, to)
                if distance is None and arg.constant is not None:
                    distance = self._lang.fits_constant(arg.constant, to, self._index)
                if distance is None:
                    return None
                scores[i] = Score(distance)
        return [score for score in scores if score is not None]

    def _value_fits(self, value: Value, wanted: Type) -> int | None:
        if not isinstance(value, Deferred):
            return self._relate.converts(value_type(value), wanted)
        form = value.expr[0]
        if wanted is None or wanted[0] in ("x", "v") or form not in ("new", "list"):
            return FREE
        if form == "new":
            return FREE if wanted[0] == "c" else None
        return FREE if self._lang.fits_list(wanted, self._index) else None

    def _open_inputs(self, wanted: Type, own: str, bound: Bindings) -> int:
        function = self._index.function_type(wanted)
        if function is None:
            return 99
        return sum(mentions(substitute(p, bound), own) for p in takes(function, 0))

    def _keeps_bounds(
        self,
        member: MemberInfo,
        hit: Hit,
        bound: Bindings,
        declared: list[Type],
        targs: tuple[Type, ...],
    ) -> bool:
        """Whether every type parameter can be inferred and is what it is declared to be."""
        if not member.params:
            return True
        given = {v for t in declared for v in parameters_in(t)}
        for param in member.params:
            if param is None or (not targs and param not in given):
                return False
            t = bound.get(param)
            if t is None:
                continue
            for limit in self._index.bounds(param):
                wanted = substitute(substitute(limit, hit.bindings), bound)
                if self._relate.converts(t, wanted) is None:
                    return False
        return True

    def _can_infer(
        self,
        member: MemberInfo,
        args: Sequence[Argument],
        wanted: list[Type],
        first: Type,
        bound: Bindings,
    ) -> bool:
        """Whether some argument may say what each open type parameter is."""
        said = set(bound) | set(parameters_in(first))
        for arg, t in zip(args, wanted, strict=True):
            value = arg.value
            if value == NULL or (isinstance(value, Deferred) and value.expr[0] == "outvar"):
                continue
            function = self._index.function_type(t) if _is_lambda(value) else None
            if isinstance(value, Deferred) and function is not None:
                # What a lambda takes it is told, unless it writes the types. What it
                # gives it says, unless it only throws.
                params = value.expr[1]
                writes = any(param[1] is not None for param in params or ())
                said.update(v for p in takes(function, 0) if writes for v in parameters_in(p))
                t = None if _only_throws(value) else function[2]
            said.update(parameters_in(t))
        return said.issuperset(member.params)

    # -- Functions as arguments --------------------------------------------

    def _function_fits(
        self, value: Value, wanted: Type, own: str, bound: Bindings, infer: bool
    ) -> Score | None:
        fixed = substitute(wanted, bound)
        function = self._index.function_type(fixed)
        if function is None:
            untyped = fixed is None or fixed[0] == "v" or fixed == self._lang.root
            maybe = untyped or self._lang.may_be_function(fixed)
            return Score(FREE, open=True) if maybe else None
        if isinstance(value, Deferred):
            return self._lambda_fits(value, function, own, bound, infer)
        assert isinstance(value, Group)
        return self._group_fits(value, function, own, bound, infer)

    def _lambda_fits(
        self,
        value: Deferred,
        function: tuple[Any, ...],
        own: str,
        bound: Bindings,
        infer: bool,
    ) -> Score | None:
        params = value.expr[1]
        given = takes(function, len(params or ()))
        if params is not None and len(params) != len(given):
            return None
        if infer:
            self._unify_written(value, given, own, bound)
        returns = substitute(function[2], bound)
        if not self._lang.fits_lambda(value.expr, returns):
            return None
        inputs = tuple(erase(substitute(p, bound), own) for p in given)
        known = None if mentions(returns, own) else returns
        result, has_value = self._reader.lambda_result(value, inputs, known)
        waits, ends = value.expr[4:6]
        unknown = has_value and _is_unknown_result(value, result)
        if returns == self._lang.void:
            return Score(1, result if has_value else self._lang.void, unknown)
        if not has_value and not waits and ends != "never":
            return None
        gives = self._lang.lambda_result(value.expr, result, has_value, returns)
        if infer:
            self._relate.unify(function[2], gives, own, bound)
        wanted, given_type = substitute(function[2], bound), gives
        held = self._lang.awaited(wanted) if waits and has_value else None
        if held is not None and held != self._lang.void:
            # ``Task<Dog>`` is no ``Task<Animal>``, but an async body may return a ``Dog`` for it.
            wanted, given_type = held, result
        fits = self._relate.converts(given_type, wanted)
        return Score(1, gives, unknown) if fits is not None else None

    def _unify_written(
        self, value: Deferred, inputs: tuple[Type, ...], own: str, bound: Bindings
    ) -> None:
        """Bind what the types a lambda writes on its parameters say."""
        for param, wanted in zip(value.expr[1] or (), inputs, strict=False):
            if param[1] is not None:
                written = self._index.resolve(param[1], value.env.at)
                self._relate.unify(wanted, written, own, bound)

    def _group_fits(
        self,
        group: Group,
        function: tuple[Any, ...],
        own: str,
        bound: Bindings,
        infer: bool,
    ) -> Score | None:
        if not group.hits:
            return Score(FREE, open=True)
        fits = self._fitting(group, function, bound, infer)
        first = next(fits, None)
        if first is None:
            return None
        params, id_, gives = first
        if function[1] is None and any(other[-1] != gives for other in fits):
            # Any of them may be the one that is meant.
            return Score(1, open=True)
        if infer:
            self._relate.unify(function[2], gives, own, bound)
            for wanted, taken in zip(takes(function, len(params)), params, strict=True):
                self._relate.unify(wanted, erase(taken, id_), own, bound)
        return Score(1, gives, is_open(gives))

    def _fitting(
        self, group: Group, function: tuple[Any, ...], bound: Bindings, infer: bool
    ) -> Iterator[tuple[list[Type], str, Type]]:
        """The functions of *group* that go as *function*: what each takes, its id, and
        what it gives."""
        returns, void = substitute(function[2], bound), self._lang.void
        for hit in group.hits:
            params = self._own_params(hit, group)
            given = [substitute(p, bound) for p in takes(function, len(params))]
            if not self._can_take(hit, params, given):
                continue
            gives = substitute(self._index.open_return(hit.member), hit.bindings)
            if gives is not None and returns is not None and gives == void and returns != void:
                continue
            if not infer and returns != void and self._relate.converts(gives, returns) is None:
                continue
            yield params, hit.member.id, gives

    def _own_params(self, hit: Hit, group: Group) -> list[Type]:
        """The parameters of *hit* a caller of *group* passes something for."""
        params = [substitute(t, hit.bindings) for t in self._index.signature(hit.member).params]
        bound = hit.member.decl.receiver is not None and value_type(group.receiver) is not None
        return params[1:] if bound else params

    def _can_take(self, hit: Hit, params: list[Type], inputs: list[Type]) -> bool:
        """Whether *hit*, whose parameters are *params*, can be called with *inputs*."""
        if len(params) != len(inputs):
            return False
        pairs = zip(inputs, params, strict=True)
        return bool(hit.member.decl.tparams) or all(
            self._relate.converts(given, taken) is not None for given, taken in pairs
        )

    # -- Which is better ---------------------------------------------------

    def _better(self, a: Candidate, b: Candidate, args: Sequence[Argument]) -> bool:
        """Whether *a* is a better match than *b*. Where one of them wants something that
        was not read, nobody can say."""
        if any(map(is_open, (*a.wanted, *b.wanted))):
            return False
        won = False
        for i, arg in enumerate(args):
            way = self._better_argument(a, b, i, arg.value)
            if way < 0:
                return False
            won = won or way > 0
        if won:
            return True
        if a.receiver_distance != b.receiver_distance:
            return a.receiver_distance < b.receiver_distance
        if not all(map(agrees, a.wanted, b.wanted)):
            return False
        return self._simpler(a, b, len(args))

    def _simpler(self, a: Candidate, b: Candidate, count: int) -> bool:
        """The rules for two candidates whose parameters are the same here."""
        one, two = a.member.decl, b.member.decl
        if bool(one.tparams) != bool(two.tparams):
            return not one.tparams
        if a.spread != b.spread:
            return not a.spread
        unfilled, other = len(one.params) - count, len(two.params) - count
        if a.spread and unfilled != other:
            return unfilled > other
        if (unfilled > 0) != (other > 0):
            return unfilled < other
        pairs = zip(
            self._index.signature(a.member).params,
            self._index.signature(b.member).params,
            strict=False,
        )
        ways = [_more_specific(p, q) for p, q in pairs]
        return any(w > 0 for w in ways) and all(w >= 0 for w in ways)

    def _better_argument(self, a: Candidate, b: Candidate, i: int, value: Value) -> int:
        p, q = erase(a.wanted[i], a.member.id), erase(b.wanted[i], b.member.id)
        if value is None or p is None or q is None:
            return 0
        if isinstance(value, Group) or _is_lambda(value):
            return self._better_function(p, q, a.scores[i], b.scores[i])
        if agrees(p, q):
            return 0
        exact, other = a.scores[i].distance == SAME, b.scores[i].distance == SAME
        if exact != other:
            return 1 if exact else -1
        if isinstance(value, Deferred):
            return 0
        # Whether a value of a type nobody read goes there is open, so it says nothing.
        maybe = FREE in (a.scores[i].distance, b.scores[i].distance)
        return -1 if maybe else self._closer(p, q)

    def _better_function(self, p: Type, q: Type, a: Score, b: Score) -> int:
        """As :meth:`_better_argument` for a function. One with an unknown result rules
        neither of two that want different ones out, so neither wins."""
        f, g = self._index.function_type(p), self._index.function_type(q)
        if f is None or g is None:
            if self._beats_any(f, q, a):
                return 1
            return -1 if f is not None or g is not None else 0
        if paired(f, g) is None or f[2] == g[2]:
            return 0
        return -1 if a.open or b.open else self._better_result(f[2], g[2], a.gives)

    def _better_result(self, r: Type, s: Type, gives: Type) -> int:
        if self._lang.void in (r, s):
            return 1 if s == self._lang.void else -1
        if gives is not None and gives in (r, s):
            return 1 if r == gives else -1
        return self._closer(r, s)

    def _beats_any(self, function: Any, other: Type, score: Score) -> bool:
        """Whether *function*, matched with *score*, is surely better than *other*, which
        does not say what it takes: *other* may be a function too, and an unknown result
        may not fit *function*."""
        if function is None or other is None or other[0] == "x":
            return False
        return not score.open or function[2] == self._lang.void

    def _closer(self, p: Type, q: Type) -> int:
        """1 when *p* converts to *q* and not back: the nearer of the two."""
        up, down = self._relate.converts(p, q), self._relate.converts(q, p)
        if down is None and up not in (None, FREE):
            return 1
        return -1 if up is None and down not in (None, FREE) else 0


def _is_lambda(value: Value) -> bool:
    return isinstance(value, Deferred) and value.expr[0] == "lambda"


def _is_unknown_result(value: Deferred, result: Type) -> bool:
    return is_open(result) and not _only_throws(value)


def _only_throws(value: Deferred) -> bool:
    """Whether calling the lambda never gives a value nor returns."""
    _, _, body, _, _, ends = value.expr
    return ends == "never" or (body is not None and body[0] == "exit")


def _is_unknown(value: Value) -> bool:
    return not isinstance(value, (Group, Deferred)) and is_open(value_type(value))


def _shared(types: list[Type]) -> Type:
    """The type all of *types* are, else None."""
    return types[0] if types and all(t == types[0] for t in types) else None


def _place(params: tuple[Param, ...], args: Sequence[Argument]) -> list[int] | None:
    """The parameter each argument goes to, None when the count or a name does not fit."""
    last = len(params) - 1
    rest = bool(params) and params[last].mode == REST
    names: Mapping[str, int] = {}
    if any(arg.label is not None for arg in args):
        names = {p.name: i for i, p in enumerate(params)}
    elif len(args) > len(params) and not rest:
        return None
    placed: list[int] = []
    for i, arg in enumerate(args):
        if arg.label is not None:
            if arg.label not in names:
                return None
            placed.append(names[arg.label])
        elif i <= last:
            placed.append(i)
        elif rest:
            placed.append(last)
        else:
            return None
    filled = set(placed)
    for i, param in enumerate(params):
        if i not in filled and param.default is None and param.mode != REST:
            return None
    return placed


def _more_specific(p: Type, q: Type) -> int:
    """1 when *p* spells out what *q* leaves to a type parameter, -1 the other way."""
    if p is None or q is None:
        return 0
    if p[0] == "v" or q[0] == "v":
        return int(q[0] == "v") - int(p[0] == "v")
    if p[0] != q[0] or p[0] not in ("c", "a") or (p[0] == "c" and p[1] != q[1]):
        return 0
    pairs = zip(p[2], q[2], strict=False) if p[0] == "c" else ((p[1], q[1]),)
    ways = [_more_specific(x, y) for x, y in pairs]
    if any(w > 0 for w in ways) and all(w >= 0 for w in ways):
        return 1
    return -1 if any(w < 0 for w in ways) and all(w <= 0 for w in ways) else 0
