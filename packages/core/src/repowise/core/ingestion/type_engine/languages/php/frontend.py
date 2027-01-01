"""PHP on the type engine: what the shared index and engine ask of the language."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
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
from .values import MISSING, full_name


class Php:
    #: No class is the base of every other, and no answer names this one.
    root: Type = ("c", "", ())

    def __init__(
        self, given: Magic, unread: frozenset[str], shipped: Callable[[str], bool]
    ) -> None:
        self._magic = given
        self._unread = unread
        self._shipped = shipped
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

            program = self._asked = Program(index, evaluate, self._unread, self._shipped)
        return self._asked

    def reader(self, index: Index, member: MemberInfo) -> PhpReader:
        return PhpReader(self._program(index), member, self._magic)

    def read(self, _expr: Expr, _env: Any, _evaluator: Any) -> Type:
        """What no reader is written for."""
        return None

    def called(self, names: set[str]) -> Iterable[str]:
        return {name.removesuffix("()").lower() for name in names}

    def spelled(self, info: TypeInfo) -> str:
        return full_name(info.key)

    def type_named(self, ref: tuple[Any, ...], at: Place, index: Index) -> Type:
        args = tuple(index.resolve(a, at) for a in ref[2])
        return self._program(index).named(ref[1], args, at)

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
    shipped: Callable[[str], bool] = lambda _path: True,
) -> TypeEngine:
    """The engine of the PHP files of a repo. Two of them may declare the same full name,
    so each file is a home of its own. *unread* are the names, in lower case, declared in
    files without facts: nothing is known of those. *shipped* tells production code."""
    stubs = [(f"{LIBRARY}{name}", header) for name, header in library.items()]

    def home(path: str) -> str:
        return LIBRARY if path.startswith(LIBRARY) else path

    lang = Php(magic, unread, shipped)
    return TypeEngine(lang, Header(), files.items(), home, stubs)  # type: ignore[arg-type]
