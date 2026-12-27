"""The type engine of the repo's C++ files."""

from __future__ import annotations

import re
from functools import cached_property
from pathlib import Path

from ...code_origin import path_origin
from ..cpp_active_arms import BuildFlags
from ..parser.flow import library_header
from ..type_engine.engine import TypeEngine
from ..type_engine.languages.cpp.frontend import cpp_engine

_UNSHIPPED_ORIGINS = frozenset({"test", "tooling", "docs_example"})
#: A folder or a word of a file name that says the code stands in for other code.
_STAND_IN = re.compile(r"(?:(?<![A-Za-z])(?:mock|fake|stub)|Mock|Fake|Stub)s?(?![a-z])")


class CppTypes:
    def _cpp_engine(self) -> TypeEngine:
        """The engine that answers every C++ call (``_LanguageCallStrategies.engine``)."""
        files = {
            path: parsed.flow
            for path, parsed in self._parsed_files.items()  # type: ignore[attr-defined]
            if parsed.file_info.language == "cpp" and parsed.flow is not None
        }
        return cpp_engine(
            library_header("cpp", "cpp.h"),
            files.items(),
            self._cpp_include_closure,  # type: ignore[attr-defined]
            self._decl_to_def.get,  # type: ignore[attr-defined]
            self._cpp_build_defines,
            self._built_apart,
            self._included_together,
        )

    @cached_property
    def _shipped_cpp(self) -> dict[str, bool]:
        return {}

    def _is_shipped_cpp(self, path: str) -> bool:
        """Is the C or C++ file *path* no test, tool, example or mock?"""
        shipped = self._shipped_cpp.get(path)
        if shipped is None:
            shipped = self._shipped_cpp[path] = not (
                self._is_test_code(path)  # type: ignore[attr-defined]
                or path_origin(path) in _UNSHIPPED_ORIGINS
                or _STAND_IN.search(path)
            )
        return shipped

    def _built_apart(self, path: str, other: str) -> bool:
        """Is *path* shipped, and *other* what shipped code is not built with?"""
        return not self._is_shipped_cpp(other) and self._is_shipped_cpp(path)

    def _included_together(self, path: str, other: str) -> bool:
        """Does a written include lead *path* to *other*, or one file that *path* is built
        with to both?"""
        reached = self._c_written_includes  # type: ignore[attr-defined]
        return other in reached(path) or any(
            unit == other or other in reached(unit) for unit in self._cpp_units_around(path)
        )

    def _cpp_units_around(self, path: str) -> set[str]:
        """The files whose written includes lead to *path*, but for tests of shipped code."""
        found = self._cpp_around.get(path)
        if found is None:
            found, pending = set(), [path]
            while pending:
                for unit in self._cpp_written_includers.get(pending.pop(), ()):
                    if unit not in found and not self._built_apart(path, unit):
                        found.add(unit)
                        pending.append(unit)
            self._cpp_around[path] = found
        return found

    @cached_property
    def _cpp_around(self) -> dict[str, set[str]]:
        return {}

    @cached_property
    def _cpp_written_includers(self) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for path, parsed in self._parsed_files.items():  # type: ignore[attr-defined]
            if parsed.file_info.language in ("c", "cpp", "objectivec"):
                written = [imp.resolved_file for imp in parsed.imports if imp.resolved_file]
                for header in (*written, *self._cpp_precompiled(path)):  # type: ignore[attr-defined]
                    found.setdefault(header, []).append(path)
        return found

    @cached_property
    def _cpp_build_flags(self) -> BuildFlags | None:
        root = self._repo_path  # type: ignore[attr-defined]
        return BuildFlags.of_repo(Path(root)) if root else None

    def _cpp_build_defines(self, name: str) -> bool | None:
        flags = self._cpp_build_flags
        return flags.defines(name) if flags is not None else None
