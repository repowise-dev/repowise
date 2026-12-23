"""The type engine of the repo's PHP files."""

from __future__ import annotations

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
                unread.update(symbol.name for symbol in parsed.symbols)
        return php_engine(library_modules("php"), files, frozenset(unread))
