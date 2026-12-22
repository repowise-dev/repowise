"""Whether a value of one type can go where another is wanted, and what that fixes."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from .frontend import UNDECIDED
from .index import Index
from .types import Type, agrees, erase, mentions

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
        if a[0] == "v":
            return self._from_parameter(a, p)
        if a[0] == "f" or p[0] == "f":
            return self._functions(a, p)
        if a[0] == "t" and p[0] == "t":
            return self._all(a[1], p[1]) if len(a[1]) == len(p[1]) else None
        if p[0] == "x" and a[0] in ("t", "a"):
            return FREE
        if p[0] == "a":
            return self._to_array(a, p)
        if a[0] == "t":
            return None
        return self._through_ancestors(a, p)

    def _all(self, given: tuple[Type, ...], wanted: tuple[Type, ...]) -> int | None:
        worst = SAME
        for a, p in zip(given, wanted, strict=True):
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
            return FREE if other is not None and other[0] == "x" else None
        if len(given[1]) != len(wanted[1]):
            return None
        takes, gives = self._all(wanted[1], given[1]), self.converts(given[2], wanted[2])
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
        info = self.index.info(t)
        if info is not None:
            return info.kind in ("struct", "enum") or "struct" in info.mods
        return t is not None and t[0] == "t"

    def _through_ancestors(self, a: tuple[Any, ...], p: tuple[Any, ...]) -> int | None:
        chain, unseen, unknown = self.index.ancestors(a)
        for found, _, depth in chain:
            if found is None or found[0] != p[0] or not _same_name(found, p):
                continue
            if agrees(found, p):
                return depth
            if self._varies(found, p):
                return depth + 1
        given, wanted = self.index.info(a), self.index.info(p)
        if unknown:
            return FREE
        outside = wanted is None or wanted.library
        if given is None and a[0] != "a":
            return FREE if outside else self._by_operator(a, p)
        if unseen and outside and given is not None and not given.library:
            return FREE
        return self._by_operator(a, p)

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
            self.index.log.ask(("member", info.key, "implicit"))
            for member in info.members.get("implicit", ()):
                params, given = self.index.signature(member)
                if not params or given is None or given[0] != p[0] or not _same_name(given, p):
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
        if p[0] == "a" and a[0] == "a":
            self.unify(p[1], a[1], owner, bound)
        elif p[0] == "t" and a[0] == "t" and len(a[1]) == len(p[1]):
            for wanted, given in zip(p[1], a[1], strict=True):
                self.unify(wanted, given, owner, bound)
        elif p[0] == "c" and a[0] != "f":
            seen = self.index.as_ancestor(a, p[1])
            if seen is not None and seen[0] is not None:
                for wanted, given in zip(p[2], seen[0][2], strict=False):
                    self.unify(wanted, given, owner, bound)
                return
        self._unify_functions(p, a, owner, bound)

    def _unify_functions(self, p: Type, a: Type, owner: str, bound: Bindings) -> None:
        wanted, given = self.index.function_type(p), self.index.function_type(a)
        if wanted is None or given is None or len(wanted[1]) != len(given[1]):
            return
        for inner, outer in zip(wanted[1], given[1], strict=True):
            self.unify(inner, outer, owner, bound)
        self.unify(wanted[2], given[2], owner, bound)


def _same_name(a: tuple[Any, ...], b: tuple[Any, ...]) -> bool:
    """Whether two types are one, where an outside one may be known by its last name."""
    if a[1] == b[1]:
        return True
    if a[0] != "x" or b[0] != "x" or ("." in a[1] and "." in b[1]):
        return False
    return bool(a[1].rpartition(".")[2] == b[1].rpartition(".")[2])
