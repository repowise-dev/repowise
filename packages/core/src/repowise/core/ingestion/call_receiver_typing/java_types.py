"""The type engine of the repo's Java files."""

from __future__ import annotations

from functools import cache

from repowise.core.code_origin import path_origin

from ..models import ParsedFile
from ..parser.flow import library_modules
from ..resolvers.jvm_gradle import only_tests_see
from ..return_types import declared_return_type
from ..type_engine.engine import TypeEngine
from ..type_engine.facts import Header, Member, unpack_header
from ..type_engine.languages.java.frontend import java_engine
from ..type_engine.languages.java.kotlin import kotlin_header
from ..type_engine.neighbours import neighbour_header

#: More than any distance between two folders.
_MODULE = 1000


class JavaTypes:
    def _java_engine(self) -> TypeEngine:
        """The engine that answers every Java call (``_LanguageCallStrategies.engine``)."""
        parsed_files = self._parsed_files  # type: ignore[attr-defined]
        files, others = {}, {}
        for path, parsed in parsed_files.items():
            if parsed.flow is not None:
                if parsed.file_info.language == "java":
                    files[path] = parsed.flow
                elif parsed.file_info.language == "kotlin":
                    others[path] = parsed.flow
        declared = self._jvm_types() if others else ()  # type: ignore[attr-defined]
        neighbours = [
            (path, kotlin_header(path, unpack_header(flow), declared))
            for path, flow in sorted(others.items())
        ]
        neighbours += [
            (path, self._scala_header(path, parsed))
            for path, parsed in sorted(parsed_files.items())
            if files and parsed.file_info.language == "scala"
        ]
        return java_engine(library_modules("java"), files, neighbours, cache(self._java_distance))

    def _scala_header(self, path: str, parsed: ParsedFile) -> Header:
        """What Java sees of a Scala file: names, and the types of the same file that
        its methods are written to give."""
        index = self._get_jvm_index()  # type: ignore[attr-defined]
        space = (index.package_for_file(path) if index is not None else None) or ""
        derived = frozenset(relation.child_name for relation in parsed.heritage)
        header = neighbour_header(
            parsed.symbols, derived, lambda _: False, lambda _: False, marks_static=False
        )
        own = {t.name for t in header.types}
        gives = {s.id: declared_return_type(s.signature or "") for s in parsed.symbols}

        def typed(member: Member) -> Member:
            ret = gives.get(member.symbol_id or "")
            known = member._replace(mods=("public", *member.mods))
            return known._replace(ret=("n", ret, (), None)) if ret in own else known

        return Header(
            tuple(
                t._replace(space=space, members=tuple(map(typed, t.members))) for t in header.types
            )
        )

    def _java_distance(self, importer: str, candidate: str) -> int | None:
        """How far the file *candidate* is from the code of *importer*, for a type that
        several files declare: its own build and module first, tests last for production.
        None where the build of *importer* leaves it out."""
        if only_tests_see(importer, candidate):
            return None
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
