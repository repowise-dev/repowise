"""Kotlin: its conversions, and what its types and declarations are for."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from ...engine import TypeEngine
from ...facts import Expr, Header, TRef
from ...frontend import LIBRARY, UNDECIDED, Place
from ...index import Ancestor, Ancestors, Index, MemberInfo, TypeInfo
from ...relate import FREE, SAME, TO_ROOT
from ...types import NULL, Type, agrees
from ...values import Value
from .known import (
    ANY,
    ARRAY,
    BOOLEAN,
    FINAL,
    INT,
    ITERABLE,
    MAP,
    NOTHING,
    NUMBERS,
    UNIT,
    UNIVERSAL,
    UNSIGNED,
    library_key,
)
from .names import Names, Rank, Sees, is_neighbour
from .reading import KotlinReader

if TYPE_CHECKING:
    from ...evaluate import Evaluator
    from ...relate import Relations


def kotlin_engine(
    library: Mapping[str, Header],
    files: Mapping[str, bytes],
    neighbours: Iterable[tuple[str, Header]],
    rank: Rank,
    sees: Sees,
) -> TypeEngine:
    """The engine of a repo's Kotlin *files*. *neighbours*: its Java files."""
    stubs = [(f"{LIBRARY}{name}", header) for name, header in library.items()]
    return TypeEngine(
        Kotlin(Names(rank, sees)),
        Header(),
        files.items(),
        # Every file keeps its own declarations: which of two of one name is meant is
        # asked where a name is read.
        lambda path: LIBRARY if path.startswith(LIBRARY) else path,
        [*stubs, *neighbours],
    )


