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
    from ..type_engine.engine import TypeEngine


_CRATE_ROOTS = frozenset({"lib.rs", "main.rs"})
#: Where Cargo reads each file as a target.
_TARGET_DIRS = frozenset({"benches", "bin", "examples", "tests"})
_MOD_ITEM = re.compile(r"\bmod\s+(?:r#)?(\w+)\s*;$")
#: Not the two that read a file as data: a test may name the file it is a module of.
_MACRO_CALL = re.compile(r"(?!(?:[\w:]*::)?include_(?:str|bytes)\b)[\w:]+\s*!")


def declared_module(held: Import) -> str | None:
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
        self,
        files: Mapping[str, ParsedFile],
        source_of: Callable[[str, str], str | None],
    ) -> None:
        self._files = files
        #: The source directory of the crate a name means in a file.
        self._source_of = source_of
        self._symbols: dict[str, frozenset[str]] = {}

    @cached_property
    def _children(self) -> dict[str, dict[str, tuple[str, ...]]]:
        """The files of the modules each file declares, by name. Several where a ``#[path]``
        names another one for each build."""
        found: dict[str, dict[str, tuple[str, ...]]] = {}
        for path, parsed in sorted(self._files.items()):
            if parsed.file_info.language != "rust":
                continue
            children = found[path] = {}
            for held in parsed.imports:
                name, file = declared_module(held), held.resolved_file
                if name and file in self._files and file not in children.get(name, ()):
                    children[name] = (*children.get(name, ()), file)
        return found

    @cached_property
    def _declared(self) -> dict[str, str]:
        """The file that declares the module each file is."""
        found: dict[str, str] = {}
        # A file two roots declare belongs to the library: ``lib.rs`` sorts before ``main.rs``.
        for path, children in self._children.items():
            for child in (file for files in children.values() for file in files):
                if child != path:
                    found.setdefault(child, path)
        return found

    @cached_property
    def _paths(self) -> frozenset[str]:
        return frozenset(self._children)

    @cached_property
    def _targets(self) -> dict[str, list[str]]:
        """The files that are each a crate of their own, by directory."""
        found: dict[str, list[str]] = {}
        for path in sorted(self._paths):
            folder = PurePosixPath(path).parent
            if folder.name in _TARGET_DIRS:
                found.setdefault(folder.as_posix(), []).append(path)
        return found

    def child(self, path: str, inside: tuple[str, ...], name: str) -> str | None:
        found = None
        if inside:
            for folder in self._folders(path):
                found = found or _probe_rust_path("/".join((folder, *inside)), [name], self._paths)
        found = found or next(iter(self._children.get(path, {}).get(name, ())), None)
        if not inside:
            found = found or _probe_rust_path(_rust_module_dir(path), [name], self._paths)
        return found if found != path else None

    def children(self, path: str, name: str) -> tuple[str, ...]:
        return self._children.get(path, {}).get(name, ())

    def name_in(self, above: str, path: str) -> str | None:
        held = self._children.get(above, {})
        return next((name for name, files in held.items() if path in files), None)

    def has_symbol(self, path: str, symbol_id: str) -> bool:
        if path not in self._symbols:
            self._symbols[path] = frozenset(s.id for s in self._files[path].symbols)
        return symbol_id in self._symbols[path]

    @staticmethod
    def _folders(path: str) -> tuple[str, ...]:
        """Where the inline modules of *path* have their files, those of a crate root beside
        it whatever its name."""
        folder = PurePosixPath(path).parent
        beside = (folder.as_posix(),) if folder.name in _TARGET_DIRS else ()
        return (_rust_module_dir(path), *beside)

    def parents(self, path: str) -> Iterator[tuple[str, tuple[str, ...]]]:
        declaring = self._declared.get(path)
        above = tuple(self._above(path))
        # The inline modules between the two, where the directories show them.
        yield from (found for found in above if found[0] == declaring and found[1])
        if declaring is not None:
            yield declaring, ()
        yield from above

    def _above(self, path: str) -> Iterator[tuple[str, tuple[str, ...]]]:
        """The modules whose directory holds *path*, for one that only a macro declares
        (``automod::dir!``) or an inline module does (``mod utils { mod general; }``)."""
        file = PurePosixPath(path)
        if file.name in _CRATE_ROOTS:
            return
        at = file.parent.parent if file.name == "mod.rs" else file.parent
        inside: tuple[str, ...] = ()
        while True:
            files = _module_files_of_dir(at.as_posix())
            for above in (*files, *(self._targets.get(at.as_posix(), ()) if inside else ())):
                # Each file beside a ``tests/main.rs`` is a crate of its own.
                own = at.name in _TARGET_DIRS and PurePosixPath(above).name in _CRATE_ROOTS
                if above in self._paths and above != path and (inside or not own):
                    yield above, inside
            if at.parent == at:
                return
            at, inside = at.parent, (at.name, *inside)

    def crate(self, name: str, path: str) -> str | None:
        source = self._source_of(name, path)
        return _crate_root_file(source, self._files) if source is not None else None

    def files(self, root: str) -> Iterator[str]:
        pending, seen = [root], {root}
        while pending:
            path = pending.pop()
            yield path
            inner = {f for held in self._children.get(path, {}).values() for f in held} - seen
            seen |= inner
            pending += sorted(inner)


def rust_call_engine(
    files: Mapping[str, ParsedFile], source_of: Callable[[str, str], str | None]
) -> TypeEngine:
    """The engine that says what each name in the Rust of *files* calls or hands over.
    *source_of* gives the source directory of the crate a name means in a file."""
    return rust_engine(
        library_header("rust", "rust.rs"),
        (
            (path, parsed.flow)
            for path, parsed in files.items()
            if parsed.file_info.language == "rust" and parsed.flow is not None
        ),
        RustCrates(files, source_of),
    )


class RustScopes:
    def _rust_engine(self) -> CallEngine:
        """The engine that answers every Rust call (``_LanguageCallStrategies.engine``)."""
        files: Mapping[str, ParsedFile] = self._parsed_files  # type: ignore[attr-defined]
        return rust_call_engine(files, self._rust_crate_source)  # type: ignore[attr-defined]
