"""The type engine of the repo's PHP files."""

from __future__ import annotations

from pathlib import Path

from repowise.core.code_origin import path_origin

from ..composer import find_composer_manifests
from ..parser.flow import library_modules
from ..type_engine.engine import TypeEngine
from ..type_engine.languages.php.frontend import php_engine


class PhpTypes:
    def _php_engine(self) -> TypeEngine:
        """The engine that answers every PHP call (``_LanguageCallStrategies.engine``)."""
        files: dict[str, bytes] = {}
        unread: set[str] = set()
        for path, parsed in self._parsed_files.items():  # type: ignore[attr-defined]
            if parsed.file_info.language != "php":
                continue
            if parsed.flow is not None:
                files[path] = parsed.flow
            else:
                unread.update(symbol.name.lower() for symbol in parsed.symbols)
        library = library_modules("php")
        if not self._uses_laravel():
            library = {name: held for name, held in library.items() if name != "laravel_helpers"}
        return php_engine(library, files, frozenset(unread), _is_shipped)

    def _uses_laravel(self) -> bool:
        """Whether a manifest of the repo names Laravel or a part of it, whose helpers have
        names that any code may use (``app()``, ``with()``)."""
        root = self._repo_path  # type: ignore[attr-defined]
        manifests = find_composer_manifests(Path(root)) if root else []
        return any(
            package.startswith(("laravel/", "illuminate/"))
            for manifest in manifests
            for package in (manifest.name, *manifest.requires)
        )


def _is_shipped(path: str) -> bool:
    return path_origin(path) == "production"