class Kotlin:
    root: Type = ANY
    void: Type = UNIT
    truth: Type = BOOLEAN
    indexer = "get"
    adder = "add"

    def __init__(self, names: Names) -> None:
        self.names = names
        self._receivers: dict[str, tuple[Type, ...]] = {}

    def reader(self, index: Index, member: MemberInfo) -> KotlinReader:
        return KotlinReader(index, member, self)

    # -- Names -------------------------------------------------------------

    def called(self, name: str) -> str:
        return name.strip("`")

    def spelled(self, info: TypeInfo) -> str:
        return info.name

    def type_named(self, ref: tuple[Any, ...], at: Place, index: Index) -> Type:
        _, name, written, before = ref
        targs = tuple([index.resolve(arg, at) for arg in written]) if written else ()
        if before is not None:
            return self.names.qualified(ref, targs, at, index)
        return self.names.type(name, targs, at, index)

    def type_of(self, ref: TRef, at: Place, index: Index) -> Type:
        if ref is not None and ref[0] == "fn":
            params = tuple(index.resolve(p, at) for p in ref[1])
            return ("f", params, index.resolve(ref[2], at), ref[3], None)
        return None

    def lookup(self, name: str, targs: tuple[Type, ...], at: Place, index: Index) -> Value:
        return None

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

    def receivers(self, owner: TypeInfo | None, index: Index) -> tuple[Type, ...]:
        """The implicit receivers in a member of *owner*, innermost first. ``("o", ...)``
        is a class that gives only what needs no instance."""
        if owner is None or owner.kind == "package":
            return ()
        held = self._receivers.get(owner.key)
        if held is None:
            found: list[Type] = []
            at: TypeInfo | None = owner
            instance = True
            while at is not None and at.kind != "package":
                own = index.instance(at)
                assert own is not None
                if instance or at.kind in ("object", "companion"):
                    found.append(own)
                found.append(("o", *own[1:]))
                instance = instance and is_inner(at)
                at = at.outer
            held = self._receivers[owner.key] = tuple(found)
        return held

    # -- What a type declares ----------------------------------------------

    def optional(self, t: Type, index: Index) -> Type:
        return t

    def type_parameters(self, info: TypeInfo, index: Index) -> tuple[Type, ...]:
        if info.outer is None or not is_inner(info):
            return info.params
        return self.type_parameters(info.outer, index) + info.params

    def parameter_type(self, member: MemberInfo, position: int, index: Index) -> Type:
        return None

    def returned(self, member: MemberInfo, index: Index) -> Type:
        """What a function gives or a property holds, worked out from its body where it
        is not written."""
        if member.decl.ret is not None or member.decl.value is None:
            return index.signature(member).ret
        if member.decl.value == ("captured",):
            return None
        return index.answer(
            ("kt value", member.id), lambda: self.reader(index, member).inferred(), None
        )

    def ancestors(self, t: Type, index: Index) -> Ancestors | None:
        if t is None or t[0] != "i":
            return None
        chain: dict[Type, Ancestor] = {}
        unseen = unknown = False
        for part in t[1]:
            held = index.ancestors(part)
            unseen, unknown = unseen or held.unseen, unknown or held.unknown
            for ancestor in held.chain:
                chain.setdefault(ancestor.type, ancestor)
        return Ancestors(tuple(chain.values()), unseen, unknown, len(chain) if unseen else None)

    def constructors(self, info: TypeInfo, index: Index) -> Sequence[MemberInfo]:
        """The constructors *info* writes. A Java one has the name of its class."""
        return index.own(info, info.name if is_neighbour(info) else ".ctor")

    def conversions(self, info: TypeInfo, index: Index) -> Sequence[MemberInfo]:
        return ()

    def is_value_type(self, t: Type, index: Index) -> bool:
        return False

    def undeclared(self, t: Type, name: str, index: Index) -> Value:
        return None

    def taken_apart(self, t: Type, count: int, index: Index) -> tuple[Type, ...] | None:
        return None

    def repeated(self, member: MemberInfo, index: Index) -> Iterator[tuple[bool, ...]]:
        """Which parameters have a default, in each declaration *member* overrides or is
        the ``actual`` of. One of something unread may have any."""
        name, owner = member.decl.name, member.owner
        others: list[MemberInfo] = []
        count = len(member.decl.params)
        if owner is None:
            return
        if "actual" in member.decl.mods or "actual" in owner.mods:
            others = self.names.expected(member, index)
        if "override" in member.decl.mods:
            chain = index.ancestors(index.instance(owner))
            if chain.unseen:
                yield (True,) * count
            others = others + [
                m
                for _, info, _ in chain.chain[1:]
                if info is not None
                for m in index.own(info, name)
            ]
        for other in others:
            if len(other.decl.params) == count:
                yield tuple(p.default is not None for p in other.decl.params)

    def captured(self, member: MemberInfo, index: Index) -> Mapping[str, Type]:
        """The parameters of the class's own header, which only what runs while an
        instance is made sees."""
        owner = member.owner
        if owner is None or "init" not in member.decl.mods:
            return {}
        return {
            param.name: t
            for made in index.own(owner, ".ctor")
            if "primary" in made.decl.mods
            for param, t in zip(made.decl.params, index.signature(made).params, strict=True)
        }

    def distinct(self, members: Sequence[MemberInfo]) -> Sequence[MemberInfo]:
        return members

    def array_bases(self, elem: Type) -> tuple[Type, ...]:
        return ()

    # -- What its types are for --------------------------------------------

    def callable_member(self, info: TypeInfo, index: Index) -> MemberInfo | None:
        """The one function a lambda can stand for the interface *info* with."""
        if info.kind != "interface" or "fun" not in info.mods:
            return None
        index.log.ask(info.asked)
        held = [m for _, same in info.members.each() for m in same if "abstract" in m.decl.mods]
        return held[0] if len(held) == 1 else None

    def unwrapped(self, t: Type) -> Type:
        return t

    def awaited(self, t: Type) -> Type:
        return None

    def held_by(self, t: Type) -> Type:
        """What the array *t* holds."""
        return t[2][0] if t is not None and t[0] == "c" and t[1] == ARRAY else None

    def element(self, t: Type, index: Index) -> Type:
        seen = index.as_ancestor(t, ITERABLE) if t is not None else None
        if seen is not None and seen[0] is not None:
            elem: Type = seen[0][2][0]
            return elem
        entries = index.as_ancestor(t, MAP) if t is not None else None
        if entries is not None and entries[0] is not None:
            return ("c", library_key("kotlin.collections.Map`2.Entry`2"), entries[0][2])
        return None

    def receiver(self, t: Type, name: str) -> Type:
        return t

    def may_have(
        self, t: Type, name: str, arguments: int | None, index: Index, *, static: bool = False
    ) -> bool:
        return False

    def may_be_function(self, t: Type) -> bool:
        return t is None or t[0] in ("x", "v") or t == ANY

    @staticmethod
    def universal(name: str, arguments: int) -> Type:
        """What the function *name* gives that every value has, None where it is another."""
        count, t = UNIVERSAL.get(name, (-1, None))
        return t if count == arguments else None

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
        if a is None or p is None:
            return UNDECIDED
        if a in (NULL, NOTHING):
            return 1
        if a[0] == "i":
            scores = [relations.converts(part, p) for part in a[1]]
            fits = [score for score in scores if score is not None]
            return min(fits) if fits else None
        if p == ANY:
            return TO_ROOT
        if a[0] == "x":
            return self._from_outside(a, p, relations)
        if a[0] == "c" and p[0] == "c":
            return self._class(a, p, relations)
        if a[0] == "c" and p[0] == "x":
            return self._to_outside(a, p, relations)
        return UNDECIDED

    @staticmethod
    def _from_outside(a: tuple[Any, ...], p: tuple[Any, ...], relations: Relations) -> int | None:
        """A type of a package goes where a type nobody read or an open one of the
        library is wanted, never where one of the repo is."""
        if p[0] == "x":
            if a[1] == p[1]:
                return SAME
            # Two packages can have a type of one name, but neither derives from the other.
            (one, _, name), (two, _, other) = a[1].rpartition("."), p[1].rpartition(".")
            return None if name == other and one and two else UNDECIDED
        if p[0] == "f":
            return FREE
        info = relations.index.info(p)
        if info is None:
            return UNDECIDED
        if a in p[2]:
            # Nothing is a list of itself.
            return None
        return FREE if info.library and p[1] not in FINAL else None

    @staticmethod
    def _to_outside(a: tuple[Any, ...], p: tuple[Any, ...], relations: Relations) -> int | None:
        """Whether an *a* may be the unread type *p*: one of its bases may."""
        if a[1] in FINAL:
            return None
        chain, unseen, _, _ = relations.index.ancestors(a)
        last = p[1].rpartition(".")[2]
        for found, _, depth in chain:
            if found is not None and found[0] == "x" and found[1].rpartition(".")[2] == last:
                return depth
        outside = any(found is not None and found[0] == "x" for found, _, _ in chain)
        info = relations.index.info(a)
        library = info is not None and info.library
        return FREE if outside or library or (unseen and None in _types(chain)) else None

    @staticmethod
    def _class(a: tuple[Any, ...], p: tuple[Any, ...], relations: Relations) -> int | None:
        """By full name: ``expect`` and ``actual`` declare one type."""
        chain, unseen, unknown, _ = relations.index.ancestors(a)
        name = p[1].partition("|")[2]
        for found, _, depth in chain:
            if found is None or found[0] != "c":
                continue
            if found[1] == p[1] or found[1].partition("|")[2] == name:
                fits = _arguments_fit(found, p, relations)
                return None if not fits else depth if agrees(found[2:], p[2:]) else depth + 1
        if unknown:
            return FREE
        return _by_unread_base(chain, p, relations) if unseen else None


