"""What Java sees of a Kotlin file: the facts of its declarations, in Java's types.

A file's own functions are static members of a class named after it, a property is a pair
of methods, and a companion's members can be static ones of the class around it. What a
Java compiler would refuse to call is not told apart: no code that builds has it.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterator
from typing import Any

from ...facts import REST, Header, Member, Param, TRef, TypeDecl, segments
from ...neighbours import EITHER

_PRIMITIVES = {
    name.capitalize(): name
    for name in ("boolean", "byte", "char", "short", "int", "long", "float", "double")
}
_BOXES = {
    **{name: f"java.lang.{name}" for name in _PRIMITIVES},
    **{"Char": "java.lang.Character", "Int": "java.lang.Integer"},
}
_LANGUAGE = ("String", "CharSequence", "Comparable", "Iterable", "Throwable", "Number", "Enum")
_COLLECTIONS = ("Collection", "List", "Set", "Map", "Iterator", "ListIterator")
#: What Java calls the types every Kotlin file names without an import.
_ALWAYS = {
    **{name: f"java.lang.{name}" for name in _LANGUAGE},
    **{name: f"java.util.{name}" for name in _COLLECTIONS},
    **{f"Mutable{name}": f"java.util.{name}" for name in _COLLECTIONS},
    **{"Any": "java.lang.Object", "Unit": "void", "MutableIterable": "java.lang.Iterable"},
    **{name: f"java.util.{name}" for name in ("ArrayList", "HashMap", "HashSet")},
    **{f"Linked{name}": f"java.util.Linked{name}" for name in ("HashMap", "HashSet")},
    **{
        name: f"java.lang.{name}"
        for name in ("Exception", "RuntimeException", "Error", "IllegalArgumentException")
    },
}
_KEPT = ("static", "abstract", "private", "protected")
_FUNCTIONS = frozenset({"function", "constructor"})
_BEAN = re.compile(r"is[^a-z]")


def kotlin_header(path: str, header: Header, declared: Collection[str]) -> Header:
    """What the Kotlin file *path* with the facts *header* declares. *declared*: the
    names of the repo's types."""
    imports = {m.name: m.value[1] for m in header.members if m.value and m.name != "*"}
    reader = _Reader(path, header, imports, declared)
    kept = [i for i, t in enumerate(header.types) if reader.is_seen(i)]
    place = {old: new for new, old in enumerate(kept)}
    members = tuple(
        m._replace(value=("import", m.value[1], False)) for m in header.members if m.value
    )
    return Header(tuple(reader.type(i, place) for i in kept), members)


