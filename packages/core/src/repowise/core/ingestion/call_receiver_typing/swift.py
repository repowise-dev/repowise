"""The type engine of the repo's Swift files."""

from __future__ import annotations

from collections.abc import Iterable
from functools import cache

from ...code_origin import path_origin
from ..models import ParsedFile
from ..parser.flow import library_header
from ..type_engine.engine import TypeEngine
from ..type_engine.languages.swift.foreign import FOREIGN_LANGUAGES, foreign_header
from ..type_engine.languages.swift.frontend import swift_engine
from .swift_abroad import shown_to_swift
from .swift_modules import Modules, Packages, Projects


class SwiftTypes:
    def _swift_engine(self) -> TypeEngine:
        """The engine that answers every Swift call (``_LanguageCallStrategies.engine``)."""
        by_language: dict[bool, dict[str, ParsedFile]] = {True: {}, False: {}}
        for path, parsed in self._parsed_files.items():  # type: ignore[attr-defined]
            language = parsed.file_info.language
            if language == "swift" or language in FOREIGN_LANGUAGES:
                by_language[language == "swift"][path] = parsed
        files, others = by_language[True], by_language[False]
        root = self._repo_path  # type: ignore[attr-defined]
        packages = Packages(root, files)
        projects = Projects(root, self._parsed_files)  # type: ignore[attr-defined]
        abroad, shown = shown_to_swift(root, others, packages, projects, self._ships)
        modules = Modules(packages, projects, files, abroad, self._may_reach)
        called = _called_names(files.values())
        return swift_engine(
            library_header("swift", "swift.swift"),
            {path: parsed.flow for path, parsed in files.items() if parsed.flow is not None},
            cache(modules.rank),
            modules,
            {s.id: foreign_header(s.symbols, s.bases, called) for s in shown},
        )

    def _ships(self, path: str) -> bool:
        return not self._is_test_code(path) and path_origin(path) == "production"  # type: ignore[attr-defined]

    def _may_reach(self, importer: str, candidate: str, taken_in: bool = False) -> bool:
        """Whether *importer* is built with *candidate* and may use it. *taken_in*: its
        manifest says that it is."""
        if not (taken_in or self._in_reach_of_build(importer, candidate)):  # type: ignore[attr-defined]
            return False
        return not self._ships_into_unshipped_file(importer, candidate)  # type: ignore[attr-defined]


def _called_names(files: Iterable[ParsedFile]) -> frozenset[str]:
    return frozenset(call.target_name for parsed in files for call in parsed.calls)
