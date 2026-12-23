"""The type engine of the repo's Python files."""

from __future__ import annotations

from collections.abc import Iterator

from ..parser.flow import library_modules
from ..type_engine.engine import TypeEngine
from ..type_engine.languages.python.frontend import python_engine
from ..type_engine.languages.python.modules import PythonImport


class PythonTypes:
    """The type engine of the repo's Python files."""

    def _python_engine(self) -> TypeEngine:
        """The engine that answers every Python call (``_LanguageCallStrategies.engine``)."""
        files = {
            path: parsed.flow
            for path, parsed in self._parsed_files.items()  # type: ignore[attr-defined]
            if parsed.file_info.language == "python" and parsed.flow is not None
        }
        library = {f"~{name}": header for name, header in library_modules("python").items()}
        return python_engine(library, files, self._python_imports)

    def _python_imports(self, path: str) -> Iterator[PythonImport]:
        for held in self._parsed_files[path].imports:  # type: ignore[attr-defined]
            names = tuple((b.exported_name, b.source_file) for b in held.bindings if b.local_name != "*")
            yield held.module_path, held.resolved_file, names
