"""Reads expressions whose lowering has settled which definitions reach each name.

:mod:`.walk` reads a body statement by statement and keeps what each variable holds. A
language where a name changes its type as the code runs (assigned again, tested, bound
on one branch) is lowered the other way: every definition stands in a table, and a use
of a name is ``("use", numbers)``, the definitions that reach it there. Nothing is read
until a call needs it, and then once. The forms::

    ("use", numbers)                  any of these definitions
    ("loop", before, after)           a name at the head of a loop: what came in, or what
                                      a turn of the loop left
    ("narrow", expr, test, truth)     *expr* where *test* came out as *truth*
    ("slice", definitions, expr)      *expr* with a table of its own, for a header

A value is a :data:`~.types.Type`: classes and functions are types here (``y``, ``b``).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any

from .evaluate import Evaluator
from .facts import Expr
from .frontend import Place
from .types import MAX_UNION, NULL, Type, union

#: Turns a loop is read for before what it holds counts as unknown.
_MAX_TURNS = 4

#: A value no run of the code can have here: what a loop holds before its first turn.
NEVER: Type = ("u", ())


def arms(t: Type) -> tuple[Type, ...]:
    """The types a value of *t* may have, one by one."""
    if t is not None and t[0] == "u":
        held: tuple[Type, ...] = t[1]
        return held
    return (t,)


def join(types: Iterable[Type]) -> Type:
    """What a value is that has any one of *types*: unknown with one unknown among
    them, :data:`NEVER` with none."""
    flat: set[Type] = set()
    for t in types:
        if t is None:
            return None
        if t[0] == "u":
            flat.update(t[1])
        else:
            flat.add(t)
    if len(flat) == 1:
        return next(iter(flat))
    if not flat:
        return NEVER
    return None if len(flat) > MAX_UNION else union(flat)


class Frame:
    """One table of definitions, and what was read of it so far."""

    __slots__ = ("assumed", "at", "defs", "given", "known", "open")

    def __init__(self, at: Place, defs: Sequence[Expr] = (), given: Any = None) -> None:
        self.at = at
        self.defs = defs
        #: What the caller of the function hands in, in the language's own form.
        self.given = given
        #: Values by definition number, and by identity for a :func:`kept` expression.
        #: A layer above the first holds for a trial alone.
        self.known: list[dict[Any, Type]] = [{}]
        #: Definitions that count as something else while a trial lasts.
        self.assumed: Mapping[int, Type] = {}
        self.open: set[int] = set()

    @contextmanager
    def trial(self, fixed: Mapping[int, Type]) -> Iterator[dict[Any, Type]]:
        """Read on with the definitions in *fixed* set. Gives what is learnt meanwhile."""
        outer, self.assumed = self.assumed, {**self.assumed, **fixed}
        learnt: dict[Any, Type] = {}
        self.known.append(learnt)
        try:
            yield learnt
        finally:
            self.known.pop()
            self.assumed = outer

    @contextmanager
    def turn(self, number: int, held: Type) -> Iterator[dict[Any, Type]]:
        """A :meth:`trial` of one turn of the loop *number*. What is being read outside it
        may wait for this loop, so here, where the loop is set, it is read anew."""
        reading, self.open = self.open, set()
        try:
            with self.trial({number: held}) as learnt:
                yield learnt
        finally:
            self.open = reading


Reader = Callable[[Any, Any, Frame, Type], Type]


def kept(reader: Reader) -> Reader:
    """A form that a call site shares with the definition it stands in: read once."""

    def read(self: Any, expr: Any, env: Frame, wanted: Type) -> Type:
        key = id(expr)
        for layer in reversed(env.known):
            if key in layer:
                return layer[key]
        t = env.known[-1][key] = reader(self, expr, env, wanted)
        return t

    return read


class Definitions(Evaluator):
    """An :class:`~.evaluate.Evaluator` of settled definitions."""

    def subclass(self, t: Type, of: Type) -> bool | None:
        """Whether every *t* is an *of* where the code runs, None for not known."""
        raise NotImplementedError

    def narrowed(self, held: Type, test: Any, truth: bool, env: Frame) -> Type:
        """What *held* is once *test*, in the language's own form, came out as *truth*."""
        raise NotImplementedError

    # -- Definitions -------------------------------------------------------

    def _read_use(self, expr: Any, env: Frame, _wanted: Type) -> Type:
        numbers = expr[1]
        if len(numbers) == 1:
            return self._definition(numbers[0], env)
        return join([self._definition(number, env) for number in numbers])

    def _read_slice(self, expr: Any, env: Frame, _wanted: Type) -> Type:
        return self.read(expr[2], Frame(env.at, expr[1], env.given))  # type: ignore[return-value]

    def _read_narrow(self, expr: Any, env: Frame, _wanted: Type) -> Type:
        return self.narrowed(self.value(expr[1], env), expr[2], expr[3], env)

    def _definition(self, number: int, env: Frame) -> Type:
        if number in env.assumed:
            return env.assumed[number]
        for layer in reversed(env.known):
            if number in layer:
                return layer[number]
        if number in env.open:
            return None
        env.open.add(number)
        try:
            expr = env.defs[number]
            looped = expr is not None and expr[0] == "loop"
            t = self._loop(number, expr, env) if looped else self.value(expr, env)
        finally:
            env.open.discard(number)
        env.known[-1][number] = t
        return t

    def _loop(self, number: int, expr: Any, env: Frame) -> Type:
        """What a name holds at the head of a loop: read again until a turn of the loop
        gives nothing new."""
        held = self.value(expr[1], env)
        for _ in range(_MAX_TURNS):
            if held is None:
                return None
            with env.turn(number, held) as learnt:
                after = join([held, self.value(expr[2], env)])
            if after == held:
                env.known[-1].update(learnt)
                return held
            held = after
        return None

    # -- Narrowing ---------------------------------------------------------

    def tested(self, held: Type, wanted: Sequence[Type] | None, truth: bool) -> Type:
        """*held* where a test for any of the classes *wanted* came out as *truth*. None
        for *wanted* is a test of something unread."""
        if wanted is None:
            return None if truth else held
        if not truth:
            if held is None:
                return None
            return join([a for a in arms(held) if not any(self.subclass(a, w) for w in wanted)])
        if held is None or held == NEVER:
            return join(wanted)
        kept_: list[Type] = []
        for arm in arms(held):
            if arm == NULL:
                continue
            for one in wanted:
                if self.subclass(arm, one):
                    kept_.append(arm)
                    break
                if self.subclass(one, arm) is not False:
                    kept_.append(one)
        return join(kept_) if kept_ else join(wanted)
