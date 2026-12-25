"""Whether a value of one type can go where another is wanted, and what that fixes."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from typing import Any

from .frontend import UNDECIDED
from .index import Ancestor, Index
from .types import NO_IMPORT, Type, agrees, erase, mentions, paired, union

#: Scores of a conversion: 0 is the same type, a higher one is farther. ``FREE`` fits
#: because nothing is known against it, and says nothing about the match.
SAME = 0
TO_ROOT = 20
BY_OPERATOR = 15
FREE = 50

Bindings = dict[Any, Type]


class Relations:
    """The relations between types inside one member."""

    def __init__(self, index: Index, rigid: Collection[str]) -> None:
        self.index = index
        self.lang = index.lang
        #: The owners of the type parameters in scope. They stand for one unknown but
        #: fixed type, where any other one is still to be inferred.
        self.rigid = rigid

    # -- Conversion --------------------------------------------------------

    def converts(self, a: Type, p: Type) -> int | None:
        """The score of passing an *a* where a *p* is wanted, None when it cannot be."""
        if a is None or p is None:
            return FREE
        if a == p:
            return SAME
        special = self.lang.converts(a, p, self)
        if special != UNDECIDED:
            return special
        if a[0] == "n":
            return 1
        if p[0] == "v":
            if p[1] not in self.rigid:
                return FREE
            return 1 if a[0] == "v" and p in self.index.bounds(a) else None
        if p == self.lang.root:
            return TO_ROOT
        return self._from_parameter(a, p) if a[0] == "v" else self._by_form(a, p)

    def _by_form(self, a: tuple[Any, ...], p: tuple[Any, ...]) -> int | None:
        if a[0] == "u" or p[0] == "u":
            return self._of_union(a, p)
        if a[0] == "f" or p[0] == "f":
            return self._functions(a, p)
        if a[0] == "t" and p[0] == "t":
            return self._all(zip(a[1], p[1], strict=True)) if len(a[1]) == len(p[1]) else None
        if p[0] == "x" and a[0] in ("t", "a"):
            return FREE
        if p[0] == "a":
            return self._to_array(a, p)
        if a[0] == "t":
            return None
        return self._through_ancestors(a, p)

    def _of_union(self, a: tuple[Any, ...], p: tuple[Any, ...]) -> int | None:
        """Every arm of *a* has to go, and it may go to any arm of *p*."""
        if a[0] == "u":
            return self._all((arm, p) for arm in a[1])
        scores = [score for arm in p[1] if (score := self.converts(a, arm)) is not None]
        return min(scores) if scores else None

    def _all(self, pairs: Iterable[tuple[Type, Type]]) -> int | None:
        worst = SAME
        for a, p in pairs:
            score = self.converts(a, p)
            if score is None:
                return None
            worst = max(worst, score)
        return worst

    def _from_parameter(self, a: tuple[Any, ...], p: Type) -> int | None:
        scores = [self.converts(bound, p) for bound in self.index.bounds(a)]
        fitting = [score for score in scores if score is not None]
        if fitting:
            return min(fitting) + 1
        return None if a[1] in self.rigid else FREE

    def _functions(self, a: Type, p: Type) -> int | None:
        given, wanted = self.index.function_type(a), self.index.function_type(p)
        if given is None or wanted is None:
            other = p if given is not None else a
            maybe = other is not None and other[0] == "x" and self.lang.may_be_function(other)
            return FREE if maybe else None
        pairs = paired(wanted, given)
        if pairs is None:
            return None
        takes, gives = self._all(pairs), self.converts(given[2], wanted[2])
        return None if takes is None or gives is None else min(1, max(takes, gives))

    def _to_array(self, a: tuple[Any, ...], p: tuple[Any, ...]) -> int | None:
        if a[0] != "a":
            return FREE if a[0] == "x" else None
        if agrees(a[1], p[1]):
            return SAME
        return self.reference(a[1], p[1])

    def reference(self, a: Type, p: Type) -> int | None:
        """As :meth:`converts` where only an identity-preserving conversion counts."""
        if self.is_value_type(a) or self.is_value_type(p):
            return None
        return None if self.converts(a, p) is None else 1

    def is_value_type(self, t: Type) -> bool:
        return self.lang.is_value_type(t, self.index)

    def _through_ancestors(self, a: tuple[Any, ...], p: tuple[Any, ...]) -> int | None:
        chain, unseen, unknown, _ = self.index.ancestors(a)
        distance = self._upward(chain, p)
        if distance is not None:
            return distance
        given, wanted = self.index.info(a), self.index.info(p)
        if unknown:
            return FREE
        outside = wanted is None or wanted.library
        if given is None and a[0] != "a":
            return FREE if outside else self._by_operator(a, p)
        if unseen and outside and given is not None and not given.library:
            return FREE
        return self._by_operator(a, p)

    def _upward(self, chain: tuple[Ancestor, ...], p: tuple[Any, ...]) -> int | None:
        """How far up *chain* a *p* is, one more where only its variance makes it one."""
        for found, _, depth in chain:
            if found is None or found[0] != p[0] or not same_name(found, p):
                continue
            if agrees(found, p):
                return depth
            if self._varies(found, p):
                return depth + 1
        return None

    def _varies(self, a: tuple[Any, ...], p: tuple[Any, ...]) -> bool:
        """Whether an *a* is a *p* by the variance of its type parameters."""
        info = self.index.info(p)
        ways = info.fragments[0].decl.variance if info is not None else ()
        ways = ("",) * (len(p[2]) - len(ways)) + ways
        for given, wanted, way in zip(a[2], p[2], ways, strict=False):
            if agrees(given, wanted):
                continue
            pair = (given, wanted) if way == "out" else (wanted, given)
            if not way or self.reference(*pair) is None:
                return False
        return True

    def _by_operator(self, a: tuple[Any, ...], p: tuple[Any, ...]) -> int | None:
        """A conversion one of the two types declares."""
        around = [(info, False) for _, info, _ in self.index.ancestors(a).chain]
        for info, by_target in (*around, (self.index.info(p), True)):
            if info is None:
                continue
            for member in self.lang.conversions(info, self.index):
                params, given = self.index.signature(member)
                if not params or given is None or given[0] != p[0] or not same_name(given, p):
                    continue
                taken = erase(params[0], info.key)
                derives = by_target and taken is not None and taken[0] == "c"
                up = derives or not by_target
                if agrees(taken, a) or (up and self._is_above(taken, a)):
                    return BY_OPERATOR
        return None

    def _is_above(self, t: Type, a: Type) -> bool:
        """Whether *a* is or derives from the class *t*."""
        return t is not None and t[0] == "c" and self.index.as_ancestor(a, t[1]) is not None

    # -- Inference ---------------------------------------------------------

    def unify(self, p: Type, a: Type, owner: str, bound: Bindings) -> None:
        """Bind the type parameters of *owner* in *p* from the argument type *a*."""
        if p is None or a is None or a[0] == "n":
            return
        if p[0] == "v":
            if p[1] == owner:
                before = bound.get(p)
                if before is None or self.converts(before, a) not in (None, FREE):
                    bound[p] = a
            return
        if not mentions(p, owner):
            return
        if p[0] == "u":
            return self._unify_union(p, a, owner, bound)
        pairs = self._aligned(p, a)
        if pairs is None:
            return self._unify_functions(p, a, owner, bound)
        for wanted, given in pairs:
            self.unify(wanted, given, owner, bound)

    def _unify_union(self, p: tuple[Any, ...], a: Type, owner: str, bound: Bindings) -> None:
        """What the plain arms of *p* do not take goes to the one that is open."""
        plain = [arm for arm in p[1] if not mentions(arm, owner)]
        open_ = [arm for arm in p[1] if mentions(arm, owner)]
        given = a[1] if a is not None and a[0] == "u" else (a,)
        left = [arm for arm in given if arm not in plain]
        if len(open_) == 1 and left:
            self.unify(open_[0], union(left), owner, bound)

    def _aligned(self, p: tuple[Any, ...], a: tuple[Any, ...]) -> Iterable[Any] | None:
        """The parts of *p* beside those of *a* they stand for, None where *a* has none."""
        if p[0] == "a" and a[0] == "a":
            return ((p[1], a[1]),)
        if p[0] == "t" and a[0] == "t" and len(a[1]) == len(p[1]):
            return zip(p[1], a[1], strict=True)
        seen = self.index.as_ancestor(a, p[1]) if p[0] == "c" and a[0] != "f" else None
        if seen is None or seen[0] is None:
            return None
        return zip(p[2], seen[0][2], strict=False)

    def _unify_functions(self, p: Type, a: Type, owner: str, bound: Bindings) -> None:
        wanted, given = self.index.function_type(p), self.index.function_type(a)
        pairs = paired(wanted, given) if wanted is not None and given is not None else None
        if wanted is None or given is None or pairs is None:
            return
        for inner, outer in pairs:
            self.unify(inner, outer, owner, bound)
        self.unify(wanted[2], given[2], owner, bound)


def same_name(a: tuple[Any, ...], b: tuple[Any, ...]) -> bool:
    """Whether two types are one, where an outside one may be known by its last name."""
    if a[1] == b[1]:
        return True
    if a[0] != "x" or b[0] != "x":
        return False
    one, other = a[1].removeprefix(NO_IMPORT), b[1].removeprefix(NO_IMPORT)
    if "." in one and "." in other:
        return bool(one == other)
    return bool(one.rpartition(".")[2] == other.rpartition(".")[2])
