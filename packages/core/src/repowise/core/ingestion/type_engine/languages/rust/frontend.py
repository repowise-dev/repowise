"""Rust on the type engine: what the shared index and engine ask of the language."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, NamedTuple

from ...engine import TypeEngine
from ...facts import Header, TRef
from ...frontend import Place
from ...index import Index, MemberInfo, TypeInfo
from ...reads import ReadLog
from ...types import Type
from .modules import Crates, Modules
from .reading import RustReader
from .traits import Traits
from .written import Written


class _Program(NamedTuple):
    """What answers questions about one index."""

    index: Index
    modules: Modules
    traits: Traits
    written: Written


class Rust:
    def __init__(self, crates: Crates) -> None:
        self._crates = crates
        self._held: _Program | None = None
        #: What the bodies of the file read last asked by name, see :meth:`RustReader._once`.
        self._asked: tuple[str, dict[Any, Any]] = ("", {})

    def _program(self, index: Index) -> _Program:
        if self._held is None or self._held.index is not index:
            modules = Modules(index, self._crates)
            traits = Traits(index, modules)
            self._held = _Program(index, modules, traits, Written(index, modules, traits))
        return self._held

    def reader(self, index: Index, member: MemberInfo) -> RustReader:
        program = self._program(index)
        if self._asked[0] != member.place.path:
            self._asked = (member.place.path, {})
        return RustReader(index, program.modules, program.traits, member, self._asked[1])

    def type_named(self, ref: TRef, at: Place, index: Index) -> Type:
        return self._program(index).written.named(ref, at)

    def type_of(self, ref: TRef, at: Place, index: Index) -> Type:
        return self._program(index).written.read(ref, at)

    def type_parameters(self, info: TypeInfo, _index: Index) -> tuple[Type, ...]:
        return info.all_params

    def called(self, names: set[str]) -> Iterable[str]:
        return names


def rust_engine(library: Header, files: Iterable[tuple[str, bytes]], crates: Crates) -> TypeEngine:
    """The engine of the Rust files of a repo. *library* holds the bundled signatures."""
    return TypeEngine(
        Rust(crates),  # type: ignore[arg-type]
        library,
        files,
        lambda path: path,
        reads=ReadLog(),
    )
