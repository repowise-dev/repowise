"""The type engine of the repo's Java files."""

from __future__ import annotations

from functools import cache

from repowise.core.code_origin import path_origin

from ..parser.flow import library_modules
from ..type_engine.engine import TypeEngine
from ..type_engine.languages.java.frontend import java_engine

#: More than any distance between two folders.
_MODULE = 1000


class JavaTypes:
    def _java_engine(self) -> TypeEngine:
        """The engine that answers every Java call (``_LanguageCallStrategies.engine``)."""
        files = {
            path: parsed.flow
            for path, parsed in self._parsed_files.items()  # type: ignore[attr-defined]
            if parsed.file_info.language == "java" and parsed.flow is not None
        }
        return java_engine(library_modules("java"), files, (), cache(self._java_distance))

    def _java_distance(self, importer: str, candidate: str) -> int:
        """How far the file *candidate* is from the code of *importer*, for a type that
        several files declare: its own build and module first, tests last for production."""
        far = self._get_source_set_graph().module_distance(  # type: ignore[attr-defined]
            importer, candidate
        )
        if not self._in_reach_of_build(importer, candidate):  # type: ignore[attr-defined]
            far += 4
        if path_origin(candidate) != "production" and path_origin(importer) == "production":
            far += 8
        one, two = importer.split("/")[:-1], candidate.split("/")[:-1]
        shared = 0
        while shared < min(len(one), len(two)) and one[shared] == two[shared]:
            shared += 1
        return far * _MODULE + len(one) + len(two) - 2 * shared
