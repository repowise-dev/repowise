"""The type engine of the repo's Swift files."""

from __future__ import annotations

from collections.abc import Iterable
from functools import cache

from ..models import ParsedFile
from ..parser.flow import library_header
from ..type_engine.engine import TypeEngine
from ..type_engine.languages.swift.foreign import FOREIGN_LANGUAGES, foreign_header
from ..type_engine.languages.swift.frontend import swift_engine
from .swift_abroad import shown_to_swift
from .swift_modules import Modules, Packages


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
        shown = shown_to_swift(root, others, packages)
        modules = Modules(packages, files, [s.module for s in shown], self._in_reach_of_build)  # type: ignore[attr-defined]
        called = _called_names(files.values())
        return swift_engine(
            library_header("swift", "swift.swift"),
            {path: parsed.flow for path, parsed in files.items() if parsed.flow is not None},
            cache(modules.rank),
            modules,
            {s.module.id: foreign_header(s.symbols, called) for s in shown},
        )


def _called_names(files: Iterable[ParsedFile]) -> frozenset[str]:
    return frozenset(call.target_name for parsed in files for call in parsed.calls)
