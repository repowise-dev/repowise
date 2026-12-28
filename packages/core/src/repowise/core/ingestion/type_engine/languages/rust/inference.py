"""The types of one body that later code decides: ``Vec::new()`` holds what is pushed.

Such a type is a variable, ``("v", "?", number)``, until something fixes it. What a type
parameter must be (``I: IntoIterator<Item = T>``, ``F: Fn(A) -> B``) waits with the
variable that stands for it, and fixes others once that is known.
"""

from __future__ import annotations

from typing import Any

from ...types import NULL, Type, parts, rebuilt, substitute
from .traits import Traits, is_variable

#: The impls that led to a bound, each with the type it was used for.
Trail = frozenset[tuple[str, Type]]

#: A body with more variables than this has its bounds used only as they are written.
_MAX_VARIABLES = 5000


class _Bound(dict[Any, Type]):
    """What each variable stands for, followed to its end."""

    def get(self, t: Any, default: Any = None) -> Any:
        if t not in self:
            return default
        return substitute(self[t], self)


class Inference:
    def __init__(self, traits: Traits) -> None:
        self._traits = traits
        self._bound = _Bound()
        self._count = 0
        #: Variables with a bound that has not been used yet.
        self._waiting: list[tuple[Type, Type, Trail]] = []
        self._changed = False

    def fresh(self) -> Type:
        self._count += 1
        return ("v", "?", self._count)

    def filled(self, t: Type) -> Type:
        """*t* with a variable for each part the source leaves out."""
        if t is None:
            return self.fresh()
        if t[0] in ("c", "a", "t", "f") and any(True for _ in parts(t)):
            return rebuilt(t, self.filled)
        return t

    def needs(self, variable: Type, bound: Type, trail: Trail = frozenset()) -> None:
        """*variable* has the trait or is the function *bound*."""
        if bound is not None and bound[0] in ("c", "f"):
            self._waiting.append((variable, bound, trail))
            self._changed = True

    # -- What is known -----------------------------------------------------

    def _shallow(self, t: Type) -> Type:
        while t is not None and t in self._bound:
            t = self._bound[t]
        return t

    def full(self, t: Type) -> Type:
        """*t* with all that is known by now."""
        if t is None or (t[0] in ("c", "x") and not t[2]):
            return t
        return self._traits.settled(substitute(t, self._bound))

    def known(self, t: Type) -> Type:
        """*t*, the waiting bounds used where it is still open."""
        t = self.full(t)
        if t is not None and (is_variable(t) or t[0] == "p") and self._changed:
            self.settle()
            t = self.full(t)
        return t

    def function(self, t: Type) -> Type:
        """The function type *t* is or must be, None where it is none."""
        t = self.full(t)
        if t is not None and t[0] == "f":
            return t
        if t is None or not is_variable(t):
            return None
        held = (bound for variable, bound, _ in self._waiting if self._shallow(variable) == t)
        found = next((b for b in held if b is not None and b[0] == "f"), None)
        return self.full(found)

    def settle(self) -> None:
        """Use every bound whose variable is known by now."""
        while self._changed:
            self._changed = False
            waiting, self._waiting = self._waiting, []
            for variable, bound, trail in waiting:
                t = self.full(variable)
                assert bound is not None
                if t is None or t == NULL:
                    continue
                if is_variable(t) or t[0] == "p":
                    self._waiting.append((variable, bound, trail))
                elif bound[0] == "f":
                    self.unify(t, bound)
                else:
                    self._fulfil(t, bound, trail)

    def _fulfil(self, t: Type, bound: Type, trail: Trail) -> None:
        """Learn from the one impl that gives *t* the trait *bound*."""
        assert bound is not None
        ways = [
            (impl, fixed)
            for impl, fixed in self._traits.ways(t, bound[1])
            if self._traits.match(
                self._traits.trait_of(impl.info), bound, impl.info.key, dict(fixed)
            )
        ]
        ways = [way for way in ways if not way[0].is_blanket] or ways
        if len(ways) != 1:
            if not ways:
                self.unify(self._traits.implements(t, bound[1]), bound)
            return
        impl, fixed = ways[0]
        used = (impl.info.key, t)
        if used in trail:
            # ``impl<S: Service> Service for &mut S`` asks for what it gives.
            return
        left = [p for p in impl.info.params if fixed.get(p) is None]
        if left and self._count < _MAX_VARIABLES:
            # ``impl<A, V: FromIterator<A>> FromIterator<Option<A>> for Option<V>``
            fixed = {**fixed, **{p: self.fresh() for p in left}}
            for param in impl.info.params:
                for needed in self._traits.declared_bounds(param):
                    self.needs(fixed[param], substitute(needed, fixed), trail | {used})
        self.unify(self._traits.settled(substitute(self._traits.trait_of(impl.info), fixed)), bound)

    # -- Learning ----------------------------------------------------------

    def unify(self, a: Type, b: Type) -> bool:
        """Make *a* and *b* one type. What does not fit is left as it is."""
        a, b = self._shallow(a), self._shallow(b)
        if a is not None and b is not None and "p" in (a[0], b[0]):
            a, b = self.full(a), self.full(b)
        if a is None or b is None or a in (b, NULL) or b == NULL:
            return True
        if is_variable(a):
            return self._bind(a, b)
        if is_variable(b):
            return self._bind(b, a)
        if "p" in (a[0], b[0]):
            return True
        return self._same_form(a, b)

    def _same_form(self, a: tuple[Any, ...], b: tuple[Any, ...]) -> bool:
        """Two types that are no variable: of one name, their parts made one."""
        if a[0] != b[0] or (a[0] in ("c", "x", "v") and a[1:3:2] != b[1:3:2]):
            return False
        if a[0] == "v":
            return bool(a == b)
        left, right = tuple(parts(a)), tuple(parts(b))
        if len(left) != len(right):
            return a[0] == "x"
        return all([self.unify(x, y) for x, y in zip(left, right, strict=True)])

    def _bind(self, variable: Type, t: Type) -> bool:
        full = substitute(t, self._bound)
        if full == variable:
            return True
        if full is None or _mentions(full, variable):
            return False
        self._bound[variable] = full
        self._changed = True
        return True

    def coerce(self, given: Type, wanted: Type) -> None:
        """A *given* goes where a *wanted* is asked for: as it is, as what it points to,
        or as a trait object."""
        if given is None or wanted is None:
            return
        given, wanted = self._shallow(given), self._shallow(wanted)
        if given is None or wanted is None or given in (NULL, wanted):
            return
        if is_variable(given) or is_variable(wanted) or given[0] == wanted[0] == "f":
            self.unify(given, wanted)
            return
        # A named type is another one under another name, any other form is told by itself.
        known_by = 2 if wanted[0] in ("c", "x") else 1
        for step in self._traits.steps(self.full(given)):
            if step is not None and step[:known_by] == wanted[:known_by]:
                self.unify(step, wanted)
                return
        if wanted[0] == "c":
            self.unify(self._traits.implements(self.full(given), wanted[1]), wanted)


def _mentions(t: Type, variable: Type) -> bool:
    return t == variable or any(_mentions(part, variable) for part in parts(t))
