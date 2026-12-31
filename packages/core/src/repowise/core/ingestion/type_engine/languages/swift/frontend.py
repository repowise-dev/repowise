"""Swift: what the engine's core asks a language."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from ...engine import TypeEngine
from ...facts import Expr, Header, TRef
from ...frontend import Place
from ...index import Ancestors, Index, MemberInfo, TypeInfo
from ...types import Type
from ...values import Value
from . import relations as rules
from .known import ANY, BOOL, VOID, optional, stripped
from .names import Modules, Names, Rank
from .program import Program
from .reading import SwiftReader

if TYPE_CHECKING:
    from ...relate import Relations


def swift_engine(
    library: Header,
    files: Mapping[str, bytes],
    rank: Rank,
    modules: Modules,
    foreign: Mapping[str, Header],
) -> TypeEngine:
    """The engine of a repo's Swift *files*. *library* holds the bundled signatures, *foreign*
    what each module of another language declares."""
    # Every file keeps its own declarations: which of two of one name is meant is asked
    # where a name is read.
    lang: Any = Swift(Names(rank, modules))
    return TypeEngine(lang, library, files.items(), lambda path: path, foreign.items())


class Swift:
    root: Type = ANY
    void: Type = VOID
    truth: Type = BOOL
    indexer = "subscript"
    adder = "append"

    def __init__(self, names: Names) -> None:
        self.names = names
        self._held: Program | None = None

    def program(self, index: Index) -> Program:
        if self._held is None or self._held.index is not index:
            self._held = Program(index, self.names, lambda member: self.reader(index, member))
        return self._held

    def reader(self, index: Index, member: MemberInfo) -> SwiftReader:
        return SwiftReader(index, member, self.program(index))

    # -- Names -------------------------------------------------------------

    def called(self, names: set[str]) -> Iterable[str]:
        return names

    def spelled(self, info: TypeInfo) -> str:
        return info.name

    def type_named(self, ref: tuple[Any, ...], at: Place, index: Index) -> Type:
        return self.program(index).named(ref, at)

    def type_of(self, ref: TRef, at: Place, index: Index) -> Type:
        if ref is None:
            return None
        if ref[0] == "fn":
            return ("f", tuple(index.resolve(p, at) for p in ref[1]), index.resolve(ref[2], at), False, None)
        if ref[0] == "all":
            parts = tuple(t for r in ref[1] if (t := index.resolve(r, at)) is not None)
            return parts[0] if len(parts) == 1 else ("i", parts) if parts else None
        if ref[0] == "meta":
            t = index.resolve(ref[1], at)
            return ("y", t) if t is not None else None
        return None

    def optional(self, t: Type, index: Index) -> Type:
        return optional(t)

    # -- What a type declares ----------------------------------------------

    def type_parameters(self, info: TypeInfo, index: Index) -> tuple[Type, ...]:
        if info.outer is None and info.kind != "impl":
            return info.params
        return index.answer(
            ("sw parameters", info.key), lambda: self.program(index).parameters(info), ()
        )

    def parameter_type(self, member: MemberInfo, position: int, index: Index) -> Type:
        """That of an initializer nobody writes, which takes what the properties hold."""
        name = member.decl.params[position].name
        if member.owner is None or "memberwise" not in member.decl.mods:
            return None
        held = [m for m in index.own(member.owner, name) if m.is_value]
        return self.program(index).returned(held[0]) if held else None

    def ancestors(self, t: Type, index: Index) -> Ancestors | None:
        return self.program(index).ancestors(t)

    def conversions(self, info: TypeInfo, index: Index) -> Sequence[MemberInfo]:
        return ()

    def is_value_type(self, t: Type, index: Index) -> bool:
        return False

    def array_bases(self, elem: Type) -> tuple[Type, ...]:
        return ()

    def taken_apart(self, t: Type, count: int, index: Index) -> tuple[Type, ...] | None:
        return None

    # -- What its types are for --------------------------------------------

    def callable_member(self, info: TypeInfo, index: Index) -> MemberInfo | None:
        return None

    def unwrapped(self, t: Type) -> Type:
        return stripped(t)

    def awaited(self, t: Type) -> Type:
        return t

    def element(self, t: Type, index: Index) -> Type:
        return self.program(index).element(t)

    def receiver(self, t: Type, name: str) -> Type:
        return stripped(t)

    def may_be_function(self, t: Type) -> bool:
        return t is None or t[0] in ("x", "v", "p")

    def converts(self, a: Type, p: Type, relations: Relations) -> int | None:
        return rules.converts(a, p, relations, self.program(relations.index))

    def read(self, expr: Expr, env: Any, evaluator: Any) -> Value:
        return None
