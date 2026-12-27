"""The type engine of the repo's Swift files."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from functools import cache
from pathlib import Path

from ..models import ParsedFile, Symbol
from ..parser.flow import library_header
from ..resolvers.swift_spm import parse_package_swift
from ..type_engine.engine import TypeEngine
from ..type_engine.languages.swift.foreign import FOREIGN_LANGUAGES, foreign_header
from ..type_engine.languages.swift.frontend import swift_engine
from ..type_engine.languages.swift.names import FAR

_MANIFEST = "Package.swift"
#: How directly a file sees one of its own module, of a module it imports, and of one
#: nothing is known of. What its build reaches otherwise is :data:`FAR`.
_OWN, _IMPORTED, _NEAR = 1, 2, 3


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
            library_header("swift", "swift.swift"),
            facts,
            cache(modules.rank),
            modules.names,
            modules.of,
            foreign_header(self._abroad(), self._called_names(files.values())),
        )

    def _abroad(self) -> Iterable[Symbol]:
        """What the files of other languages in the build declare."""
        for parsed in self._parsed_files.values():  # type: ignore[attr-defined]
            if parsed.file_info.language in FOREIGN_LANGUAGES:
                yield from parsed.symbols

    @staticmethod
    def _called_names(files: Iterable[ParsedFile]) -> frozenset[str]:
        return frozenset(call.target_name for parsed in files for call in parsed.calls)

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
        self._in_reach = in_reach
        self._imports = {
            path: frozenset(re.split(r"\W", i.module_path)[0] for i in parsed.imports)
            for path, parsed in files.items()
        }
        self.names = frozenset(targets).union(*self._imports.values())
        homes = {**self._by_folder(files), **targets}
        self._homes = sorted(
            ((f"{where}/", name) for name, where in homes.items()), key=lambda h: -len(h[0])
        )
        self._module = {path: self._module_of(path) for path in files}

    def _by_folder(self, files: Iterable[str]) -> dict[str, str]:
        """Where the modules that some file imports stand, for a manifest that works its
        targets out: in the folder of their name in ``Sources``."""
        found: dict[str, str] = {}
        for path in files:
            before, _, inside = f"/{path}".rpartition("/Sources/")
            name, _, rest = inside.partition("/")
            if rest and name in self.names:
                found.setdefault(name, f"{before}/Sources/{name}".strip("/"))
        return found

    def of(self, path: str) -> str | None:
        """The module the file *path* is in, None where nothing says."""
        return self._module.get(path)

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
        return _NEAR if other is None else FAR
