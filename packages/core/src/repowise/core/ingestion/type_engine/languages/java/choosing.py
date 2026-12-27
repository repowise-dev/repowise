"""Which method or constructor a Java call runs.

The language's own steps: the methods that take the arguments as they are, then those
that need a box, then those that take a list of any length; of the first that has any,
the one whose parameters are the most specific. An argument whose type is not known
never decides: where candidates differ there, the choice is refused.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NamedTuple

from ...facts import REST, TRef
from ...index import Index, MemberInfo
from ...relate import FREE, SAME
from ...types import Type, agrees, substitute
from ...values import Deferred, Hit
from .arguments import Arguments
from .known import BOX, BOXING, OBJECT, VOID
from .names import is_library

if TYPE_CHECKING:
    from .frontend import Java
    from .reading import JavaReader

#: How many methods that take the arguments are compared each with each.
_COMPARED = 64
#: Expressions that may stand as a statement, so a lambda of one may give nothing.
_STATEMENTS = frozenset({"call", "new", "inner", "assign", "seq", "update"})


@dataclass(slots=True)
class Candidate:
    """A method that takes the arguments."""

    hit: Hit
    #: Per argument the type of the parameter it goes to, its own type parameters open.
    formals: list[Type]
    scores: list[int]
    #: Whether the last parameter takes the arguments left one by one.
    spread: bool = False

    @property
    def member(self) -> MemberInfo:
        return self.hit.member


class Shape(NamedTuple):
    """What is known of a lambda or a method reference before it has a type."""

    #: Whether its own types are written, so that what it gives says which is better.
    exact: bool
    gives: Type
    #: Whether it gives a value; None where that is not known.
    has_value: bool | None


class Chooser:
    def __init__(self, reader: JavaReader) -> None:
        self._reader = reader
        self._index: Index = reader.index
        self._lang: Java = reader.lang
        self._arguments = Arguments(reader.lang, reader.index)

    def choose(
        self, hits: Sequence[Hit], args: Sequence[Any], targs: tuple[Type, ...] = ()
    ) -> list[Candidate]:
        """The method of *hits* that takes *args*, or the several it could be."""
        self._reader.spend(len(hits))
        own = self.by_count(hits, len(args))
        # Where type arguments leave none, one of them was read wrong: the code compiles.
        for strict in (True, False) if len(own) > 1 else (False,):
            for step in (0, 1, 2):
                fits = [
                    made
                    for hit in own
                    if (made := self._candidate(hit, args, targs, step)) is not None
                    and not (strict and self._clashes(made, args))
                ]
                if fits:
                    return self._most_specific(fits, args) if len(fits) > 1 else fits
        return []

    def _clashes(self, c: Candidate, args: Sequence[Any]) -> bool:
        """Whether a type argument keeps one of *args* from its parameter, or that this
        is a type parameter of the code around, which only a value of that type is."""
        for i, (arg, formal) in enumerate(zip(args, c.formals, strict=True)):
            if formal is None or isinstance(arg, Deferred) or not (formal[0] == "a" or formal[2:3]):
                continue
            t, inferred = self._reader.shallow(arg), self._reader.is_inferred(arg)
            if self._reader.is_fixed(formal, c.member):
                if not inferred and t is not None and t[0] in ("c", "a"):
                    return True
                continue
            ref, before = self._declared(c, i)
            if self._arguments.clash(t, formal, ref, before, inferred=inferred):
                return True
        return False

    def _declared(self, c: Candidate, i: int) -> tuple[TRef, Type]:
        """The parameter that the argument *i* goes to, as written and as declared."""
        params = c.member.decl.params
        at = min(i, len(params) - 1)
        ref, declared = params[at].type, self._index.signature(c.member).params[at]
        if c.spread and at == len(params) - 1:
            ref = ref[1] if ref is not None and ref[0] == "arr" else None
            declared = declared[1] if declared is not None and declared[0] == "a" else None
        # Kotlin and Scala write their wildcards elsewhere, so theirs is not what Java reads.
        path = c.member.place.path
        return ref if is_library(path) or path.endswith(".java") else None, declared

    def by_count(self, hits: Sequence[Hit], count: int) -> Sequence[Hit]:
        """Those of *hits* that take *count* arguments."""
        return self.not_overridden(
            [
                hit
                for hit in hits
                if len(hit.member.decl.params) == count
                or (_takes_rest(hit) and count >= len(hit.member.decl.params) - 1)
            ]
        )

    # -- Which of them count -----------------------------------------------

    def not_overridden(self, hits: Sequence[Hit]) -> Sequence[Hit]:
        """*hits* without a method that a nearer one overrides, those of classes first."""
        if len(hits) < 2:
            return hits
        ordered = sorted(
            hits, key=lambda h: h.member.owner is not None and h.member.owner.kind == "interface"
        )
        kept: list[Hit] = []
        seen: set[tuple[Any, ...]] = set()
        for hit in ordered:
            shape = self._erased_parameters(hit)
            if shape is None or shape not in seen:
                kept.append(hit)
            if shape is not None:
                seen.add(shape)
        return kept

    def _erased_parameters(self, hit: Hit) -> tuple[Any, ...] | None:
        types = self.parameters(hit)
        shape = tuple(self._erased(t) for t in types)
        return None if None in shape else shape

    def parameters(self, hit: Hit) -> list[Type]:
        """What *hit* takes on its receiver."""
        return [substitute(t, hit.bindings) for t in self._index.signature(hit.member).params]

    def _erased(self, t: Type) -> Any:
        """*t* as the running program knows it, None where that is not known."""
        if t is None:
            return None
        if t[0] == "v":
            bounds = self._index.bounds(t)
            return self._erased(bounds[0]) if bounds and bounds[0] != t else self._erased(OBJECT)
        if t[0] == "a":
            inside = self._erased(t[1])
            return ("a", inside) if inside is not None else None
        return t[1].partition("|")[2] if t[0] == "c" else t[1] if t[0] == "x" else None

    # -- Does it take the arguments ----------------------------------------

    def _candidate(
        self, hit: Hit, args: Sequence[Any], targs: tuple[Type, ...], step: int
    ) -> Candidate | None:
        rest = _takes_rest(hit)
        count = len(hit.member.decl.params)
        if step == 2 and not rest:
            return None
        if len(args) != count if step < 2 else len(args) < count - 1:
            return None
        formals = self.parameters(hit)
        if targs and len(targs) == len(hit.member.params):
            given = dict(zip(hit.member.params, targs, strict=True))
            formals = [substitute(t, given) for t in formals]
        if step == 2:
            last = formals.pop()
            inside = last[1] if last is not None and last[0] == "a" else None
            formals += [inside] * (len(args) - count + 1)
        scores: list[int] = []
        for arg, formal in zip(args, formals, strict=True):
            score = self.fits(arg, formal)
            if score is None or (step == 0 and score >= BOXING):
                return None
            scores.append(score)
        return Candidate(hit, formals, scores, step == 2)

    def fits(self, arg: Any, formal: Type) -> int | None:
        """The score of passing *arg* as a *formal*."""
        if not isinstance(arg, Deferred):
            least = self._reader.least(arg)
            if least is not None:
                return self._open_fits(least, formal)
            return self._lang.passes(self._reader.shallow(arg), formal, self._index)
        if arg.expr[0] not in ("lambda", "ref"):
            # A choice between open ones: each arm has to fit.
            arms = (self._reader.argument(arm, arg.env) for arm in _arms(arg.expr))
            scores = [self.fits(arm, formal) for arm in arms]
            return (
                None if None in scores else max((s for s in scores if s is not None), default=FREE)
            )
        if formal is None or formal[0] in ("x", "v"):
            return FREE
        function = self._lang.function(formal, self._index)
        if function is None:
            info = self._index.info(formal)
            unread = info is not None and info.kind == "interface" and self._open(formal)
            return FREE if unread else None
        if arg.expr[0] == "ref":
            return self._reference_fits(arg, function)
        return self._lambda_fits(arg, function)

    def _open_fits(self, least: Type, formal: Type) -> int | None:
        """The score of a value of any type that derives from *least*."""
        score = self._lang.passes(least, formal, self._index)
        if score is not None:
            return max(score, 1)
        info = self._index.info(formal)
        below = self._lang.passes(formal, least, self._index) is not None
        return FREE if below or info is None or info.kind == "interface" else None

    def _open(self, t: Type) -> bool:
        return self._index.ancestors(t).unseen

    def _lambda_fits(self, arg: Deferred, function: tuple[Any, ...]) -> int | None:
        void = function[2] == VOID
        if len(arg.expr[1]) != len(function[1]) or not _ends_as(arg.expr, void):
            return None
        shape = self.shape(arg, function)
        if not shape.exact or arg.expr[5] == "never" or void:
            return 1
        if shape.has_value is False:
            return None
        returns = function[2]
        if shape.has_value and returns is not None and returns[0] == "v":
            return 1
        if shape.has_value is None or shape.gives is None:
            return FREE
        score = self._lang.passes(shape.gives, returns, self._index)
        return None if score is None else 1

    def _reference_fits(self, arg: Deferred, function: tuple[Any, ...]) -> int | None:
        found = self._reader.referred(arg)
        if found is None:
            return FREE
        count = len(function[1])
        if not found.takes(count, self):
            # Of a library type not every member and constructor is known.
            info = self._index.info(found.on)
            return FREE if info is not None and info.library else None
        shape = self.shape(arg, function)
        if shape.exact and shape.has_value is False and function[2] != VOID:
            return None
        if not shape.exact or function[2] == VOID or shape.gives is None:
            return 1
        return None if self._lang.passes(shape.gives, function[2], self._index) is None else 1

    def shape(self, arg: Deferred, function: tuple[Any, ...]) -> Shape:
        """What the lambda or the reference *arg* gives, read without a parameter's help."""
        if arg.expr[0] == "ref":
            return self._reader.reference_shape(arg, len(function[1]))
        _, params, _, _, _, ends = arg.expr
        if any(written is None for _, written in params):
            return Shape(False, None, None)
        gives, has_value = self._reader.trial(arg)
        if gives is None and has_value and ends is None and not self._reader.gives_value(arg):
            return Shape(True, None, None)
        return Shape(True, gives, has_value)

    # -- Which is better ---------------------------------------------------

    def _most_specific(self, fits: list[Candidate], args: Sequence[Any]) -> list[Candidate]:
        self._reader.spend(len(fits))
        first = fits[0]
        for c in fits[1:]:
            if not self._beats(first, c, args):
                first = c
        others = [c for c in fits if c is not first]
        if all(self._beats(first, c, args) and not self._beats(c, first, args) for c in others):
            return [first]
        return fits if len(fits) > _COMPARED else self._unbeaten(fits, args)

    def _unbeaten(self, fits: list[Candidate], args: Sequence[Any]) -> list[Candidate]:
        """Those of *fits* that none of the others surely beats."""
        best = [c for c in fits if not any(o is not c and self._beats(o, c, args) for o in fits)]
        if not best:
            return fits
        if len(best) > 1 and all(self._alike(best[0], c) for c in best[1:]):
            # They take the same: the one that has a body, else any of them.
            real = [c for c in best if "abstract" not in c.member.decl.mods]
            return (real or best)[:1]
        sure = [
            c
            for c in best
            if FREE not in c.scores and all(o is c or self._cannot_beat(o, c, args) for o in best)
        ]
        return sure if len(sure) == 1 else best

    def _cannot_beat(self, a: Candidate, b: Candidate, args: Sequence[Any]) -> bool:
        """Whether *a* is surely not the more specific one. Beside a *b* that surely
        takes the arguments it takes them not, or the call would not compile."""
        for i, arg in enumerate(args):
            p, q = self._bound(a, i), self._bound(b, i)
            if isinstance(arg, Deferred) or p is None or q is None:
                continue
            if self._lang.passes(p, q, self._index) is None:
                return True
        return False

    @staticmethod
    def _alike(a: Candidate, b: Candidate) -> bool:
        return a.formals == b.formals and None not in a.formals

    def _beats(self, a: Candidate, b: Candidate, args: Sequence[Any]) -> bool:
        """Whether *a* is surely the more specific of two that take the arguments."""
        differs = False
        for i, arg in enumerate(args):
            better = self._better_at(a, b, i, arg)
            if better is False:
                return False
            differs = differs or better is True
        if differs:
            return True
        one, two = a.member.decl, b.member.decl
        if len(args) and bool(one.tparams) != bool(two.tparams):
            return not one.tparams
        # With an open list the one that writes more parameters in front of it.
        return len(one.params) > len(two.params)

    def _better_at(self, a: Candidate, b: Candidate, i: int, arg: Any) -> bool | None:
        """Whether the parameter of *a* for *arg* is the better one, None where the two
        are as good."""
        p, q = self._bound(a, i), self._bound(b, i)
        if p == q and p is not None:
            return None
        if a.scores[i] == SAME and p is not None and not isinstance(arg, Deferred):
            # What else takes this very type takes one it derives from.
            return True
        if a.scores[i] == FREE or p is None or q is None:
            return False
        if self._more_specific(p, q):
            return None if self._more_specific(q, p) else True
        return isinstance(arg, Deferred) and self._better_function(p, q, arg)

    def _bound(self, c: Candidate, i: int) -> Type:
        """The parameter's type, one of its own type parameters read as its bound."""
        t = c.formals[i]
        if t is not None and t[0] == "v" and t[1] == c.member.id:
            bounds = self._index.bounds(t)
            return bounds[0] if bounds else OBJECT
        return t

    def _more_specific(self, p: Type, q: Type) -> bool:
        score = self._lang.passes(p, q, self._index)
        return score is not None and score != FREE and score < BOXING

    def _better_function(self, p: Type, q: Type, arg: Deferred) -> bool:
        """Whether the functional interface *p* is the better one for *arg*."""
        f, g = self._lang.function(p, self._index), self._lang.function(q, self._index)
        if f is None or g is None or arg.expr[0] not in ("lambda", "ref"):
            return False
        shape = self.shape(arg, f)
        if not shape.exact or not all(map(agrees, f[1], g[1])):
            return False
        if VOID in (f[2], g[2]):
            return bool(g[2] == VOID)
        if (f[2] in BOX) != (g[2] in BOX):
            return shape.gives is not None and (shape.gives in BOX) == (f[2] in BOX)
        return self._more_specific(f[2], g[2])


def _takes_rest(hit: Hit) -> bool:
    params = hit.member.decl.params
    return bool(params) and params[-1].mode == REST


def _ends_as(expr: Any, void: bool) -> bool:
    """Whether the body of the lambda *expr* ends as a function that gives nothing (*void*)
    or a value has to."""
    _, _, body, block, _, ends = expr
    if block:
        return ends == "never" or (ends == "value") != void
    return not void or (body is not None and body[0] in _STATEMENTS)


def _arms(expr: Any) -> Iterator[Any]:
    if expr[0] == "choice":
        yield from expr[2]
    else:
        yield expr
