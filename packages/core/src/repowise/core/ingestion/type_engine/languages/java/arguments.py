"""Whether type arguments keep a value from where it is wanted.

``List<Integer>`` is no ``List<String>``, so a method that takes the one does not take the
other. Only what is known rules a method out: an unknown argument, a raw type and a type
parameter go with everything, a wildcard with what its bound allows.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from ...facts import TRef
from ...index import Index
from ...types import NO_IMPORT, Type
from .known import BOX, OBJECT, boxed

if TYPE_CHECKING:
    from .frontend import Java

_ARITY = re.compile(r"`\d+")


class Arguments:
    """Compares the type arguments of two types whose classes fit already."""

    def __init__(self, lang: Java, index: Index) -> None:
        self._lang = lang
        self._index = index

    def clash(
        self, a: Type, p: Type, written: TRef = None, declared: Type = None, *, inferred: bool
    ) -> bool:
        """Whether *a* surely is no *p* by a type argument of it.

        *written* and *declared* are *p* in the source and before the receiver settled its
        type parameters. What came in by the receiver may have been a wildcard there, so it
        rules out only what is unrelated. *inferred*: the place of the value may still
        change the arguments of *a*.
        """
        if a is None or p is None or a == p:
            return False
        if declared is None or declared[0] != p[0]:
            written = declared = None
        if p[0] == "a":
            return self._elements_clash(a, p, written, declared, inferred)
        if p[0] not in ("c", "x") or not p[2]:
            return False
        given = self._as(a, p)
        if given is None or len(given[2]) != len(p[2]):
            return False
        count = len(p[2])
        refs = _written_arguments(written, count)
        open_ = declared[2] if declared is not None and len(declared[2]) == count else p[2]
        return any(
            self._apart(g, w, ref, d, inferred)
            for g, w, ref, d in zip(given[2], p[2], refs, open_, strict=False)
        )

    def _elements_clash(
        self, a: Any, p: Any, written: TRef, declared: Type, inferred: bool
    ) -> bool:
        if a[0] != "a" or a[1] in BOX or p[1] in BOX:
            return False
        if written is None or written[0] != "arr" or declared is None:
            return self.clash(a[1], p[1], inferred=inferred)
        return self.clash(a[1], p[1], written[1], declared[1], inferred=inferred)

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

    def _apart(self, g: Type, w: Type, ref: TRef, declared: Type, inferred: bool) -> bool:
        """Whether the argument *g* is surely not what the argument *w* asks for."""
        g, w = boxed(g), boxed(w)
        # ``Object`` is also how a raw type and an open wildcard are read.
        if g in (w, OBJECT) or not _is_known(g) or not _is_known(w):
            return False
        if declared is not None and declared[0] == "v":
            ref = declared = None
        if inferred or ref is None:
            told = not inferred or (self._is_class(g) and self._is_class(w))
            return (told and self._unrelated(g, w)) or self.clash(g, w, inferred=inferred)
        return self._misses(g, w, ref, declared)

    def _misses(self, g: Any, w: Any, ref: Any, declared: Type) -> bool:
        """Whether *g* is not the *w* written as *ref*: another type, or outside the bound."""
        if ref[0] != "wild":
            return self._differs(g, w) or self.clash(g, w, ref, declared, inferred=False)
        if ref[2] == "super":
            return self._lang.reference(w, g, self._index) is None
        fits = self._lang.reference(g, w, self._index) is not None
        return not fits or self.clash(g, w, ref[1], declared, inferred=False)

    def _differs(self, g: Any, w: Any) -> bool:
        """Whether two arguments without a wildcard are of two classes."""
        if g[0] == "a" and w[0] == "a":
            if g[1] in BOX or w[1] in BOX:
                return bool(g[1] != w[1] and None not in (g[1], w[1]))
            return _is_known(g[1]) and _is_known(w[1]) and self._differs(g[1], w[1])
        return "a" in (g[0], w[0]) or _full_name(g) != _full_name(w)

    def _unrelated(self, g: Type, w: Type) -> bool:
        return (
            self._lang.reference(g, w, self._index) is None
            and self._lang.reference(w, g, self._index) is None
        )

    def _is_class(self, t: Any) -> bool:
        """Whether *t* is no interface: a value can be of two unrelated ones."""
        info = self._index.info(t)
        return t[0] == "a" or (info is not None and info.kind != "interface")


def _written_arguments(written: TRef, count: int) -> tuple[TRef, ...]:
    refs: tuple[TRef, ...] = ()
    if written is not None and written[0] == "n":
        refs = written[2]
    # Those of the types around it stand in front and are not written.
    return (None,) * (count - len(refs)) + refs


def _is_known(t: Type) -> bool:
    return t is not None and (
        t[0] in ("c", "a") or (t[0] == "x" and not t[1].startswith(NO_IMPORT))
    )


def _full_name(t: Any) -> str:
    """By full name, as two modules can declare one type."""
    name: str = t[1].partition("|")[2] if t[0] == "c" else t[1]
    return _ARITY.sub("", name)