def _by_unread_base(
    chain: Sequence[Ancestor], p: tuple[Any, ...], relations: Relations
) -> int | None:
    wanted = relations.index.info(p)
    if wanted is None:
        return None
    # What an unread base derives from: a type of the library, never the repo's.
    outside = any(found is not None and found[0] == "x" for found, _, _ in chain)
    return FREE if outside and wanted.library and p[1] not in FINAL else None


#: What an integer written out goes as.
_FROM_INT = frozenset({*NUMBERS, *UNSIGNED})


def _types(chain: Iterable[Ancestor]) -> set[Type]:
    return {ancestor.type for ancestor in chain}


def _arguments_fit(a: tuple[Any, ...], p: tuple[Any, ...], relations: Relations) -> bool:
    """Whether the type arguments may go together. A projection (``out T``) is not kept,
    so one that converts either way is let through, as is one number for another:
    ``listOf(1)`` holds what its place asks for."""
    for given, wanted in zip(a[2], p[2], strict=False):
        if agrees(given, wanted) or (given == INT and wanted in _FROM_INT):
            continue
        if relations.converts(given, wanted) is None and relations.converts(wanted, given) is None:
            return False
    return True


def is_inner(info: TypeInfo) -> bool:
    """Whether an instance of *info* holds one of the type around it."""
    return "inner" in info.mods or "local" in info.mods or info.name.startswith("<")
