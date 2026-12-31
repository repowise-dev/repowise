"""Java: how its types relate, and what its declarations are for."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from itertools import repeat
from typing import TYPE_CHECKING, Any

from ...engine import TypeEngine
from ...facts import Expr, Header, TRef
from ...frontend import LIBRARY, Place
from ...index import Ancestors, Index, MemberInfo, TypeInfo
from ...relate import FREE, SAME, TO_ROOT, Relations
from ...types import NO_IMPORT, NULL, Type, bound_of, substitute
from ...values import TypeName, Value
from .known import (
    BOOLEAN,
    BOX,
    BOXING,
    EXCEPTION,
    FINAL,
    ITERABLE,
    OBJECT,
    OF_ARRAYS,
    UNBOX,
    VOID,
    WIDER,
)
from .names import Names, Rank, applied, arguments_at, handed, is_library, taken
from .reading import JavaReader

if TYPE_CHECKING:
    from ...evaluate import Evaluator

#: What an instance of the type around it goes without.
_STATIC_KINDS = frozenset({"interface", "enum", "record"})
#: More classes than one derives from.
_DEEPEST = 64
#: The members of ``Object``, which every value has, with their numbers of parameters.
UNIVERSAL = {
    "equals": (1,),
    "getClass": (0,),
    "hashCode": (0,),
    "notify": (0,),
    "notifyAll": (0,),
    "toString": (0,),
    "wait": (0, 1, 2),
}


def java_engine(
    library: Mapping[str, Header],
    files: Mapping[str, bytes],
    neighbours: Iterable[tuple[str, Header]],
    rank: Rank,
) -> TypeEngine:
    """The engine of a repo's Java *files*. *neighbours*: its files in other languages
    of the JVM."""
    stubs = [(f"{LIBRARY}{name}", header) for name, header in library.items()]
    return TypeEngine(
        Java(Names(rank)),
        Header(),
        files.items(),
        # Every file keeps its own declarations: which of two of one name is meant is
        # asked where a name is read.
        lambda path: LIBRARY if is_library(path) else path,
        [*stubs, *neighbours],
    )


class Java:
    root: Type = OBJECT
    void: Type = VOID
    truth: Type = BOOLEAN
    indexer = ""
    adder = ""

    def __init__(self, names: Names) -> None:
        self.names = names

    def reader(self, index: Index, member: MemberInfo) -> JavaReader:
        return JavaReader(index, member, self)

    # -- Names -------------------------------------------------------------

    def called(self, names: set[str]) -> Iterable[str]:
        return names

    def spelled(self, info: TypeInfo) -> str:
        return info.name

    def type_named(self, ref: tuple[Any, ...], at: Place, index: Index) -> Type:
        _, name, written, before = ref
        targs = arguments_at(written, at, index)
        if before is not None:
            return self.names.qualified(ref, targs, at, index)
        if "." in name:
            info = self.names.of_full_name(name, at.path, index)
            return applied(info, targs, index, at) if info else ("x", name, targs)
        return self.names.type(name, targs, at, index)

    def type_of(self, ref: TRef, at: Place, index: Index) -> Type:
        if ref is not None and ref[0] == "wild":
            bound = index.resolve(ref[1], at)
            return bound if ref[2] == "super" and bound == OBJECT else ("w", bound, ref[2])
        if ref is not None and ref[0] == "union":
            read = [index.resolve(one, at) for one in ref[1]]
            # What of a package is caught among others: one that nobody read.
            outside = (t for t in read if t is not None and t[0] == "x")
            return self.joined(read, index) or next(outside, None)
        return None

    def lookup(self, name: str, targs: tuple[Type, ...], at: Place, index: Index) -> Value:
        t = self.names.type(name, targs, at, index)
        return TypeName(t) if t is not None else None

    def within(
        self, space: str, name: str, targs: tuple[Type, ...], at: Place, index: Index
    ) -> Value:
        return None

    def member_imports(self, at: Place, index: Index) -> tuple[Type, ...]:
        return ()

    def aliased(self, ref: tuple[Any, ...], at: Place, index: Index) -> Value:
        return None

    def visible(self, extension: MemberInfo, at: Place, index: Index) -> bool:
        return True

    # -- What a type declares ----------------------------------------------

    def optional(self, t: Type, index: Index) -> Type:
        return t

    def type_parameters(self, info: TypeInfo, index: Index) -> tuple[Type, ...]:
        if info.outer is None or info.kind in _STATIC_KINDS or "static" in info.mods:
            return info.params
        return self.type_parameters(info.outer, index) + info.params

    def parameter_type(self, member: MemberInfo, position: int, index: Index) -> Type:
        return None

    def ancestors(self, t: Type, index: Index) -> Ancestors | None:
        if t is None or (t not in BOX and t[0] != "i"):
            return None
        if t[0] != "i":
            return Ancestors((), False)
        held = [index.ancestors(part) for part in t[1]]
        chain = tuple(dict.fromkeys(ancestor for one in held for ancestor in one.chain))
        unseen = any(one.unseen for one in held)
        return Ancestors(chain, unseen, any(one.unknown for one in held), 0 if unseen else None)

    def constructors(self, info: TypeInfo, index: Index) -> Sequence[MemberInfo]:
        return index.own(info, ".ctor")

    def conversions(self, info: TypeInfo, index: Index) -> Sequence[MemberInfo]:
        return ()

    def is_value_type(self, t: Type, index: Index) -> bool:
        return t in BOX

    def undeclared(self, t: Type, name: str, index: Index) -> Value:
        return None

    def taken_apart(self, t: Type, count: int, index: Index) -> tuple[Type, ...] | None:
        """The components of a record."""
        info = index.info(t)
        if info is None or t is None or info.kind != "record":
            return None
        held = [
            m
            for m in info.fragments[0].decl.members
            if m.kind == "field" and "static" not in m.mods
        ]
        if len(held) != count:
            return None
        found = (index.members(t, m.name).hits for m in held)
        return tuple(
            next((index.value_of(h) for h in hits if h.member.is_value), None) for hits in found
        )

    def captured(self, member: MemberInfo, index: Index) -> Mapping[str, Type]:
        return {}

    def distinct(self, members: Sequence[MemberInfo]) -> Sequence[MemberInfo]:
        return members

    def array_bases(self, elem: Type) -> tuple[Type, ...]:
        return (OBJECT, *OF_ARRAYS)

    # -- What its types are for --------------------------------------------

    def function(self, t: Type, index: Index) -> tuple[Any, ...] | None:
        """The function type of the interface *t*, None when it is not a functional one
        or that is not known."""
        if t is None or t[0] not in ("c", "i"):
            return None
        if t[0] == "i":
            return next((f for part in t[1] if (f := self.function(part, index))), None)

        def compute() -> tuple[Any]:
            info = index.info(t)
            if info is None or info.kind != "interface":
                return (None,)
            seen: set[tuple[str, int]] = set()
            found: list[Any] = []
            for at, owner, _ in index.ancestors(t).chain:
                if owner is None or at is None:
                    return (None,)
                fixed = index.bindings(owner, at)
                for name in tuple(index.names(owner)):
                    for member in index.own(owner, name):
                        key = (name, len(member.decl.params))
                        if not member.is_function or member.static or key in seen:
                            continue
                        seen.add(key)
                        if "abstract" in member.decl.mods and key[1] not in UNIVERSAL.get(name, ()):
                            found.append((member, fixed))
            return (self._as_function(*found[0], index) if len(found) == 1 else None,)

        return index.answer(("java function", t), compute, (None,))[0]

    @staticmethod
    def _as_function(member: MemberInfo, fixed: Any, index: Index) -> tuple[Any, ...]:
        params, ret = index.signature(member)
        return (
            "f",
            tuple(taken(p, fixed) for p in params),
            substitute(ret, fixed),
            False,
            None,
        )

    def callable_member(self, info: TypeInfo, index: Index) -> MemberInfo | None:
        return None

    def unwrapped(self, t: Type) -> Type:
        return t

    def awaited(self, t: Type) -> Type:
        return None

    def element(self, t: Type, index: Index) -> Type:
        if t is not None and t[0] == "a":
            inside: Type = t[1]
            return inside
        seen = index.as_ancestor(t, ITERABLE) if t is not None else None
        if seen is not None and seen[0] is not None:
            return handed(seen[0][2][0])
        return None

    def receiver(self, t: Type, name: str) -> Type:
        return t

    def may_have(
        self, t: Type, name: str, arguments: int | None, index: Index, *, static: bool = False
    ) -> bool:
        return False

    def may_be_function(self, t: Type) -> bool:
        return t is None or t[0] == "x"

    def is_universal(self, name: str, arguments: int | None = None) -> bool:
        counts = UNIVERSAL.get(name)
        return counts is not None and (arguments is None or arguments in counts)

    def fits_constant(self, value: int, p: Type, index: Index) -> int | None:
        return None

    def fits_lambda(self, expr: tuple[Any, ...], wanted: Type) -> bool:
        return True

    def fits_list(self, t: Type, index: Index) -> bool:
        return False

    def lambda_result(
        self, expr: tuple[Any, ...], result: Type, has_value: bool, wanted: Type
    ) -> Type:
        return result

    def binary(self, op: str, left: Type, right: Type, evaluator: Evaluator) -> Type:
        return None

    def read(self, expr: Expr, env: Any, evaluator: Any) -> Value:
        return None

    # -- Conversions -------------------------------------------------------

    def converts(self, a: Type, p: Type, relations: Relations) -> int | None:
        return self.passes(a, p, relations.index)

    def passes(self, a: Type, p: Type, index: Index) -> int | None:
        """The score of passing an *a* where a *p* is wanted, None when it cannot be. It
        goes by class: what type arguments rule out is told by :class:`Arguments`."""
        if a is None or p is None:
            return FREE
        if a == p:
            return SAME
        if a in BOX:
            if p in BOX:
                wider = WIDER.get(a, ())
                return 1 + wider.index(p) if p in wider else None
            score = self.reference(BOX[a], p, index)
            return None if score is None else BOXING + score
        if p not in BOX:
            return self.reference(a, p, index)
        if a[0] == "v":
            scores = [self.passes(bound, p, index) for bound in index.bounds(a)]
            return min((s for s in scores if s is not None), default=None)
        held = UNBOX.get(a)
        if held is None:
            return None
        score = self.passes(held, p, index)
        return None if score is None else BOXING + score

    def reference(self, a: Any, p: Any, index: Index) -> int | None:
        """:meth:`passes` for two types that are no primitives."""
        if a is None or p is None:
            return FREE
        if a == NULL:
            return 1
        if a == p:
            return SAME
        if p[0] in ("v", "i"):
            return self._to_each(a, p, index)
        if p == OBJECT:
            return TO_ROOT
        if a[0] in ("v", "i"):
            return self._from_any(a, p, index)
        if a[0] == "a":
            return self._from_array(a, p, index)
        if a[0] == "x":
            return self._from_outside(a, p, index)
        return self._from_class(a, p, index) if a[0] == "c" else None

    def _to_each(self, a: Any, p: Any, index: Index) -> int | None:
        wanted = p[1] if p[0] == "i" else index.bounds(p)
        scores = [self.reference(a, bound, index) for bound in wanted] or [TO_ROOT]
        return None if None in scores else max(s for s in scores if s is not None)

    def _from_any(self, a: Any, p: Any, index: Index) -> int | None:
        given = a[1] if a[0] == "i" else index.bounds(a)
        fits = [s for bound in given if (s := self.reference(bound, p, index)) is not None]
        return min(fits) + 1 if fits else None

    def _from_array(self, a: Any, p: Any, index: Index) -> int | None:
        if p[0] != "a":
            return 1 if p in OF_ARRAYS else None
        if a[1] in BOX or p[1] in BOX:
            return SAME if a[1] == p[1] else FREE if None in (a[1], p[1]) else None
        return self.reference(a[1], p[1], index)

    @staticmethod
    def _from_outside(a: Any, p: Any, index: Index) -> int | None:
        """A type of a package goes where one nobody read or an open one of the library
        is wanted, never where one of the repo is."""
        if p[0] == "x":
            return SAME if _same_outside(a[1], p[1]) else FREE
        info = index.info(p)
        if info is None or not info.library or p[1] in FINAL:
            return None
        if a[1].endswith("Exception"):
            # By its name one of them, as every class of the kind is called.
            above = index.as_ancestor(EXCEPTION, p[1])
            if above is not None:
                return above[1] + 1
            return FREE if index.as_ancestor(p, EXCEPTION[1]) is not None else None
        return FREE

    def _from_class(self, a: Any, p: Any, index: Index) -> int | None:
        chain, unseen, unknown, _ = index.ancestors(a)
        distance = _distance(chain, p)
        if distance is not None:
            return distance
        if unknown:
            return FREE
        if not unseen or p[0] == "a" or a[1] in FINAL:
            return None
        wanted = index.info(p)
        if wanted is not None and wanted.kind != "interface" and self._classes_read(a, index):
            return None
        # What an unread base derives from is a type of a library, never the repo's.
        open_ = p[0] == "x" or (wanted is not None and wanted.library and p[1] not in FINAL)
        return FREE if open_ else None

    @staticmethod
    def superclass(info: TypeInfo, index: Index) -> Type:
        """What the class derives from: written first, unless it is an interface that a
        class without a name is made of."""
        bases = index.bases(info)
        above = index.info(bases[0]) if bases else None
        if above is not None and above.kind == "interface":
            return OBJECT
        return bases[0] if bases else OBJECT

    def _classes_read(self, t: Type, index: Index) -> bool:
        """Whether every class that the class *t* derives from is read, so that only an
        interface can be missing."""
        for _ in range(_DEEPEST):
            info = index.info(t)
            if info is None or info.kind == "interface":
                return False
            if t == OBJECT:
                return True
            t = self.superclass(info, index)
        return False

    def joined(self, types: Iterable[Type], index: Index) -> Type:
        """The type of a value that is one of *types*, None where that is not known."""
        held: Type = NULL
        for t in types:
            held = self._join(held, t, index)
            if held is None:
                return None
        return held if held != NULL else None

    def _join(self, a: Type, b: Type, index: Index) -> Type:
        if a is None or b is None or a == b:
            return a if a == b else None
        if NULL in (a, b):
            return BOX.get(a, a) if b == NULL else BOX.get(b, b)
        for one, other in ((a, b), (b, a)):
            score = self.passes(one, other, index)
            if score is not None and score != FREE and score < BOXING:
                return self._of_both(one, other, index)
        return self._shared(BOX.get(a, a), BOX.get(b, b), index)

    def _of_both(self, one: Any, other: Any, index: Index) -> Type:
        """*other*, which *one* is by its class, with type arguments that hold for both."""
        seen = index.as_ancestor(one, other[1]) if other[0] == "c" and other[2] else None
        if seen is None or seen[0] is None or seen[0][2] == other[2]:
            return other
        return ("c", other[1], tuple(map(self._either, seen[0][2], other[2], repeat(index))))

    def _either(self, a: Type, b: Type, index: Index) -> Type:
        """The type argument of a value whose own one is *a* or *b*."""
        if a is None or b is None or a == b:
            return a or b
        a, b = bound_of(a), bound_of(b)
        for one, other in ((a, b), (b, a)):
            if self.reference(one, other, index) not in (None, FREE):
                return ("w", other, "extends")
        return None

    def _shared(self, a: Type, b: Type, index: Index) -> Type:
        """The nearest type above *a* that *b* is too."""
        for found, info, _ in index.ancestors(a).chain:
            if found is None or info is None:
                return None
            score = self.reference(b, found, index)
            if score == FREE:
                return None
            if score is not None and found != OBJECT:
                return found
        return OBJECT


def _distance(chain: Iterable[Any], p: Any) -> int | None:
    """How far up *chain* the type *p* stands."""
    name = p[1].partition("|")[2] if p[0] == "c" else ""
    for found, _, depth in chain:
        if found is None or found[0] != p[0]:
            continue
        if p[0] == "x" and _same_outside(found[1], p[1]):
            return int(depth)
        # By full name: two modules can declare one type.
        if p[0] == "c" and found[1].partition("|")[2] == name:
            return int(depth)
    return None


def _same_outside(a: str, b: str) -> bool:
    """Whether two names of outside types may mean one, where an import may be missing."""
    if a == b:
        return True
    unread = a.startswith(NO_IMPORT) or b.startswith(NO_IMPORT)
    return unread and a.rpartition(".")[2] == b.rpartition(".")[2]
