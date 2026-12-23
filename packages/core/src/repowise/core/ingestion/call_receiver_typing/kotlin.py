"""The type engine of the repo's Kotlin files."""

from __future__ import annotations

from repowise.core.code_origin import path_origin

from ..models import ParsedFile
from ..parser.flow import library_modules
from ..resolvers.jvm_gradle import declaration_rank
from ..return_types import signature_parameters
from ..type_engine.engine import TypeEngine
from ..type_engine.facts import REST, Header, Member, Param
from ..type_engine.languages.kotlin.frontend import kotlin_engine
from ..type_engine.neighbours import neighbour_header


class KotlinTypes:
    def _kotlin_engine(self) -> TypeEngine:
        """The engine that answers every Kotlin call (``_LanguageCallStrategies.engine``)."""
        parsed_files = self._parsed_files  # type: ignore[attr-defined]
        files = {
            path: parsed.flow
            for path, parsed in parsed_files.items()
            if parsed.file_info.language == "kotlin" and parsed.flow is not None
        }
        java = [
            (path, _java_header(parsed, self._java_package(path)))
            for path, parsed in parsed_files.items()
            if parsed.file_info.language == "java"
        ]
        ranks: dict[tuple[str, str, bool], int | None] = {}

        def rank(importer: str, candidate: str, is_expect: bool) -> int | None:
            key = (importer, candidate, is_expect)
            if key not in ranks:
                ranks[key] = self._kotlin_rank(importer, candidate, is_expect)
            return ranks[key]

        return kotlin_engine(library_modules("kotlin"), files, java, rank)

    def _java_package(self, path: str) -> str:
        index = self._get_jvm_index()  # type: ignore[attr-defined]
        return (index.package_for_file(path) if index is not None else None) or ""

    def _kotlin_rank(self, importer: str, candidate: str, is_expect: bool) -> int | None:
        """How directly *importer* sees a declaration of *candidate*, None for not at all.
        Of two it sees equally, production code comes before a test's."""
        if not self._in_reach_of_build(importer, candidate):  # type: ignore[attr-defined]
            return None
        graph = self._get_source_set_graph()  # type: ignore[attr-defined]
        rank = declaration_rank(importer, candidate, is_expect, graph)
        return None if rank is None else 2 * rank + (path_origin(candidate) != "production")


def _java_header(parsed: ParsedFile, space: str) -> Header:
    """What a Java file declares, by name and number of parameters."""
    derived = frozenset(relation.child_name for relation in parsed.heritage)
    header = neighbour_header(
        parsed.symbols, derived, lambda _: False, lambda _: False, marks_static=True
    )
    takes = {
        symbol.id: _parameters(signature_parameters(symbol.signature or ""))
        for symbol in parsed.symbols
        if symbol.kind in ("method", "function")
    }

    def counted(member: Member) -> Member:
        known = takes.get(member.symbol_id or "")
        return member if known is None else member._replace(params=known)

    return Header(
        tuple(
            t._replace(space=space, members=tuple(map(counted, t.members))) for t in header.types
        )
    )


def _parameters(written: list[str] | None) -> tuple[Param, ...] | None:
    if written is None:
        return None
    return tuple(
        Param(f"p{i}", None, REST if "..." in one else None) for i, one in enumerate(written)
    )
