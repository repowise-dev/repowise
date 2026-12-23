"""The type engine of the repo's Swift files."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from functools import cache
from pathlib import Path

from ..models import ParsedFile
from ..parser.flow import library_header
from ..resolvers.swift_spm import parse_package_swift
from ..type_engine.engine import TypeEngine
from ..type_engine.languages.swift.frontend import swift_engine

_MANIFEST = "Package.swift"
#: How directly a file sees one of its own module, of a module it imports, and of another
#: that its build reaches. The library's own names come before the last.
_OWN, _IMPORTED, _NEAR, _FAR = 1, 2, 3, 20


class SwiftTypes:
    def _swift_engine(self) -> TypeEngine:
        """The engine that answers every Swift call (``_LanguageCallStrategies.engine``)."""
        files = {
            path: parsed
            for path, parsed in self._parsed_files.items()  # type: ignore[attr-defined]
            if parsed.file_info.language == "swift"
        }
        modules = _Modules(self._swift_targets(files), files, self._in_reach_of_build)  # type: ignore[attr-defined]
        facts = {path: parsed.flow for path, parsed in files.items() if parsed.flow is not None}
        return swift_engine(
            library_header("swift", "swift.swift"), facts, cache(modules.rank), modules.names
        )

    def _swift_targets(self, files: Iterable[str]) -> dict[str, str]:
        """The source directory of each target the repo's package manifests name."""
        root = self._repo_path  # type: ignore[attr-defined]
        targets: dict[str, str] = {}
        for path in files if root else ():
            package, _, name = path.rpartition("/")
            if name != _MANIFEST:
                continue
            for target, inside in parse_package_swift(Path(root) / path).items():
                targets.setdefault(target, f"{package}/{inside}".strip("/"))
        return targets


class _Modules:
    """Which module each file is in, and which it imports."""

    def __init__(
        self,
        targets: Mapping[str, str],
        files: Mapping[str, ParsedFile],
        in_reach: Callable[[str, str], bool],
    ) -> None:
        self._homes = sorted(
            ((f"{where}/", name) for name, where in targets.items()), key=lambda h: -len(h[0])
        )
        self._in_reach = in_reach
        self._imports = {
            path: frozenset(i.module_path.partition(".")[0] for i in parsed.imports)
            for path, parsed in files.items()
        }
        self._module = {path: self._module_of(path) for path in files}
        self.names = frozenset(targets).union(*self._imports.values())

    def _module_of(self, path: str) -> str | None:
        return next((name for where, name in self._homes if path.startswith(where)), None)

    def rank(self, importer: str, candidate: str) -> int | None:
        """How directly *importer* sees a declaration of *candidate*, None for not at all."""
        own, other = self._module.get(importer), self._module.get(candidate)
        if own is not None and own == other:
            return _OWN
        if other is not None and other in self._imports.get(importer, ()):
            return _IMPORTED
        if not self._in_reach(importer, candidate):
            return None
        return _NEAR if own is None or other is None else _FAR
