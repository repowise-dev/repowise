"""The type engine of the repo's Kotlin files."""

from __future__ import annotations

from functools import cache

from repowise.core.code_origin import path_origin

from ..parser.flow import library_modules
from ..resolvers.jvm_gradle import declaration_rank
from ..type_engine.engine import TypeEngine
from ..type_engine.facts import unpack_header
from ..type_engine.languages.kotlin.frontend import kotlin_engine
from ..type_engine.languages.kotlin.java import java_header

#: The rank in its module of a source set that a file may see, but nothing read says so.
_UNREAD_SET = 30
#: More than any rank in one module.
_MODULE = 100


class KotlinTypes:
    def _kotlin_engine(self) -> TypeEngine:
        """The engine that answers every Kotlin call (``_LanguageCallStrategies.engine``)."""
        parsed_files = self._parsed_files  # type: ignore[attr-defined]
        files = {
            path: parsed.flow
            for path, parsed in parsed_files.items()
            if parsed.file_info.language == "kotlin" and parsed.flow is not None
        }
        others = {
            path: parsed.flow
            for path, parsed in parsed_files.items()
            if parsed.file_info.language == "java" and parsed.flow is not None
        }
        declared = self._jvm_types() if others else ()
        java = [
            (path, java_header(unpack_header(flow), declared)) for path, flow in others.items()
        ]
        return kotlin_engine(
            library_modules("kotlin"), files, java, cache(self._kotlin_rank), cache(self._sees)
        )

    def _jvm_types(self) -> frozenset[str]:
        """The names of the types that the Java and Kotlin files declare."""
        return frozenset(
            symbol.name
            for parsed in self._parsed_files.values()  # type: ignore[attr-defined]
            if parsed.file_info.language in ("java", "kotlin")
            for symbol in parsed.symbols
            if symbol.kind in ("class", "interface", "enum")
        )

    def _sees(self, importer: str, candidate: str) -> bool:
        """Whether *importer* may see a declaration of *candidate* at all."""
        return self._distance_in_module(importer, candidate, False) is not None

    def _distance_in_module(self, importer: str, candidate: str, is_expect: bool) -> int | None:
        if not self._in_reach_of_build(importer, candidate):  # type: ignore[attr-defined]
            return None
        graph = self._get_source_set_graph()  # type: ignore[attr-defined]
        rank = declaration_rank(importer, candidate, is_expect, graph)
        if rank is not None:
            return rank
        scope = graph.scope(importer, candidate)
        return _UNREAD_SET if scope and scope[0].may_see(scope[1], scope[2]) else None

    def _kotlin_rank(self, importer: str, candidate: str, is_expect: bool) -> int | None:
        """How directly *importer* sees a declaration of *candidate*, None for not at all.

        Its own module comes first, then those its build script names. A set it may see by
        an edge nobody could read comes last in its module, and tests come after everything
        for production code.
        """
        rank = self._distance_in_module(importer, candidate, is_expect)
        if rank is None:
            return None
        test = path_origin(candidate) != "production"
        far = self._get_source_set_graph().module_distance(  # type: ignore[attr-defined]
            importer, candidate
        )
        if test and path_origin(importer) == "production":
            far += 3
        return far * _MODULE + 2 * rank + test