class _Reader:
    def __init__(
        self, path: str, header: Header, imports: dict[str, str], declared: Collection[str]
    ) -> None:
        stem = path.rpartition("/")[2].partition(".")[0]
        #: The class of what the file declares outside a type.
        self._facade = re.sub(r"\W", "_", f"{stem[:1].upper()}{stem[1:]}Kt")
        self._types = header.types
        self._imports = imports
        self._declared = declared

    def is_seen(self, at: int | None) -> bool:
        while at is not None:
            decl = self._types[at]
            hidden = decl.name.startswith("<") and decl.kind != "package"
            if hidden or "local" in decl.mods or decl.kind == "typealias":
                return False
            at = decl.outer
        return True

    def type(self, at: int, place: dict[int, int]) -> TypeDecl:
        decl = self._types[at]
        open_ = frozenset(self._parameters(at))
        single = decl.kind in ("object", "companion", "package")
        members = [m for one in decl.members for m in self._member(one, open_, single)]
        if decl.kind == "object":
            members.append(Member("INSTANCE", "field", ret=("self",), mods=("static",)))
        for other in self._types if decl.kind != "package" else ():
            if other.kind == "companion" and other.outer == at:
                own = ("n", other.name, (), None)
                members.append(Member(other.name, "field", ret=own, mods=("static",)))
                for one in other.members:
                    if one.kind != "constructor":
                        members += self._member(one, open_, True, static=True)
        inner = "inner" in decl.mods
        return decl._replace(
            name=self._facade if decl.kind == "package" else decl.name,
            kind=decl.kind if decl.kind in ("interface", "enum") else "class",
            outer=place[decl.outer] if decl.outer is not None else None,
            mods=("public",) if inner or decl.outer is None else ("public", "static"),
            bounds=tuple(b._replace(type=self.ref(b.type, open_)) for b in decl.bounds),
            bases=tuple(self.ref(b, open_, base=True) for b in decl.bases),
            members=tuple(members),
        )

    def _parameters(self, at: int | None) -> tuple[str, ...]:
        """The type parameters in scope in the type."""
        names: tuple[str, ...] = ()
        while at is not None:
            names += self._types[at].tparams
            at = self._types[at].outer
        return names

    def _member(
        self, member: Member, open_: frozenset[str], single: bool, *, static: bool = False
    ) -> Iterator[Member]:
        open_ |= frozenset(member.tparams)
        mods = ("public", *(m for m in member.mods if m in _KEPT))
        if "private" in mods or "protected" in mods:
            mods = mods[1:]
        if static:
            mods += ("static",)
        elif single:
            mods += (EITHER,)
        ret = self.ref(member.ret, open_)
        if member.kind == "property":
            yield member._replace(kind="field", ret=ret, mods=mods, body=None, value=None)
            if "entry" not in member.mods:
                yield from self._accessors(member, ret, mods)
        elif member.kind in _FUNCTIONS:
            made = member._replace(
                kind="constructor" if member.kind == "constructor" else "method",
                params=self._parameters_of(member, open_),
                bounds=tuple(b._replace(type=self.ref(b.type, open_)) for b in member.bounds),
                ret=ret,
                mods=mods,
                receiver=None,
                body=None,
                value=None,
            )
            yield made
            # ``@JvmOverloads``: one more for each default, left out from the last on.
            left = [i for i, p in enumerate(member.params) if p.default is not None]
            for first in range(len(left)):
                out = set(left[first:])
                yield made._replace(
                    params=tuple(p for i, p in enumerate(made.params) if i not in out)
                )

    @staticmethod
    def _accessors(member: Member, ret: TRef, mods: tuple[str, ...]) -> Iterator[Member]:
        """The methods of a property. They are no symbols: what they give is known."""
        name = member.name
        bean = bool(_BEAN.match(name))
        upper = name[:1].upper() + name[1:]
        getter, setter = (name, f"set{name[2:]}") if bean else (f"get{upper}", f"set{upper}")
        this = tuple(Param("this", None) for _ in range(member.receiver is not None))
        yield Member(getter, "method", this, ret=ret, mods=mods)
        value = (*this, Param("value", ret))
        yield Member(setter, "method", value, ret=("n", "void", (), None), mods=mods)

    def _parameters_of(self, member: Member, open_: frozenset[str]) -> tuple[Param, ...]:
        params = [
            Param(p.name, ("arr", t) if p.mode == REST else t, REST if p.mode == REST else None)
            for p in member.params
            for t in (self.ref(p.type, open_),)
        ]
        if "suspend" in member.mods:
            params.append(Param("continuation"))
        return tuple(params)

    def ref(self, t: TRef, open_: frozenset[str], *, base: bool = False) -> TRef:
        """*t* in Java's words, None where they are not known. *base*: under its own name
        then, since a type derives from it all the same."""
        if t is None or t[0] == "self":
            return t
        if t[0] != "n":
            return None
        parts = segments(t)
        first = parts[0][1]
        if len(parts) == 1 and first in open_:
            return t
        if first not in self._imports and first not in self._declared:
            built_in = self._built_in(t, open_) if len(parts) == 1 else None
            if built_in is not None:
                return built_in
            if len(parts) == 1 or not first[:1].islower():
                return ("n", first, (), None) if base else None
        made: TRef = None
        for part in parts:
            made = ("n", part[1], self._arguments(part, open_), made)
        return made

    def _built_in(self, t: Any, open_: frozenset[str]) -> TRef:
        """The type of Kotlin itself that *t* names, None when it is none of them."""
        known = t[1].removeprefix("kotlin.").removeprefix("collections.")
        if known in _PRIMITIVES:
            return ("n", _PRIMITIVES[known], (), None)
        if known == "Array":
            return ("arr", self._argument(t[2][0], open_) if t[2] else None)
        if known.endswith("Array") and known[:-5] in _PRIMITIVES:
            return ("arr", ("n", _PRIMITIVES[known[:-5]], (), None))
        if known in _ALWAYS:
            return ("n", _ALWAYS[known], self._arguments(t, open_), None)
        return None

    def _arguments(self, t: tuple, open_: frozenset[str]) -> tuple[TRef, ...]:
        return tuple(self._argument(a, open_) for a in t[2])

    def _argument(self, t: TRef, open_: frozenset[str]) -> TRef:
        """A type argument: never a primitive type."""
        made = self.ref(t, open_)
        if made is not None and made[0] == "n" and made[3] is None:
            for name, primitive in _PRIMITIVES.items():
                if made[1] == primitive:
                    return ("n", _BOXES[name], (), None)
        return made
