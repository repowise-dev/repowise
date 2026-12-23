"""PHP on the type engine: what the shared index and engine ask of the language."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ...definitions import NEVER, Frame
from ...engine import TypeEngine
from ...evaluate import LimitError
from ...facts import Expr, Header, TRef
from ...frontend import LIBRARY, Place
from ...index import Ancestors, Index, MemberInfo, TypeInfo
from ...types import Type
from .magic import magic
from .program import Program
from .reading import Magic, PhpReader
from .values import MISSING


class Php:
    #: No class is the base of every other, and no answer names this one.
    root: Type = ("c", "", ())

    def __init__(self, given: Magic, unread: frozenset[str] = frozenset()) -> None:
        self._magic = given
        self._unread = unread
        self._asked: Program | None = None

    def _program(self, index: Index) -> Program:
        if self._asked is None or self._asked.index is not index:

            def evaluate(member: MemberInfo, expr: Expr) -> Type:
                if expr is None:
                    return None
                reader = PhpReader(program, member, self._magic)
                try:
                    t = reader.value(expr, Frame(member.place))
                except LimitError:
                    return None
                return None if t in (NEVER, MISSING) else t

            program = self._asked = Program(index, evaluate, self._unread)
        return self._asked

    def reader(self, index: Index, member: MemberInfo) -> PhpReader:
        return PhpReader(self._program(index), member, self._magic)

    def read(self, _expr: Expr, _env: Any, _evaluator: Any) -> Type:
        """What no reader is written for."""
        return None

    def called(self, name: str) -> str:
        return name.removesuffix("()").lower()

    def type_named(self, ref: tuple[Any, ...], at: Place, index: Index) -> Type:
        return self._program(index).named(ref[1], tuple(index.resolve(a, at) for a in ref[2]))

    def type_of(self, ref: TRef, at: Place, index: Index) -> Type:
        return self._program(index).type_of(ref, at)

    def ancestors(self, t: Type, index: Index) -> Ancestors | None:
        return self._program(index).ancestors(t)

    def array_bases(self, _elem: Type) -> tuple[Type, ...]:
        return ()

    def type_parameters(self, info: TypeInfo, index: Index) -> tuple[Type, ...]:
        return self._program(index).parameters(info)

    def parameter_type(self, member: MemberInfo, position: int, index: Index) -> Type:
        return self._program(index).inherited_parameter(member, position)


def php_engine(
    library: Mapping[str, Header],
    files: Mapping[str, bytes],
    unread: frozenset[str] = frozenset(),
) -> TypeEngine:
    """The engine of the PHP files of a repo. A class has one full name in all of them.
    *unread* are the names declared in files without facts: nothing is known of those."""
    stubs = [(f"{LIBRARY}{name}", header) for name, header in library.items()]

    def home(path: str) -> str:
        return LIBRARY if path.startswith(LIBRARY) else ""

    return TypeEngine(Php(magic, unread), Header(), files.items(), home, stubs)  # type: ignore[arg-type]
