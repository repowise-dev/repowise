"""How the Rust files of a repo make up modules and crates, for the type engine."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from functools import cached_property
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from ..models import Import, ParsedFile
from ..parser.flow import library_header
from ..resolvers.rust import (
    _crate_root_file,
    _module_files_of_dir,
    _probe_rust_path,
    _rust_module_dir,
)
from ..type_engine.languages.rust.frontend import rust_engine

if TYPE_CHECKING:
    from ..call_language_strategies import CallEngine


_CRATE_ROOTS = frozenset({"lib.rs", "main.rs"})
#: Where Cargo reads each file as a target.
_TARGET_DIRS = frozenset({"benches", "bin", "examples", "tests"})
_MOD_ITEM = re.compile(r"\bmod\s+(?:r#)?(\w+)\s*;$")
_MACRO_CALL = re.compile(r"[\w:]+\s*!")


def _declared_module(held: Import) -> str | None:
    """The name of the module *held* declares, as a ``mod`` item or inside a macro
    (``cfg_net! { mod tcp; }``). None for any other import."""
    if held.is_module_declaration:
        # ``module_path`` is the file where a ``#[path]`` names one.
        item = _MOD_ITEM.search(held.raw_statement.strip())
        return item.group(1) if item else held.module_path
    return held.module_path if _MACRO_CALL.match(held.raw_statement) else None


class RustCrates:
    """What the import resolver found, asked by module instead of by import."""

    def __init__(
        self, files: Mapping[str, ParsedFile], sources: Callable[[], Mapping[str, str]]
    ) -> None:
        self._files = files
        #: The source directory of each crate of the repo, by the name code calls it.
        self._sources = sources

    @cached_property
    def _children(self) -> dict[str, dict[str, str]]:
        """The files of the modules each file declares, by name."""
        return {
            path: {
                name: held.resolved_file
                for held in parsed.imports
                if (name := _declared_module(held)) and held.resolved_file in self._files
            }
            for path, parsed in sorted(self._files.items())
            if parsed.file_info.language == "rust"
        }

    @cached_property
    def _parents(self) -> dict[str, str]:
        found: dict[str, str] = {}
        # A file two roots declare belongs to the library: ``lib.rs`` sorts before ``main.rs``.
        for path, children in self._children.items():
            for child in children.values():
                if child != path:
                    found.setdefault(child, path)
        return found

    @cached_property
    def _paths(self) -> frozenset[str]:
        return frozenset(self._children)

    def child(self, path: str, name: str) -> str | None:
        found = self._children.get(path, {}).get(name)
        found = found or _probe_rust_path(_rust_module_dir(path), [name], self._paths)
        return found if found != path else None

    def parent(self, path: str) -> str | None:
        return self._parents.get(path) or self._above(path)

    def _above(self, path: str) -> str | None:
        """The module whose directory holds *path*, for one that only a macro declares
        (``automod::dir!``)."""
        file = PurePosixPath(path)
        if file.name in _CRATE_ROOTS:
            return None
        inside = file.parent.parent if file.name == "mod.rs" else file.parent
        for above in _module_files_of_dir(inside.as_posix()):
            # Each file beside a ``tests/main.rs`` is a crate of its own.
            own = inside.name in _TARGET_DIRS and PurePosixPath(above).name in _CRATE_ROOTS
            if above in self._paths and above != path and not own:
                return above
        return None

    def crate(self, name: str) -> str | None:
        source = self._sources().get(name)
        return _crate_root_file(source, self._files) if source is not None else None

    def files(self, root: str) -> Iterator[str]:
        pending, seen = [root], {root}
        while pending:
            path = pending.pop()
            yield path
            inner = set(self._children.get(path, {}).values()) - seen
            seen |= inner
            pending += sorted(inner)


class RustScopes:
    def _rust_engine(self) -> CallEngine:
        """The engine that answers every Rust call (``_LanguageCallStrategies.engine``)."""
        files: Mapping[str, ParsedFile] = self._parsed_files  # type: ignore[attr-defined]
        return rust_engine(
            library_header("rust", "rs"),
            (
                (path, parsed.flow)
                for path, parsed in files.items()
                if parsed.file_info.language == "rust" and parsed.flow is not None
            ),
            RustCrates(files, self._get_rust_crate_src),  # type: ignore[attr-defined]
        )
