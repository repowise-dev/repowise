"""The type engine of the repo's C++ files."""

from __future__ import annotations

import re
from collections.abc import Collection
from functools import cached_property
from pathlib import Path, PurePosixPath

from ...code_origin import path_origin
from ..cpp_active_arms import BuildFlags
from ..parser.flow import library_header
from ..type_engine.engine import TypeEngine
from ..type_engine.languages.cpp.frontend import cpp_engine

#: How far from shipped code a file is: a tool or an example is built with what ships, a test
#: with its mocks too.
_SHIPPED, _BESIDE, _TESTED = range(3)
_ORIGINS = {"test": _TESTED, "tooling": _BESIDE, "docs_example": _BESIDE}
#: A folder of code that stands in for other code, and the word of a file name that may say so.
_STAND_INS = re.compile(r"(?:^|/)(?:[Mm]ock|[Ff]ake|[Ss]tub)s?/")
_STAND_IN = re.compile(r"(?:(?<![A-Za-z])(?:mock|fake|stub)|Mock|Fake|Stub)s?(?![a-z])")

#: The languages whose files are built together with those of C++.
C_FAMILY = frozenset({"c", "cpp", "objectivec"})


def stand_ins(paths: Collection[str]) -> frozenset[str]:
    """Those of *paths* that are named as a mock of another one, ``ApiStub.cpp`` beside
    ``api.h``, or as a file of them, ``stubs.c``.

    The word alone says little: ``StubGenerator.cpp`` may well write stubs.
    """
    names = {_plain_name(PurePosixPath(path).stem) for path in paths}
    return frozenset(
        path
        for path in paths
        if (stem := PurePosixPath(path).stem) != (rest := _STAND_IN.sub("", stem))
        and (_plain_name(rest) in names or (not rest and stem.endswith("s")))
    )


def _plain_name(stem: str) -> str:
    """*stem* without what only spelling adds: ``net_client`` is ``NetClient``."""
    return re.sub(r"[\W_]", "", stem).lower()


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
            self._cpp_written_includes,
        )

    @cached_property
    def _cpp_builds(self) -> dict[str, int]:
        return {}

    def _cpp_build(self, path: str) -> int:
        """Whether the C or C++ file *path* ships, is a tool or an example, or a test or a mock."""
        build = self._cpp_builds.get(path)
        if build is None:
            is_tested = (
                self._is_test_code(path)  # type: ignore[attr-defined]
                or _STAND_INS.search(path)
                or path in self._cpp_stand_ins
            )
            build = self._cpp_builds[path] = (
                _TESTED if is_tested else _ORIGINS.get(path_origin(path), _SHIPPED)
            )
        return build

    @cached_property
    def _cpp_stand_ins(self) -> frozenset[str]:
        files = self._parsed_files.items()  # type: ignore[attr-defined]
        return stand_ins([path for path, parsed in files if parsed.file_info.language in C_FAMILY])

    def _built_apart(self, path: str, other: str) -> bool:
        """Is *other* what *path* is not built with: a mock for all but tests, and a tool or an
        example for shipped code?"""
        return self._cpp_build(other) > self._cpp_build(path)

    def _included_together(self, path: str, other: str) -> bool:
        """Does a written include lead *path* to *other*, or one file that *path* is built
        with to both?"""
        reached = self._c_written_includes  # type: ignore[attr-defined]
        return other in reached(path) or any(
            unit == other or other in reached(unit) for unit in self._cpp_units_around(path)
        )

    def _cpp_written_includes(self, path: str) -> list[str]:
        """The files of the repo that the includes of *path* name, in order."""
        parsed = self._parsed_files.get(path)  # type: ignore[attr-defined]
        written = parsed.imports if parsed is not None else ()
        return [imp.resolved_file for imp in written if imp.resolved_file]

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
            if parsed.file_info.language in C_FAMILY:
                written = self._cpp_written_includes(path)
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
