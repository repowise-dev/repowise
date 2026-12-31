"""TypeScript and JavaScript on the type engine: what the shared index and engine ask."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

from ...definitions import NEVER, Frame
from ...engine import TypeEngine
from ...evaluate import LimitError
from ...facts import Expr, Header
from ...frontend import Place
from ...index import Ancestors, Index, MemberInfo, TypeInfo
from ...reads import ReadLog
from ...types import Type
from .modules import Modules
from .operations import Operations
from .program import Program
from .reading import TypeScriptReader
from .values import builtin

#: The member that holds a file's own statements.
MODULE = "<module>"


class TypeScript:
    root = builtin("Object")

    def __init__(self, modules: Modules) -> None:
        self._modules = modules
        self._asked: Program | None = None

    def _program(self, index: Index) -> Program:
        if self._asked is None or self._asked.index is not index:

            def reader(path: str) -> TypeScriptReader:
                module = index.member(f"{path}::{MODULE}#0")
                assert module is not None
                return TypeScriptReader(program, module)

            def evaluate(path: str, expr: Expr) -> Type:
                one = reader(path)
                try:
                    t: Any = one.read(expr, Frame(one.member.place))
                except LimitError:
                    return None
                return None if t == NEVER else t

            def written(path: str, ref: Expr) -> Type:
                one = reader(path)
                try:
                    return one.written(ref, Frame(one.member.place))
                except LimitError:
                    return None

            program = self._asked = Program(index, self._modules, evaluate, written)
            program.operations = Operations(program)
            self._modules.ask = index.log.ask
        return self._asked

    def reader(self, index: Index, member: MemberInfo) -> TypeScriptReader:
        return TypeScriptReader(self._program(index), member)

    def read(self, _expr: Expr, _env: Any, _evaluator: Any) -> Type:
        """What no reader is written for."""
        return None

    def visible(self, _extension: MemberInfo, _at: Place, _index: Index) -> bool:
        """What a script declares is there for every file."""
        return True

    def called(self, names: set[str]) -> Iterable[str]:
        """The names in the source: a function that gets one from the lowering has none."""
        return names

    def spelled(self, info: TypeInfo) -> str:
        return info.name.rpartition(".")[2]

    def type_named(self, ref: Expr, at: Place, index: Index) -> Type:
        return self._program(index).written(at.path, ref)

    type_of = type_named

    def ancestors(self, t: Type, index: Index) -> Ancestors | None:
        return self._program(index).ancestors(t)

    def type_parameters(self, info: TypeInfo, index: Index) -> tuple[Type, ...]:
        return self._program(index).params(info)


def typescript_engine(
    library: Mapping[str, Header],
    files: Mapping[str, bytes],
    imports: Callable[[str], Iterable[tuple[str, str | None]]],
    foreign: Callable[[str, str, str], str | None],
) -> TypeEngine:
    """The engine of the TypeScript and JavaScript files of a repo. *library* holds the
    bundled declarations by module, *imports* and *foreign* are what :class:`Modules` asks."""
    lang = TypeScript(Modules(files.keys(), library.keys(), imports, foreign))
    # A module is the home of what it declares, a bundled one too.
    # Updates store what each answer rests on, so this engine keeps the log.
    return TypeEngine(
        lang, Header(), files.items(), lambda path: path, library.items(), reads=ReadLog()
    )
