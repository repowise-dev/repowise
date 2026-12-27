"""What a name of a Java file means outside its bodies: packages, imports and types.

A type is found by its full name. Several files can declare one full name (two modules,
a test's copy): the nearest one is meant, which :data:`Rank` says.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from ...facts import TRef
from ...frontend import LIBRARY, Place
from ...index import Index, MemberInfo, TypeInfo
from ...types import NO_IMPORT, Type, bound_of, substitute
from ...values import TypeName, Value
from .known import OBJECT, PRIMITIVES

#: How far what the second path declares is from the code of the first one, None where
#: that code is built without it.
Rank = Callable[[str, str], int | None]

_LANGUAGE = "java.lang"


def full_name(info: TypeInfo) -> str:
    """``a.b.Outer.Inner``, the same in every file that declares it."""
    parts = [info.name]
    while info.outer is not None:
        info = info.outer
        parts.append(info.name)
    return ".".join(filter(None, (info.space, *reversed(parts))))


def outermost(info: TypeInfo) -> TypeInfo:
    while info.outer is not None:
        info = info.outer
    return info


def is_seen(info: TypeInfo, space: str, around: TypeInfo | None) -> bool:
    """Whether code of the package *space*, inside *around*, may name the type *info*."""
    if info.library or not info.mods.isdisjoint(("public", "made")):
        return True
    if not path_of(info).endswith(".java"):
        return True
    if "private" in info.mods:
        return around is not None and outermost(info) is outermost(around)
    if info.outer is not None and info.outer.kind in ("interface", "annotation"):
        return True
    return "protected" in info.mods or info.space == space


def nested(info: TypeInfo, name: str) -> TypeInfo | None:
    """The type *name* that *info* itself holds."""
    return next((t for (held, _), t in info.nested.items() if held == name), None)


class Names:
    def __init__(self, rank: Rank) -> None:
        self._rank = rank
        self._types: dict[str, list[TypeInfo]] | None = None
        self._spaces: frozenset[str] | None = None

    # -- Declarations --------------------------------------------------------

    def _named(self, name: str, index: Index) -> Sequence[TypeInfo]:
        """Every type of a simple name, whatever its number of type parameters."""
        index.log.ask(("type", name))
        if self._types is None:
            self._types = {}
            for (held, _), infos in index.named.each():
                self._types.setdefault(held, []).extend(infos)
        return self._types.get(name, ())

    def is_package(self, name: str, index: Index) -> bool:
        """Whether *name* is a package that has a type read, or the start of one."""
        if self._spaces is None:
            spaces: set[str] = set()
            for info in index.types.values():
                space = info.space
                while space and space not in spaces:
                    spaces.add(space)
                    space = space.rpartition(".")[0]
            self._spaces = frozenset(spaces)
        return name in self._spaces

    def of_full_name(self, full: str, path: str, index: Index) -> TypeInfo | None:
        """The type *full* as the file *path* sees it."""

        def compute() -> tuple[TypeInfo | None]:
            around, _, name = full.rpartition(".")
            far = [
                (self._far(path, t), t) for t in self._named(name, index) if full_name(t) == full
            ]
            same = [(rank, i) for i, (rank, _) in enumerate(far) if rank is not None]
            if same:
                return (far[min(same)[1]][1],)
            # Named through a class that inherits it.
            outer = self.of_full_name(around, path, index) if around else None
            return (self.inherited(outer, name, index) if outer is not None else None,)

        return index.answer_in(path, ("java named", path, full), compute, (None,))[0]

    def _far(self, path: str, info: TypeInfo) -> tuple[int, str] | None:
        other = info.fragments[0].path
        # What the repo declares comes before the bundled signatures of the same type.
        far = -1 if other == path else 1 << 30 if info.library else self._rank(path, other)
        return None if far is None else (far, other)

    @staticmethod
    def inherited(info: TypeInfo, name: str, index: Index) -> TypeInfo | None:
        """The type *name* inside *info* or one it derives from."""
        index.log.ask(("type", name))
        found = nested(info, name)
        if found is not None or not any(f.decl.bases for f in info.fragments):
            return found
        for _, above, _ in index.ancestors(index.instance(info)).chain[1:]:
            found = nested(above, name) if above is not None else None
            if found is not None and is_seen(found, info.space, info):
                return found
        return None

    # -- What a file sees ----------------------------------------------------

    def imports(self, path: str, name: str, index: Index) -> Iterable[tuple[str, bool]]:
        """The full names that the imports of *path* give as *name*, and whether each is
        static. ``*``: the packages and types imported whole."""
        for member in index.exported(path, name):
            if member.decl.value is not None:
                _, full, static = member.decl.value
                yield full, static

    def type(self, name: str, targs: tuple[Type, ...], at: Place, index: Index) -> Type:
        """The type a simple *name* means at *at*; one outside the repo by the best name
        that is known for it."""
        if name in at.params:
            return at.params[name]
        if name in PRIMITIVES:
            return PRIMITIVES[name]
        around = self._around(name, at, index)
        if around is not None:
            return applied(around, targs, index, at)

        def compute() -> Any:
            return self._in_file(name, at.path, at.space, index)

        found = index.answer_in(at.path, ("java scope", at.path, name), compute, None)
        if isinstance(found, TypeInfo):
            return applied(found, targs, index, at)
        return ("x", found or f"{NO_IMPORT}{name}", targs)

    def _around(self, name: str, at: Place, index: Index) -> TypeInfo | None:
        """The type *name* that is one of those around *at*, or stands in one."""
        owner = at.owner
        while owner is not None:
            if owner.name == name:
                return owner
            found = self.inherited(owner, name, index)
            if found is not None:
                return found
            owner = owner.outer
        return None

    def _in_file(self, name: str, path: str, space: str, index: Index) -> Any:
        """The type, or the full name of one outside, that *name* means in the file."""
        outside = None
        for full, static in self.imports(path, name, index):
            found = self.of_full_name(full, path, index)
            if found is not None:
                return found
            outside = outside or (None if static else full)
        if outside is not None:
            return outside
        if not self._named(name, index):
            return None
        found = self.of_full_name(f"{space}.{name}" if space else name, path, index)
        if found is not None:
            return found
        return self._by_wildcard(name, path, space, index)

    def _by_wildcard(self, name: str, path: str, space: str, index: Index) -> TypeInfo | None:
        for around, static in (*self.imports(path, "*", index), (_LANGUAGE, False)):
            found = self.of_full_name(f"{around}.{name}", path, index)
            if found is None or not is_seen(found, space, None):
                continue
            if static:
                if found.library or "static" in found.mods:
                    return found
            elif not found.library or around != space:
                return found
        return None

    def qualified(self, ref: tuple[Any, ...], targs: Any, at: Place, index: Index) -> Type:
        """The type ``a.b.Outer.Inner`` means."""
        parts: list[tuple[str, tuple[Type, ...]]] = [(ref[1], targs)]
        before = ref[3]
        while before is not None and before[0] == "n":
            parts.append((before[1], arguments_at(before[2], at, index)))
            before = before[3]
        parts.reverse()
        first = parts[0][0]
        outer = self._starts(first, at, index)
        for count, (name, given) in enumerate(parts):
            if count == 0:
                if outer is not None:
                    outer = self.type(first, given, at, index)
                continue
            info = index.info(outer)
            if info is not None:
                inner = self.inherited(info, name, index)
                if inner is None:
                    return None
                outer = applied(inner, given, index, at, outer)
            elif outer is not None and outer[0] == "x":
                outer = ("x", f"{outer[1]}.{name}", given)
            else:
                full = ".".join(part for part, _ in parts[: count + 1])
                found = self.of_full_name(full, at.path, index)
                if found is not None:
                    outer = applied(found, given, index, at)
        if outer is None:
            return ("x", ".".join(part for part, _ in parts), targs)
        return outer

    def _starts(self, name: str, at: Place, index: Index) -> Type:
        """The type that *name* in front of a dot is, None for the start of a package."""
        t = self.type(name, (), at, index)
        unread = t is not None and t[0] == "x" and t[1].startswith(NO_IMPORT)
        if unread and (name[:1].islower() or self.is_package(name, index)):
            return None
        return t

    # -- Members a file imports ----------------------------------------------

    def static_members(self, name: str, at: Place, index: Index) -> tuple[list[Type], bool]:
        """The types whose static member *name* is in scope by an import, those of an
        import that names it before the rest, and whether nobody read one of them."""
        held, unread = self._holders(self.imports(at.path, name, index), at, index, cut=True)
        if held or unread:
            return held, unread
        return self._holders(self.imports(at.path, "*", index), at, index, cut=False)

    def _holders(
        self, imports: Iterable[tuple[str, bool]], at: Place, index: Index, *, cut: bool
    ) -> tuple[list[Type], bool]:
        held: list[Type] = []
        unread = False
        for full, static in imports:
            if static:
                around = full.rpartition(".")[0] if cut else full
                info = self.of_full_name(around, at.path, index)
                if info is None:
                    unread = True
                else:
                    held.append(index.instance(info))
                    # Not every member of a bundled type is known.
                    unread = unread or info.library
        return held, unread


def _is_open(t: Any) -> bool:
    return t is not None and t[0] == "w" and t[1] == OBJECT


def arguments_at(written: Iterable[TRef], at: Place, index: Index) -> tuple[Type, ...]:
    """The type arguments *written* at *at*. Kotlin and Scala say elsewhere whether one is
    a wildcard."""
    read = tuple([index.resolve(ref, at) for ref in written])
    if at.path.endswith(".java") or is_library(at.path):
        return read
    return tuple(t if t is None or t[0] == "w" else ("w", t, "loose") for t in read)


def handed(t: Type) -> Type:
    """The type of a value that is handed out as the type argument *t*."""
    return OBJECT if t is not None and t[0] == "w" and t[2] == "super" else bound_of(t)


def taken(t: Type, bindings: Mapping[Any, Type]) -> Type:
    """What a function gets for its parameter of the type *t*: for a ``? super X`` an ``X``."""
    made = bindings.get(t) if t is not None and t[0] == "v" else None
    return handed(made[1]) if made is not None and made[0] == "w" else substitute(t, bindings)


def applied(
    info: TypeInfo, targs: tuple[Type, ...], index: Index, at: Place, outer: Type = None
) -> Type:
    """An instance of *info* with the type arguments *targs*. One written without them is
    raw. Raw or open (``?``), an argument with a bound is its own parameter, whose members
    are those of the bound."""
    params = index.parameters(info)
    if not params:
        return ("c", info.key, ())
    around = params[: len(params) - len(info.params)]
    fixed = outer[2] if outer is not None and outer[0] == "c" else ()
    if len(fixed) != len(around):
        # Inside the outer type its own parameters are meant.
        fixed = tuple(p if p is not None and at.params.get(p[2]) == p else None for p in around)
    if not targs or len(targs) != len(info.params):
        targs = (None if targs else ("w", OBJECT, "raw"),) * len(info.params)
    if any(_is_open(t) for t in targs):
        bounded = {b.param for f in info.fragments for b in f.decl.bounds}
        targs = tuple(
            ("w", p, t[2]) if _is_open(t) and p is not None and p[2] in bounded else t
            for t, p in zip(targs, info.params, strict=True)
        )
    return ("c", info.key, fixed + targs)


def resource(outside: str, name: str) -> Value:
    """What *name* is in the class ``R`` that an Android build writes, *outside* being
    that class (then a kind of resource) or one of its kinds (then a number of one, or
    the numbers of a ``styleable``)."""
    around, _, last = outside.removeprefix(NO_IMPORT).rpartition(".")
    if last == "R":
        return TypeName(("x", f"{outside}.{name}", ()))
    if around.rpartition(".")[2] != "R":
        return None
    number = PRIMITIVES["int"]
    return ("a", number) if last == "styleable" and "_" not in name else number


def view_binding(t: Any, name: str) -> Type:
    """What the method *name* of a view binding gives, a class that an Android build writes
    for each layout."""
    around, _, last = t[1].rpartition(".")
    if t[0] != "x" or not last.endswith("Binding") or not around.endswith(".databinding"):
        return None
    if name == "getRoot":
        return ("c", f"{LIBRARY}|android.view.View", ())
    return t if name in ("bind", "inflate") else None


def path_of(found: MemberInfo | TypeInfo) -> str:
    return found.fragments[0].path if isinstance(found, TypeInfo) else found.place.path


def is_library(path: str) -> bool:
    return path.startswith(LIBRARY)
