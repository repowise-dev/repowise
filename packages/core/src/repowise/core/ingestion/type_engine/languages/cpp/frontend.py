"""C++ on the type engine: what the shared index and engine ask of the language."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, NamedTuple

from ...engine import TypeEngine
from ...facts import Header, TRef
from ...frontend import Place
from ...index import Ancestors, Index, MemberInfo, TypeInfo
from ...reads import ReadLog
from ...types import Type
from .choosing import Chooser
from .names import Names
from .reading import CppReader


class _Program(NamedTuple):
    """What answers questions about one index."""

    index: Index
    names: Names
    chooser: Chooser


class Cpp:
    def __init__(
        self, reach: Callable[[str], frozenset[str]], linked: Callable[[str], str | None],
        flag: Callable[[str], bool | None], apart: Callable[[str, str], bool],
        together: Callable[[str, str], bool], included: Callable[[str], Sequence[str]],
    ) -> None:  # fmt: skip
        self._reach = reach
        self._flag = flag
        self._linked = linked
        self._apart = apart
        self._together = together
        self._included = included
        self._held: _Program | None = None

    def _program(self, index: Index) -> _Program:
        if self._held is None:
            names = Names(
                index, self._reach, self._linked, self._flag, self._apart, self._together, self._included
            )
            chooser = Chooser(names)

            def evaluate(expr: Any, at: Place, variables: Mapping[str, Type]) -> Type:
                return CppReader(index, names, chooser, None).value(expr, at, variables)

            names.evaluate = evaluate
            self._held = _Program(index, names, chooser)
        return self._held

    def reader(self, index: Index, member: MemberInfo) -> CppReader:
        _, names, chooser = self._program(index)
        return CppReader(index, names, chooser, member)

    def type_named(self, ref: TRef, at: Place, index: Index) -> Type:
        return self._program(index).names.read(ref, at)

    def type_of(self, ref: TRef, at: Place, index: Index) -> Type:
        return self._program(index).names.read(ref, at)

    def type_parameters(self, info: TypeInfo, _index: Index) -> tuple[Type, ...]:
        return info.all_params

    def ancestors(self, t: Type, index: Index) -> Ancestors:
        return self._program(index).names.ancestors(t)

    def called(self, names: set[str]) -> Iterable[str]:
        return names


def cpp_engine(
    library: Header,
    files: Iterable[tuple[str, bytes]],
    reach: Callable[[str], frozenset[str]],
    linked: Callable[[str], str | None] = lambda _: None,
    flag: Callable[[str], bool | None] = lambda _: None,
    apart: Callable[[str, str], bool] = lambda _path, _other: False,
    together: Callable[[str, str], bool] = lambda _path, _other: False,
    included: Callable[[str], Sequence[str]] = lambda _: (),
) -> TypeEngine:
    """The engine of the C++ files of a repo, the headers of a C one too. *reach* is every
    file that the includes of one lead to, *linked* the body paired with a declaration,
    *flag* whether the builds on record define a name, None where that is open, *apart*
    whether the second file is a test or a mock that the first is not built with, *together*
    whether an include leads the first to the second, or one file to both, *included* the
    files that the includes of one name, in order."""
    return TypeEngine(
        Cpp(reach, linked, flag, apart, together, included),  # type: ignore[arg-type]
        library,
        files,
        lambda path: path,
        reads=ReadLog(),
    )
