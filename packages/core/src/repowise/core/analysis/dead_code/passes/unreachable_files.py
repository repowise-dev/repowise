"""The unreachable-file pass: files nothing can reach that are not tests, fixtures or config."""

from __future__ import annotations

from datetime import datetime
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from ....code_origin import code_origin
from ....ingestion.languages.families import calling_family
from ....ingestion.languages.registry import REGISTRY
from ..constants import (
    _DEAD_CODE_EXEMPT_LANGUAGES,
    _NAMESPACE_IMPORT_LANGUAGES,
    _NON_CODE_LANGUAGES,
    _is_fixture_path,
)
from ..cpp_reachability import is_cpp_source_path
from ..file_reachability import is_file_reachable
from ..finding_helpers import _LINES_UNKNOWN, _is_synthetic_node
from ..models import DeadCodeFindingData, DeadCodeKind
from ..name_occurrences import file_identifiers, occurrence_files, searchable_token
from ..risk_factors import (
    DOUBT_CONFIDENCE,
    NO_GIT_SIGNAL_CONFIDENCE,
    Doubt,
    path_risk_factors,
    risk_evidence,
)
from ..symbol_rules import _is_public_top_level

if TYPE_CHECKING:
    from ..analyzer import DeadCodeAnalyzer


#: ``(days, confidence)`` rungs for a file with no commit in 90 days, oldest
#: first. ``_is_old`` uses strict >, so days-1 gives >= semantics: a year or
#: more untouched is 1.0, very likely dead.
_GIT_AGE_RUNGS: tuple[tuple[int, float], ...] = ((364, 1.0), (179, 0.9), (89, 0.8))

#: Languages where having no importer is weak evidence. Every language whose
#: import support is not "full" (Elixir, Scala, F# and the regex-tier
#: resolvers), plus three whose file edges miss common live shapes: PHP
#: computed includes (``require_once(__DIR__ . '/x.php')``), Ruby constants
#: Zeitwerk autoloads, and Swift same-module types (44% call precision measured
#: on one app). An unreachable file has no edge by definition, so no edge-level
#: fact can lift it; a language leaves this set when its resolver closes the gap.
_WEAK_RESOLVER_LANGUAGES: frozenset[str] = frozenset(
    tag for tag, tier in REGISTRY.import_support_map().items() if tier != "full"
) | {"php", "ruby", "swift"}

#: Declarations whose name another file writes to use the file: a module
#: (Elixir ``defmodule``, Ruby ``module``). A type's name is
#: ``clamp_named_types``' question, asked after the passes.
_NAMED_DECLARATION_KINDS: frozenset[str] = frozenset({"module"})

class UnreachableFilePass:
    """Scores each file the shared reachability predicate cannot reach."""

    def __init__(self, ctx: DeadCodeAnalyzer) -> None:
        self.ctx = ctx
        self.graph = ctx.graph
        self._origins: dict[str, str] = {}

    def run(
        self,
        whitelist: set[str],
    ) -> list[DeadCodeFindingData]:
        """Detect files nothing can reach that are not tests, fixtures, or config."""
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

    def _production_mentions(
        self, candidates: list[tuple[str, dict]]
    ) -> dict[str, tuple[str, str]]:
        """``path -> (writer, name)`` for each candidate production code names.

        One identifier scan over the indexed source. A writer counts only when
        it is a file of the candidate's language whose origin is production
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
        writers = occurrence_files(
            self.ctx._source_map, set().union(*wanted.values()), self._code_identifiers
        )
        mentions: dict[str, tuple[str, str]] = {}
        for path, names in wanted.items():
            found = sorted(
                (writer, name.decode())
                for name in names
                for writer in writers.get(name, ())
                if writer not in wanted
                and calling_family(self.graph.nodes[writer].get("language") or "") == languages[path]
                and self._is_production(writer)
            )
            if found:
                mentions[path] = found[0]
        return mentions

    def _code_identifiers(self, path: str) -> frozenset[bytes]:
        """*path*'s identifiers, or none when it is not code (docs, data, config)."""
        language = self.graph.nodes[path].get("language") if path in self.graph else None
        if language is None or language in _NON_CODE_LANGUAGES:
            return frozenset()
        return file_identifiers(self.ctx._source_map[path])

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
        """Create an unreachable file finding with confidence scoring.

        *mention* is ``(writer, name)`` when production code writes the file's
        name (see :meth:`_production_mentions`).
        """
        git_meta = self.ctx.git_meta_map.get(node)
        # No row at all is not "no commits in 90 days": that rung is for a
        # file git has data on. Scored below the deletion-ready threshold and
        # said so in the evidence, on every path that builds this map.
        no_git_signal = not git_meta
        git_meta = git_meta or {}
        commit_90d = git_meta.get("commit_count_90d", 0)
        last_commit = git_meta.get("last_commit_at")
        age_days = git_meta.get("age_days")
        primary_owner = git_meta.get("primary_owner_name")

        confidence = (
            NO_GIT_SIGNAL_CONFIDENCE
            if no_git_signal
            else self._git_age_confidence(commit_90d, last_commit, age_days)
        )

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
            confidence=confidence,
            reason=(
                "No build file lists this source file"
                if compilation_unit
                else "File has no importers (in_degree=0)"
            ),
            last_commit_at=last_commit if isinstance(last_commit, datetime) else None,
            commit_count_90d=commit_90d,
            lines=lines,
            evidence=[
                "No build file the index reads (CMake, MSBuild, SCons, setup.py, "
                "an Unreal module) compiles this source file, and nothing includes "
                "a compilation unit, so having no importer is weak evidence"
                if compilation_unit
                else "in_degree=0 (no files import this)"
            ],
            # A whole file is a review candidate, never deletion-ready: see
            # ``REVIEW_ONLY_KINDS``. Confidence still ranks it.
            safe_to_delete=False,
            primary_owner=primary_owner,
            age_days=age_days,
            risk_factors=list(risk_factors),
        )
        if no_git_signal:
            finding.evidence.append("No git history recorded for this file")
        elif commit_90d == 0:
            finding.evidence.append("No commits in last 90 days")
        elif commit_90d:
            finding.evidence.append("Changed in the last 90 days")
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
        # The two below are said only where they hold the confidence down.
        if finding.confidence <= DOUBT_CONFIDENCE[Doubt.WEAK_LANGUAGE]:
            return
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

    def _git_age_confidence(
        self, commit_90d: int, last_commit: Any, age_days: int | None
    ) -> float:
        """The git-age evidence ladder for a file no edge reaches."""
        if commit_90d != 0:
            return 0.4
        if last_commit:
            for days, confidence in _GIT_AGE_RUNGS:
                if self._is_old(last_commit, days=days):
                    return confidence
        if age_days is not None and age_days < 30:
            return 0.55  # Recently created: may be work in progress
        return 0.7

    def _is_old(self, dt: Any, days: int = 180) -> bool:
        """Return True if datetime is more than `days` before the indexed commit."""
        if isinstance(dt, datetime):
            return self.ctx.days_since(dt) > days
        return False
