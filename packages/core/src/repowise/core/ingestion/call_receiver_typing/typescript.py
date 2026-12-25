"""The type engine of the repo's TypeScript and JavaScript files."""

from __future__ import annotations

from collections.abc import Iterator

from ..extractors.synthetic_symbols.sfc_component import component_name
from ..parser.flow import library_modules
from ..type_engine.engine import TypeEngine
from ..type_engine.languages.typescript.frontend import typescript_engine

_LANGUAGES = frozenset({"typescript", "javascript"})


class TypeScriptTypes:
    """The type engine of the repo's TypeScript and JavaScript files."""

    def _typescript_engine(self) -> TypeEngine:
        """The engine that answers their calls (``_LanguageCallStrategies.engine``). Both
        are one program: each imports the other's files."""
        files = {
            path: parsed.flow
            for path, parsed in self._parsed_files.items()  # type: ignore[attr-defined]
            if parsed.file_info.language in _LANGUAGES and parsed.flow is not None
        }
        library = {f"~{name}": header for name, header in library_modules("typescript").items()}
        return typescript_engine(library, files, self._typescript_imports, self._other_language_symbol)

    def _typescript_imports(self, path: str) -> Iterator[tuple[str, str | None]]:
        for held in self._parsed_files[path].imports:  # type: ignore[attr-defined]
            yield held.module_path, held.resolved_file

    def _other_language_symbol(self, path: str, module: str, name: str) -> str | None:
        """What *name*, imported in *path* from a file the engine does not read, binds."""
        for held in self._parsed_files[path].imports:  # type: ignore[attr-defined]
            source = self._parsed_files.get(held.resolved_file or "")  # type: ignore[attr-defined]
            if held.module_path != module or source is None or source.file_info.language in _LANGUAGES:
                continue
            named = [b for b in held.bindings if b.exported_name == name]
            # An Apex method is a default import that names the method.
            bound = named or (held.bindings if name == "default" else [])
            if len(bound) != 1:
                continue
            component = component_name(source.file_info.path, source.file_info.language)
            wanted = component if component and name == "default" else bound[0].exported_name
            return self._published(held.resolved_file, wanted or name)  # type: ignore[attr-defined, no-any-return]
        return None
