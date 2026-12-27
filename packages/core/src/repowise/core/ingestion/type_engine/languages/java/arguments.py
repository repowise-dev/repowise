"""Whether type arguments keep a value from where it is wanted.

``List<Integer>`` is no ``List<String>``, so a method that takes the one does not take the
other, and neither does a ``List<Object>`` or a ``List<?>``. An unknown argument, a raw type
and a type parameter of the called method go with everything, a wildcard with what its
bound allows.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from ...index import Index, MemberInfo
from ...types import NO_IMPORT, Type, bound_of
from .known import BOX, OBJECT, boxed

if TYPE_CHECKING:
    from .frontend import Java
    from .reading import JavaReader

_ARITY = re.compile(r"`\d+")


class Arguments:
    """Compares the type arguments of two types whose classes fit already, one of them
    of a parameter of the member *called*."""

    def __init__(self, reader: JavaReader, called: MemberInfo) -> None:
        self._reader = reader
        self._called = called
        self._lang: Java = reader.lang
        self._index: Index = reader.index

    def clash(self, a: Type, p: Type, *, inferred: bool, inside: bool = False) -> bool:
        """Whether *a* surely is no *p* by a type argument of it. *inferred*: the place of
        the value may still change the arguments of *a*. *inside*: they are type arguments
        themselves, where a raw type is no other one."""
        if a is None or p is None or a == p:
            return False
        if p[0] == "a" == a[0] and not {a[1], p[1]} & BOX.keys():
            return self.clash(a[1], p[1], inferred=inferred, inside=inside)
        if p[0] not in ("c", "x") or not p[2]:
            return False
        given = self._as(a, p)
        if given is None or len(given[2]) != len(p[2]):
            return False
        if inside and _is_raw(given) and not _is_raw(p):
            return True
        apart = self._unlike if inferred else self._apart
        return any(map(apart, given[2], p[2]))

    def _as(self, a: Any, p: Any) -> Any:
        """*a* as the class of *p* that it is or derives from."""
        if a[0] == p[0] and _full_name(a) == _full_name(p):
            return a
        chain = self._index.ancestors(a).chain if a[0] == "c" else ()
        name = _full_name(p)
        return next(
            (t for t, _, _ in chain if t is not None and t[0] == p[0] and _full_name(t) == name),
            None,
        )

    def _unlike(self, g: Type, w: Type) -> bool:
        """Whether an argument that is inferred to hold *g*, and may become any type above
        it, can never be *w*."""
        if g is None or w is None or _how(w) == "super":
            return False
        if _how(g) != "exact" or _how(w) in ("raw", "loose"):
            return self._apart(g, w)
        g, w = boxed(bound_of(g)), boxed(bound_of(w))
        return self._is_known(g) and self._is_known(w) and self._is_no(g, w, inferred=True)

    def _apart(self, g: Any, w: Any) -> bool:
        """Whether the argument *g* is surely not what the argument *w* asks for."""
        if g is None or w is None or "raw" in (_how(g), _how(w)):
            return False
        given, wanted = _how(g), _how(w)
        g, w = boxed(bound_of(g)), boxed(bound_of(w))
        if not self._is_known(w):
            return False
        if wanted == "exact" != given != "loose":
            return True
        # A ``? super A`` may be of any type above its bound, a ``? extends A`` of any below.
        if (given, wanted) in (("extends", "super"), ("super", "extends")):
            return wanted == "super" or w != OBJECT
        if wanted == given == "exact":
            return not self._same(g, w)
        if not self._is_known(g):
            return False
        if "loose" in (given, wanted):
            return self._is_no(g, w) and self._is_no(w, g)
        return self._is_no(w, g) if wanted == "super" else self._is_no(g, w)

    def _is_no(self, a: Any, p: Any, *, inferred: bool = False) -> bool:
        """Whether a value of the type *a* is surely none of the type *p*."""
        if p in (a, OBJECT):
            return False
        if a[0] == "v":
            bounds = self._index.bounds(a)
            return all(b is not None and self._is_no(b, p) for b in bounds) and p not in bounds
        if p[0] == "v" or self._lang.reference(a, p, self._index) is None:
            return True
        return self.clash(a, p, inferred=inferred, inside=True)

    def _same(self, g: Any, w: Any) -> bool:
        """Whether *g* and *w* may be one type, down to their type arguments."""
        if g is None or w is None or g == w or "loose" in (_how(g), _how(w)):
            return True
        if "w" in (g[0], w[0]):
            return _how(g) == _how(w) and self._same(g[1], w[1])
        return not self._is_known(g) or not self._is_known(w) or self._same_type(g, w)

    def _same_type(self, g: Any, w: Any) -> bool:
        if g[0] != w[0] or g[0] == "v" or g in BOX or w in BOX:
            # A type of a package may be written where this one was found.
            return {g[0], w[0]} == {"c", "x"} and _full_name(g) == _full_name(w)
        if g[0] == "a":
            return self._same(g[1], w[1])
        return _full_name(g) == _full_name(w) and all(map(self._same, g[2], w[2]))

    def _is_known(self, t: Any) -> bool:
        """Whether *t* is one type: a type parameter is only for the code inside it."""
        if t is None or t[0] == "v":
            return t is not None and self._reader.is_fixed(t, self._called)
        return t[0] in ("c", "a") or (t[0] == "x" and not t[1].startswith(NO_IMPORT))


def _how(t: Any) -> str:
    """Which kind of type argument *t* is."""
    return t[2] if t[0] == "w" else "exact"


def _is_raw(t: Any) -> bool:
    return bool(t[2]) and all(arg is not None and _how(arg) == "raw" for arg in t[2])


def _full_name(t: Any) -> str:
    """By full name, as two modules can declare one type."""
    name: str = t[1].partition("|")[2] if t[0] == "c" else t[1]
    return _ARITY.sub("", name)
