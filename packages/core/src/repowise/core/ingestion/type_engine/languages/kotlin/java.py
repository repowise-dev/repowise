"""What Kotlin sees of a Java file: the facts of its declarations, in Kotlin's types.

A type Kotlin sees as another one, or whose name nothing in the repo has, stays unread.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from ...facts import REST, Bound, Header, Member, Param, TRef, TypeDecl, segments
from ...neighbours import NEIGHBOUR

_PRIMITIVES = {
    name: name.capitalize()
    for name in ("boolean", "byte", "char", "short", "int", "long", "float", "double")
}
#: What Kotlin calls the types every Java file names without an import.
_ALWAYS = {
    **_PRIMITIVES,
    **{name: name for name in ("Boolean", "Byte", "Short", "Long", "Float", "Double", "String")},
    **{"Integer": "Int", "Character": "Char", "Object": "Any", "void": "Unit"},
}
#: Kotlin has its own types for many of these (``java.util.List``).
_SEEN_AS_OTHERS = ("java.lang.", "java.util.", "kotlin.")
_COLLECTIONS = {
    f"java.util.{name}": f"kotlin.collections.Mutable{name}"
    for name in ("Collection", "List", "Set", "Map", "Iterator")
}
#: The modifiers of the Java lowering that say as much in Kotlin.
_KEPT = ("static", "abstract", "private")


def java_header(header: Header, declared: Collection[str]) -> Header:
    """What the Java file with the facts *header* declares. *declared*: the names of the
    repo's types."""
    imports = {}
    seen = []
    for member in header.members:
        _, full, static = member.value or ("", "", True)
        if not static:
            seen.append(member._replace(value=("import", full)))
            if member.name != "*":
                imports[member.name] = full
    reader = _Reader(header, imports, declared)
    kept = [i for i, t in enumerate(header.types) if not reader.is_local(i)]
    place = {old: new for new, old in enumerate(kept)}
    return Header(tuple(reader.type(i, place) for i in kept), tuple(seen))


def _element(param: Param) -> TRef:
    """The type of *param*, for ``T...`` that of one argument."""
    t = param.type
    return t[1] if param.mode == REST and t is not None and t[0] == "arr" else t


class _Reader:
    def __init__(self, header: Header, imports: dict[str, str], declared: Collection[str]) -> None:
        self._types = header.types
        self._imports = imports
        self._declared = declared
        #: Whether the file has ``import java.util.*``.
        self._utilities = any(m.name == "*" and m.value[1] == "java.util" for m in header.members)

    def is_local(self, at: int | None) -> bool:
        """Whether the type stands in a body, where Kotlin does not see it."""
        while at is not None:
            if "local" in self._types[at].mods:
                return True
            at = self._types[at].outer
        return False

    def type(self, at: int, place: dict[int, int]) -> TypeDecl:
        decl = self._types[at]
        open_ = frozenset(self._parameters(at))
        nested = decl.outer is not None and "static" not in decl.mods
        mods = [NEIGHBOUR]
        if nested:
            mods.append("inner")
        if decl.kind == "interface":
            mods.append("fun")
        # Every class has the root above it, which says nothing of what is unread.
        bases = [b for b in decl.bases if b is not None and b[1] != "java.lang.Object"]
        return decl._replace(
            kind="class" if decl.kind == "record" else decl.kind,
            outer=place[decl.outer] if decl.outer is not None else None,
            mods=tuple(mods),
            bounds=self._bounds(decl.bounds, open_),
            bases=tuple(self.ref(b, open_, base=True) for b in bases),
            members=tuple(self._member(m, open_) for m in decl.members if "implied" not in m.mods),
        )

    def _parameters(self, at: int | None) -> tuple[str, ...]:
        """The type parameters in scope in the type."""
        names: tuple[str, ...] = ()
        while at is not None:
            names += self._types[at].tparams
            at = self._types[at].outer
        return names

    def _bounds(self, bounds: tuple[Bound, ...], open_: frozenset[str]) -> tuple[Bound, ...]:
        return tuple(b._replace(type=self.ref(b.type, open_)) for b in bounds)

    def _member(self, member: Member, open_: frozenset[str]) -> Member:
        open_ |= frozenset(member.tparams)
        return member._replace(
            # An argument cannot name a parameter of Java.
            params=tuple(
                Param(f"p{i}", self.ref(_element(p), open_), p.mode)
                for i, p in enumerate(member.params)
            ),
            bounds=self._bounds(member.bounds, open_),
            ret=self.ref(member.ret, open_),
            mods=tuple(m for m in member.mods if m in _KEPT),
            body=None,
        )

    def _array(self, inside: TRef, open_: frozenset[str]) -> TRef:
        if inside is not None and inside[0] == "n" and inside[1] in _PRIMITIVES:
            return ("n", f"kotlin.{_PRIMITIVES[inside[1]]}Array", (), None)
        return ("n", "kotlin.Array", (self.ref(inside, open_),), None)

    def _own_name(self, name: str, full: str) -> str | None:
        """Kotlin's own type for one of Java's library, None for every other type."""
        if name not in self._imports:
            known = _ALWAYS.get(name.removeprefix("java.lang."))
            if known is not None:
                return f"kotlin.{known}"
        return _COLLECTIONS.get(full)

    def _full_name(self, first: str) -> str:
        full = self._imports.get(first, first)
        if full == first and self._utilities and first not in self._declared:
            return f"java.util.{first}"
        return full

    def _is_told(self, first: str, qualified: bool) -> bool:
        """Whether something says what a type that begins with the name *first* is."""
        return (
            first in self._imports or first in self._declared or (qualified and first.islower())
        )

    def _other(self, t: Any, open_: frozenset[str]) -> TRef:
        """A type that is no name: an array, or a wildcard, which is read as its bound."""
        if t[0] == "arr":
            return self._array(t[1], open_)
        return self.ref(t[1], open_) if t[0] == "wild" else None

    def ref(self, t: TRef, open_: frozenset[str], *, base: bool = False) -> TRef:
        """*t* in Kotlin's words, None where they are not known. *base*: under its own
        full name then, since a type derives from it all the same."""
        if t is None or t[0] == "self":
            return t
        if t[0] != "n":
            return self._other(t, open_)
        parts = segments(t)
        first = parts[0][1]
        if len(parts) == 1 and first in open_:
            return t
        full = self._full_name(first)
        own = self._own_name(first, full) if len(parts) == 1 else None
        if own is not None:
            args = tuple(self.ref(a, open_) for a in t[2]) if full in _COLLECTIONS else ()
            return ("n", own, args, None)
        if full.startswith(_SEEN_AS_OTHERS) or not self._is_told(first, len(parts) > 1):
            return ("n", full, (), None) if base else None
        made: TRef = None
        for _, name, args, _ in parts:
            made = ("n", name, tuple(self.ref(a, open_) for a in args), made)
        return made
