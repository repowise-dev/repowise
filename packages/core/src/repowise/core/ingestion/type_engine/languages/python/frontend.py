"""Python on the type engine: what the shared index and engine ask of the language."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from ...definitions import Frame
from ...engine import TypeEngine
from ...evaluate import LimitError
from ...facts import Expr, Header
from ...frontend import Place
from ...index import Ancestors, Index, MemberInfo, TypeInfo
from ...reads import ReadLog
from ...types import Type
from .modules import Modules, PythonImport
from .program import Program
from .reading import PythonReader
from .values import builtin, known_union

#: The member that holds a file's own statements.
MODULE = "<module>"


class Python:
    root = builtin("builtins.object")

    def __init__(self, modules: Modules) -> None:
        self._modules = modules
        self._asked: Program | None = None

    def _program(self, index: Index) -> Program:
        if self._asked is None or self._asked.index is not index:

            def evaluate(path: str, expr: Expr, given: Any = None, level: int = 0) -> Type:
                module = index.member(f"{path}::{MODULE}#0")
                assert module is not None
                reader = PythonReader(program, module, level)
                try:
                    return known_union(reader.read(expr, Frame(module.place, (), given)))  # type: ignore[arg-type]
                except LimitError:
                    return None

            program = self._asked = Program(index, self._modules, evaluate)
        return self._asked

    def reader(self, index: Index, member: MemberInfo) -> PythonReader:
        return PythonReader(self._program(index), member)

    def read(self, _expr: Expr, _env: Any, _evaluator: Any) -> Type:
        """What no reader is written for: ``...``, or code the lowering does not follow."""
        return None

    def receiver(self, t: Type, _name: str) -> Type:
        return t

    def visible(self, _extension: MemberInfo, _at: Place, _index: Index) -> bool:
        """An attribute set on an object is there for every file."""
        return True

    def called(self, names: set[str]) -> Iterable[str]:
        # ``source_name`` of each, without a call for each.
        return {name.removesuffix("()").partition("#")[0] for name in names}

    def spelled(self, info: TypeInfo) -> str:
        return re.split(r"[.|]", info.name)[-1]

    def undeclared(self, _t: Type, _name: str, _index: Index) -> None:
        """``__getattr__`` needs the receiver bound, so the reader asks for it."""
        return None

    def type_of(self, ref: Expr, at: Place, index: Index) -> Type:
        """The type an annotation or a base writes."""
        program = self._program(index)
        return program.annotation(program.evaluate(at.path, ref))

    def ancestors(self, t: Type, index: Index) -> Ancestors | None:
        return self._program(index).ancestors(t)

    def type_parameters(self, info: TypeInfo, index: Index) -> tuple[Type, ...]:
        return self._program(index).params(info)


def python_engine(
    library: Mapping[str, Header],
    files: Mapping[str, bytes],
    imports: Callable[[str], Iterable[PythonImport]],
) -> TypeEngine:
    """The engine of the Python files of a repo. *library* holds the bundled signatures by
    module path, *imports* is what :class:`Modules` asks."""
    lang = Python(Modules(files.keys(), library.keys(), imports))
    # A module is the home of what it declares, a bundled one too.
    # Updates store what each answer rests on, so this engine keeps the log.
    return TypeEngine(
        lang, Header(), files.items(), lambda path: path, library.items(), reads=ReadLog()  # type: ignore[arg-type]
    )
