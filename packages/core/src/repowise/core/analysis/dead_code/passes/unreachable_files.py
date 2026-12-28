"""The unreachable-file pass: files nothing can reach that are not tests, fixtures or config."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from ....code_origin import code_origin
from ....ingestion.languages.families import calling_family
from ....ingestion.languages.registry import REGISTRY
from ..constants import (
    _DEAD_CODE_EXEMPT_LANGUAGES,
    _NAMESPACE_IMPORT_LANGUAGES,
    _NON_CODE_LANGUAGES,
    _WEAK_RESOLVER_LANGUAGES,
    _is_fixture_path,
)
from ..cpp_reachability import is_cpp_source_path
from ..file_reachability import is_file_reachable
from ..finding_helpers import _LINES_UNKNOWN, _is_synthetic_node
from ..mentions import searchable_token
from ..models import DeadCodeFindingData, DeadCodeKind
from ..risk_factors import (
    WEAK_DOUBT_CONFIDENCE,
    Doubt,
    path_risk_factors,
    risk_evidence,
)
from ..symbol_rules import _TYPE_DECLARATION_KINDS, _is_public_top_level

if TYPE_CHECKING:
    from ..analyzer import DeadCodeAnalyzer


#: Declarations whose name another file writes to use the file: a module
#: (Elixir ``defmodule``, Ruby ``module``). A type's name is
#: ``clamp_named_types``' question, asked after the passes.
_NAMED_DECLARATION_KINDS: frozenset[str] = frozenset({"module"})

#: Languages where the folder is the unit of use, so an unreached one is one unused package.
_FOLDER_IS_UNIT: frozenset[str] = frozenset({"go"})


class UnreachableFilePass:
    """Scores each file the shared reachability predicate cannot reach."""

    def __init__(self, ctx: DeadCodeAnalyzer) -> None:
        self.ctx = ctx
        self.graph = ctx.graph
        self._origins: dict[str, str] = {}

    def candidates(self, whitelist: set[str]) -> list[tuple[str, dict]]:
        """The files nothing can reach that are not tests, fixtures, or config."""
        # The rescues do not vary by candidate: build them once per pass.
        rescues = self.ctx._reachability_rescues(whitelist)
        candidates: list[tuple[str, dict]] = []

        for node in self.graph.nodes():
            if _is_synthetic_node(str(node)):
                continue

            node_data = self.graph.nodes[node]
            # The question is about files, and most graph nodes are symbols.
            if node_data.get("node_type") == "symbol":
                continue
            # These skips are scoping, not reachability; every reachability
            # rule lives in :func:`is_file_reachable`, which the overview
            # assembler shares so the two cannot disagree.
            if node_data.get("language", "unknown") in _DEAD_CODE_EXEMPT_LANGUAGES:
                continue
            if node_data.get("is_test", False):
                continue
            if _is_fixture_path(str(node)):
                continue
            # Package managers load manifests by name. Exempt the file from
            # deletion findings without making its unused symbols flow entries.
            if REGISTRY.is_package_manifest(str(node)):
                continue

            if is_file_reachable(str(node), self.graph, rescues):
                continue
            candidates.append((str(node), node_data))
        for path, _ in candidates:
            self.ctx.mentions.expect(self._names_of(path) | self._types_of(path), [path])
        return candidates

    def findings(self, candidates: list[tuple[str, dict]]) -> list[DeadCodeFindingData]:
        """One scored finding for each of *candidates*."""
        mentions = self._production_mentions(candidates)
        return [
            self._make_unreachable_finding(path, node_data, mentions.get(path))
            for path, node_data in candidates
        ]

    def _names_of(self, path: str) -> set[bytes]:
        """What another file writes to use *path*: its stem and its declared names.

        A dotted module name (``AppWeb.HealthController``) is searched by its
        last segment, the part every spelling of it shares.
        """
        names = [PurePosixPath(path).stem]
        names += [
            sym["name"].replace("::", ".").rsplit(".", 1)[-1]
            for _, sym in self.ctx._defined_symbols(path)
            if _is_public_top_level(sym, _NAMED_DECLARATION_KINDS)
        ]
        return {searchable_token(name) for name in names} - {b""}

    def _types_of(self, path: str) -> set[bytes]:
        """The names ``clamp_named_types`` asks about once the file has a finding."""
        return {
            searchable_token(sym["name"])
            for _, sym in self.ctx._defined_symbols(path)
            if _is_public_top_level(sym, _TYPE_DECLARATION_KINDS)
        }

    def _production_mentions(
        self, candidates: list[tuple[str, dict]]
    ) -> dict[str, tuple[str, str]]:
        """``path -> (writer, name)`` for each candidate production code names.

        A writer counts only when
        it is a code file of the candidate's language whose origin is production
        and that is not itself a candidate: a test naming its subject, a doc
        listing it, a file in another language or another unreachable file
        says nothing about runtime use. A name is not proof
        of use, so this caps a finding and never drops it. Ceiling: a common
        stem (``utils``) matches by coincidence, which can only cap a dead file
        too low, the safe direction.
        """
        if not candidates or not self.ctx._source_map:
            return {}
        wanted = {path: self._names_of(path) for path, _ in candidates}
        languages = {path: calling_family(data.get("language") or "") for path, data in candidates}
        writers = self.ctx.mentions.writers(set().union(*wanted.values()), parts=True)
        mentions: dict[str, tuple[str, str]] = {}
        for path, names in wanted.items():
            found = sorted(
                (writer, name.decode())
                for name in names
                for writer in writers.get(name, ())
                if writer not in wanted
                and self._is_code(writer)
                and calling_family(self.graph.nodes[writer].get("language") or "") == languages[path]
                and self._is_production(writer)
            )
            if found:
                mentions[path] = found[0]
        return mentions

    def _is_code(self, path: str) -> bool:
        """Whether the graph reads *path* as code, not docs, data or config."""
        language = self.graph.nodes[path].get("language") if path in self.graph else None
        return language is not None and language not in _NON_CODE_LANGUAGES

    def _is_production(self, path: str) -> bool:
        """Whether ``code_origin`` reads *path* as production code."""
        if path not in self._origins:
            self._origins[path] = code_origin(
                path,
                self.ctx._source_map.get(path),
                is_test=self.graph.nodes[path].get("is_test"),
                repo_root=self.ctx._repo_root,
            )
        return self._origins[path] == "production"

    def _make_unreachable_finding(
        self,
        node: str,
        node_data: dict,
        mention: tuple[str, str] | None = None,
    ) -> DeadCodeFindingData:
        """The finding for one file nothing reaches, with every doubt the graph shows.

        *mention* is ``(writer, name)`` when production code writes the file's
        name (see :meth:`_production_mentions`).
        """
        # A compilation unit reaching here is one no build file claims (a
        # claimed one is rescued as build_listed).
        compilation_unit = is_cpp_source_path(node)
        risk_factors = path_risk_factors(node)
        lines = self.ctx._file_line_count(node)
        finding = DeadCodeFindingData(
            kind=DeadCodeKind.UNREACHABLE_FILE,
            file_path=node,
            symbol_name=None,
            symbol_kind=None,
            confidence=WEAK_DOUBT_CONFIDENCE,
            reason=(
                "No build file lists this source file"
                if compilation_unit
                else "File has no importers (in_degree=0)"
            ),
            lines=lines,
            evidence=[
                "No build file the index reads (CMake, MSBuild, SCons, setup.py, "
                "an Unreal module) compiles this source file, and nothing includes "
                "a compilation unit, so having no importer is weak evidence"
                if compilation_unit
                else "in_degree=0 (no files import this)"
            ],
            # A whole file is a review candidate, never deletion-ready: see
            # ``REVIEW_ONLY_KINDS``.
            safe_to_delete=False,
            risk_factors=list(risk_factors),
            **self.ctx._git_fields(node),
        )
        self._doubt_missing_importer(finding, node_data.get("language"), mention)
        # Nothing ever includes a ``.c``/``.cpp``: the build compiles it, and a
        # Makefile wildcard or a Bazel glob the index cannot read may list it.
        # Its line opens the evidence, in place of the in-degree one.
        if compilation_unit:
            finding.doubt(Doubt.UNCLAIMED_UNIT)
        if lines is None:
            finding.evidence.append(_LINES_UNKNOWN)
        return finding

    def _doubt_missing_importer(
        self,
        finding: DeadCodeFindingData,
        language: str | None,
        mention: tuple[str, str] | None,
    ) -> None:
        """Raise each doubt that a missing importer means the file is unused."""
        path = finding.file_path
        if self.ctx._in_dynamic_package(path):
            # A compilation unit is never imported, so the line says nothing about it.
            line = "Package uses dynamic imports or runtime-resolved edges"
            finding.doubt(Doubt.RUNTIME_FOLDER, None if is_cpp_source_path(path) else line)
        if finding.risk_factors:
            finding.doubt(Doubt.RUNTIME_PATH, risk_evidence(finding.risk_factors))
        # Reached without an edge (a same-namespace ``new T()``).
        if language in _NAMESPACE_IMPORT_LANGUAGES:
            finding.doubt(
                Doubt.NAMESPACE_IMPORT,
                "Imported by namespace, not by file, so having no importer is weak evidence",
            )
        if language in _WEAK_RESOLVER_LANGUAGES:
            finding.doubt(
                Doubt.WEAK_LANGUAGE,
                f"Some {language} references resolve to no file, "
                "so having no importer is weak evidence",
            )
        if mention:
            finding.doubt(
                Doubt.NAMED_IN_PRODUCTION,
                f"Its name '{mention[1]}' is written in {mention[0]}, "
                "which may use it without an import",
            )


def unreached_folders(findings: Iterable[DeadCodeFindingData], graph: Any) -> dict[str, str]:
    """``{path: line}`` for each unreachable file in a folder where nothing is reached.

    One unreached file among used ones was left behind; a whole unreached folder
    says as much about what the graph can see. It takes two files of one language,
    and tests do not count.
    """
    unreached = {f.file_path for f in findings if f.kind is DeadCodeKind.UNREACHABLE_FILE}
    folders: dict[tuple[str, str], list[str]] = defaultdict(list)
    for path in unreached:
        folders[_folder(path), graph.nodes[path].get("language") or ""].append(path)
    wanted = {
        key for key, paths in folders.items() if len(paths) > 1 and key[1] not in _FOLDER_IS_UNIT
    }
    for node, data in graph.nodes(data=True) if wanted else ():
        if data.get("node_type") == "symbol" or data.get("is_test") or node in unreached:
            continue
        wanted.discard((_folder(str(node)), data.get("language") or ""))
    line = "No file in its folder is reached, so something may load the folder"
    return {path: line for key in wanted for path in folders[key]}


def _folder(path: str) -> str:
    return path.rpartition("/")[0]
