"""The type engine of the repo's C++ files."""

from __future__ import annotations

from functools import cached_property
from pathlib import Path

from ..cpp_active_arms import BuildFlags
from ..parser.flow import library_header
from ..type_engine.engine import TypeEngine
from ..type_engine.languages.cpp.frontend import cpp_engine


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
        )

    @cached_property
    def _cpp_build_flags(self) -> BuildFlags | None:
        root = self._repo_path  # type: ignore[attr-defined]
        return BuildFlags.of_repo(Path(root)) if root else None

    def _cpp_build_defines(self, name: str) -> bool | None:
        flags = self._cpp_build_flags
        return flags.defines(name) if flags is not None else None
