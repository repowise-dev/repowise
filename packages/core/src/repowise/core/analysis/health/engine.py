"""HealthAnalyzer — thin orchestrator over walker → biomarkers → scorer.

Run sequence per file:

  1. Open the source bytes from ``ParsedFile.file_info.abs_path``.
  2. Walk the AST with ``complexity.walk_file_complexity`` → list of
     ``FunctionComplexity``.
  3. Build a ``FileContext`` (function metrics, git meta, dependents
     count, NLOC, test-file flag).
  4. Run all registered biomarkers via ``biomarkers.detect_all``.
  5. Score the file, attach per-finding impacts.
  6. Side effect: write ``max(ccn)`` into each Symbol's
     ``complexity_estimate`` so downstream consumers benefit.

Repo-level KPIs are computed from the final per-file metrics.
"""

from __future__ import annotations

import asyncio
import functools
import os
from collections.abc import Collection, Mapping
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

import structlog

from ...code_origin import CodeOrigin, code_origin
from ...git_refs import project_name
from ...ingestion.git_indexer.enrich import count_active_contributors
from ...ingestion.git_indexer.function_blame import BlameIndex

# Package attribution lives in one place, shared with the traverser and with
# the `repowise update` backfill, so all three agree on what a package is.
from ...ingestion.package_roots import module_for as _module_for  # noqa: F401 (re-export)
from ...ingestion.package_roots import package_roots_from_paths as _package_roots
from ...ingestion.package_roots import scan_package_roots as _scan_package_roots
from ...installed_components import is_installed_component
from ...pipeline.parse_pool import PENDING, ParseWorkerCrashError, run_with_deadline
from ...stats import percentile
from ..dead_code.file_reachability import file_dependency_neighbors
from ..execution_roles import ExecutionRoles
from ..function_test_map import nearest_in_files
from ..graph_view import ImportEdgeView
from .asserts.lexicon import AssertVocabulary
from .asserts.oracle_reach import collect_cross_file_oracles
from .complexity import FileComplexity, FunctionComplexity
from .coverage_actions import paired_test_index
from .crossfn_perf import CrossFunctionPerfStage
from .dataflow import FileDataflowCache
from .duplication import ClonePair, DuplicationReport, drop_clone_caches
from .duplication.detector import clone_ranges, clones_against_index, union_line_count
from .duplication.fallback import SEARCH_CUT, SEARCH_FAILED, SEARCH_FAILED_KEPT, last_search
from .duplication.isolation import CloneScanAhead
from .duplication.isolation import detect_clones_with_isolation as detect_clones
from .file_evaluator import FileEvaluator, _read_source_lines, _RunConfig, _stamp_symbol_lines
from .file_evaluator import _mark_deepest_block as _mark_deepest_block
from .file_evaluator import _mark_function_facts as _mark_function_facts
from .file_evaluator import walked_functions as walked_functions
from .function_churn import FileChurn, as_rows, function_mod_p80, measure, remeasure
from .models import HealthFileMetricData, HealthFindingData, HealthReport, Usage
from .neighbours import (
    NeighbourFile,
    NeighbourPlans,
    StoredSignals,
    evaluate_neighbours,
    neighbour_plans,
)
from .perf import (
    CallGraphIndex,
    build_performance_opportunities,
    link_performance_findings,
)
from .perf.model_reads import model_reads
from .perf.orm_models import ModelIndex
from .pool_jobs import WalkJob, run_extract_method_job, run_walk_job
from .ranking import deduction_by_path
from .refactoring import (
    PerformancePlanPolicy,
    RefactoringContext,
    RefactoringSuggestion,
    performance_fix_suggestions,
    rank_suggestions,
)
from .refactoring.graph_reads import UNREAD, beside_graph, graph_reads
from .refactoring.graph_signals import (
    build_file_scc_index,
    build_methods_by_file,
    build_split_partial_types,
)
from .repo_tests import RepoTestIndex
from .repo_tests import _has_paired_test_file as _has_paired_test_file
from .repo_tests import _path_basenames as _path_basenames
from .scope import scores_language
from .scoring import compute_kpis
from .source_reader import SourceReader, disk_source_reader
from .sql_complexity import configured_sql_dialect, walks_statements

# The version moved to its own module and is still importable from here.
from .version import HEALTH_ANALYZER_VERSION  # noqa: F401 (re-export)
from .walk_cache import HealthWalkCache

if TYPE_CHECKING:
    from ..function_test_map import FunctionTests

log = structlog.get_logger(__name__)


def _log_duplication_diagnostics(report: DuplicationReport) -> None:
    """Emit a debug line when a duplication guard fired.

    Skipped bundles / capped buckets are otherwise invisible — surfacing
    them explains why a repo produced fewer clone findings than expected
    (and confirms the issue-#341 hang guards are doing their job).
    """
    diag = report.diagnostics
    if not diag:
        return
    if any(
        diag.get(k)
        for k in (
            "skipped_minified",
            "skipped_token_cap",
            "window_budget_hit",
            "degenerate_buckets",
            "timed_out",
        )
    ):
        log.debug("health_duplication_limits", **diag)


def _partner(file_path: str, pair: ClonePair) -> str:
    """The other file of *pair*: *file_path* itself for a clone inside it."""
    return pair.file_b if pair.file_a == file_path else pair.file_a


def _pct_of_kept(
    file_path: str, clones: list[ClonePair], kept: list[ClonePair], dup_pct: float | None
) -> float | None:
    """*dup_pct* scaled to the lines the *kept* clones still cover."""
    if len(kept) == len(clones) or not dup_pct:
        return dup_pct
    covered = union_line_count(clone_ranges(file_path, clones))
    share = union_line_count(clone_ranges(file_path, kept)) / covered if covered else 0.0
    return round(dup_pct * share, 2)


#: Partner files whose lines one analysis pass keeps (``_repo_lines``).
_PARTNER_LINES_CACHE = 256


def _full_repo_p80(
    value: int | None, changed_files: object, override: int | None
) -> int | None:
    """*value*, but only when this run is entitled to publish it repo-wide.

    An incremental run walks the changed files alone, so the percentile it
    derives describes a churn-heavy subset and must never be stored as the
    repo's. A run that was handed an override did not measure anything either.
    """
    if changed_files is not None or override is not None:
        return None
    return value


def _dependents_count(graph: Any, path: str) -> int:
    """Distinct files that use *path* in code: co-change is history, and a Go
    package sibling or a synthetic header pair edge uses nothing."""
    return len(set(file_dependency_neighbors(graph, path, incoming=True, uses_only=True)))


def repo_dependents_p80(dependents: dict[str, int]) -> int | None:
    """Repo-wide 80th percentile of file-level in-degree (dependents).

    Restricted to files that actually have ≥1 dependent — this is the
    "top quintile of *connected* files", mirroring the mod-count p80
    convention (which only counts functions that were actually modified).
    Returns ``None`` when no graph is available or no file has dependents,
    in which case centrality-percentile gates fall back to their fixed
    floor. Used by ``brain_method`` so its centrality gate adapts to
    sparse-graph languages (TS/Rust) instead of assuming Python's denser
    import graph.
    """
    return percentile([deg for deg in dependents.values() if deg > 0], 0.8)


def _compute_repo_active_contributors(git_meta_map: dict[str, dict]) -> int | None:
    """Distinct non-bot contributors active in the repo's trailing 90 days.

    Derived from the per-author ``last_commit_ts`` timestamps already in
    ``top_authors_json`` — no extra git work. ``None`` = unknown (git
    skipped, or a pre-timestamp index); biomarkers then keep their
    historical behaviour rather than mis-gating on a phantom team size.
    """
    metas = [m for m in git_meta_map.values() if isinstance(m, dict)]
    if not metas:
        return None
    try:
        return count_active_contributors(metas)
    except Exception as exc:
        log.debug("health_active_contributors_failed", error=str(exc))
        return None


# Below this many jobs (walks the cache did not serve, files for Extract
# Method) they run in this process: starting spawn workers costs seconds, which
# a changed-files pass of a few files never repays.
_POOL_MIN_JOBS = 200


def _walk_request(
    analyzer: Any, pf: Any, vocab: AssertVocabulary
) -> FileComplexity | tuple[str | None, WalkJob]:
    """*pf*'s cached or empty walk, else its cache key and the job to run.

    Records the file's origin on *analyzer* as a side effect.
    """
    path = pf.file_info.abs_path
    language = pf.file_info.language
    source = analyzer.read_source(path)
    if source is None:  # parsed a moment ago, so in use or gone
        raise OSError("no longer readable")
    origin = analyzer._origins[pf.file_info.path] = analyzer._origin(pf, source)
    sql_dialect = configured_sql_dialect(pf.file_info)
    sql_statements = language != "sql" or walks_statements(origin)
    job = WalkJob(path, language, source, vocab.names, sql_dialect, sql_statements)
    if analyzer._walk_cache is None:
        return None, job
    from repowise.core.ingestion import compute_content_hash
    from repowise.core.ingestion.parser import grammar_tag_for

    # The grammar, not the language: a .tsx file and a byte-identical
    # .ts file are walked by different grammars and must key apart.
    key = HealthWalkCache.key(
        grammar_tag_for(language, path),
        compute_content_hash(source),
        vocab.key,
        sql_dialect or "",
        sql_statements=sql_statements,
    )
    cached = analyzer._walk_cache.get(key)
    return cached if cached is not None else (key, job)


def _walk_request_or_empty(
    analyzer: Any, pf: Any, vocab: AssertVocabulary
) -> FileComplexity | tuple[str | None, WalkJob]:
    try:
        return _walk_request(analyzer, pf, vocab)
    except Exception as exc:
        return analyzer.walk_failed(pf, exc)


def _cache_walk(
    cache: HealthWalkCache | None, key: str | None, fcx: FileComplexity
) -> FileComplexity:
    if key is not None and cache is not None:
        cache.put(key, fcx)
    return fcx


class HealthAnalyzer:
    """Pure-Python health analyzer. No LLM, no network."""

    def __init__(
        self,
        graph: Any,  # networkx.DiGraph
        git_meta_map: dict[str, dict] | None = None,
        parsed_files: list[Any] | None = None,
        coverage_map: dict[str, dict[str, Any]] | None = None,
        community_label_map: dict[str, str] | None = None,
        duplication_cache_dir: Any | None = None,
        repo_root: Any | None = None,
        source_reader: SourceReader | None = None,
        stored_blame_findings: dict[str, list[Any]] | None = None,
        stored_function_churn: Mapping[str, FileChurn] | None = None,
        file_dependents: dict[str, int] | None = None,
        tested_files: set[str] | frozenset[str] | None = None,
        walk_cache: HealthWalkCache | None = None,
        package_roots: set[str] | None = None,
        clone_index_dir: Any | None = None,
        clone_scan: CloneScanAhead | None = None,
        execution_graph: CallGraphIndex | None = None,
        model_index: ModelIndex | None = None,
    ) -> None:
        self.graph = graph
        self.git_meta_map = git_meta_map or {}
        self.parsed_files = list(parsed_files or [])
        self._abs_paths = {pf.file_info.path: pf.file_info.abs_path for pf in self.parsed_files}
        # Clone partners' lines, shared by the test-clone gate and Extract
        # Helper's reuse check. Bounded: partners cluster, a pass reads few.
        self._repo_lines = functools.lru_cache(maxsize=_PARTNER_LINES_CACHE)(self._read_repo_lines)
        # Per-file coverage keyed by repo-relative POSIX path. Each value
        # is ``{line_coverage_pct, branch_coverage_pct, covered_lines,
        # total_coverable_lines}``. ``None``-equivalent files are simply
        # absent from the map.
        self.coverage_map = coverage_map or {}
        # Per-file community label keyed by repo-relative POSIX path,
        # populated from graph community detection by the orchestrator and
        # consumed only by the refactoring detectors. Distinct from the
        # ``module`` column, which is a path derived from package boundaries.
        self.community_label_map = community_label_map or {}
        # Directory for the duplication token/window cache (typically the
        # repo's ``.repowise``). None disables caching — the duplication
        # pass then re-tokenizes everything, exactly as before.
        self.duplication_cache_dir = duplication_cache_dir
        # A full scan of these same files the caller already started.
        self.clone_scan = clone_scan
        # The walk result for a file is a function of its bytes, its language
        # and the walker's code, so it is kept beside the index like the
        # parse trees and the clone windows are. Absent without a cache dir.
        # A *walk_cache* passed in is the caller's: it loads and saves it, so
        # several passes (both sides of a comparison) share one file.
        self._owns_walk_cache = walk_cache is None
        self._walk_cache: HealthWalkCache | None = walk_cache or (
            HealthWalkCache(duplication_cache_dir)
            if duplication_cache_dir is not None
            else None
        )
        # Checkout root, used only to read package boundaries off disk. None
        # falls back to inferring them from the analyzed file list, which sees
        # only the manifests the traverser emitted.
        self.repo_root = repo_root
        # Origins are decided in ``_walk``, which holds the bytes, and kept by
        # path: the walk cache keys on content alone, so a path-dependent
        # answer cannot live on the cached walk.
        self._project_name: str | None = None
        self._origins: dict[str, CodeOrigin] = {}
        self._installed_ui_dirs: dict[str, tuple[PurePosixPath, ...]] = {}
        # Every source read in the pass. Defaults to the working tree; a
        # revision comparison supplies bytes instead.
        self.read_source: SourceReader = source_reader or disk_source_reader
        # Stored ``BLAME_MARKERS`` findings by path, replayed for a file scored
        # without a blame index (a re-score from stored git metadata) so the
        # pass does not delete what it cannot recompute.
        self.stored_blame_findings = stored_blame_findings or {}
        # The index's function changes by path, for the files scored without a
        # blame index. ``None`` when the index has none.
        self.stored_function_churn = stored_function_churn
        # An index's ``.repowise`` for a pass over a few files: their clones
        # are spliced against the index's pair state (read-only) so partners
        # this pass never reads still count. ``clone_source`` says where the
        # last pass's clones came from: "index", "analyzed_files" (only among
        # the files it read), or None when duplication did not run.
        # ``clone_coverage`` is the index's coverage when the source is
        # "index" (``budget_cut.index_coverage``), else None.
        self.clone_index_dir = clone_index_dir
        self.clone_source: str | None = None
        self.clone_coverage: dict[str, Any] | None = None
        # Dependents counts to gate centrality on instead of this graph's. A
        # revision comparison passes the other side's, so a file crossing a
        # centrality gate inside a partial graph is not read as a code change.
        self._file_dependents_override = file_dependents
        self._file_dependents: dict[str, int] | None = None
        # Files the index records as tested (paired or reached), for a pass holding no tests.
        self._tested_files = frozenset(tested_files or ())
        # Supplied by a caller that already knows the roots its files sit under.
        self._package_roots_cache: set[str] | None = package_roots
        # *graph* must not change between that build and the end of the analysis.
        self._execution_graph_cache: CallGraphIndex | None = execution_graph
        #: What failed in this pass, though it may not in another: files (:meth:`note_failed`)
        #: and the clone detection.
        self.incomplete: set[str] = set()
        #: Why the duplicate findings of this pass are not a whole search's, or "".
        self.clone_note = ""
        #: Files where a detector of the ``GRAPH_PLANS`` failed: judged at the next update too.
        self.unjudged: set[str] = set()
        self.test_index = RepoTestIndex(self.graph, self.parsed_files, self._execution_graph)
        self.perf_stage = CrossFunctionPerfStage(
            self.graph,
            self._execution_graph,
            self._origins,
            self.parsed_files,
            self.read_source,
            model_index,
        )

    def file_dependents(self) -> dict[str, int]:
        """Each analysed file's dependents count, as the centrality gates read it."""
        if self._file_dependents_override is not None:
            return dict(self._file_dependents_override)
        if self._file_dependents is None:
            self._file_dependents = (
                {}
                if self.graph is None
                else {
                    pf.file_info.path: _dependents_count(self.graph, pf.file_info.path)
                    for pf in self.parsed_files
                    if pf.file_info.path in self.graph
                }
            )
        return dict(self._file_dependents)

    def _dependents(self, path: str) -> int:
        override = self._file_dependents_override
        if override is not None and path in override:
            return override[path]
        if self.graph is None or path not in self.graph:
            return 0
        return _dependents_count(self.graph, path)

    def _execution_graph(self) -> CallGraphIndex | None:
        """Build the reliable execution index at most once per analysis."""
        if self.graph is not None and self._execution_graph_cache is None:
            self._execution_graph_cache = CallGraphIndex(self.graph)
        return self._execution_graph_cache

    def _package_boundaries(self, analyzed_paths: set[str]) -> set[str]:
        """Package roots for this repo, decided once per analyzer.

        One answer for every file, so ``module`` is a property of the repo
        layout rather than of whichever code path happens to be running — the
        defect this replaced was four call sites disagreeing.

        Read off disk when a ``repo_root`` is known, because the analyzed file
        list only carries manifests the traverser could language-detect, and it
        drops ``go.mod``, ``pom.xml``, ``build.gradle``,
        ``build.sbt`` and a dozen more. Falls back to the file list otherwise
        (in-memory callers and tests), which is the previous behaviour.
        """
        if self._package_roots_cache is not None:
            return self._package_roots_cache
        roots: set[str] | None = None
        if self.repo_root is not None:
            try:
                roots = _scan_package_roots(self.repo_root)
            except OSError as exc:
                # An unreadable tree must not fail the health pass; the file
                # list still gives the pre-existing answer.
                log.debug("health_package_root_scan_failed", error=str(exc))
        if roots is None:
            roots = _package_roots(analyzed_paths)
        self._package_roots_cache = roots
        return roots

    def analyze(
        self,
        config: dict | None = None,
        *,
        on_step: Any | None = None,
        changed_files: set[str] | list[str] | None = None,
        repo_function_mod_p80: int | None = None,
        timings: Any | None = None,
        duplication_files: set[str] | None = None,
        stored: StoredSignals | None = None,
    ) -> HealthReport:
        """Analyze the configured parsed files.

        Pass *changed_files* (repo-relative POSIX paths) for incremental
        runs from ``repowise update`` — the engine still needs the full
        parsed-file set to build duplication context (clones cross
        files), but only files in *changed_files* contribute findings /
        metrics. The caller is responsible for upserting (not replacing)
        the result against the existing rows.

        *repo_function_mod_p80* overrides the repo-wide 80th percentile of
        per-function modification counts that gates the Function Hotspot
        biomarker. On an incremental run ``walked`` holds only the changed
        files, so deriving the percentile from it would bias the gate
        toward churn-heavy subsets (issue #1484) — the caller should pass
        the percentile computed over the full repo (from the persisted
        ``git_function_blame`` rollup) instead. ``None`` (the default)
        computes it from the walked set as before.

        *timings* is a phase table; each stage of this pass records an
        ``analysis.health.*`` row so a slow pass names the stage.

        *duplication_files* narrows the clone detector's incremental splice to
        the files whose bytes changed. It defaults to *changed_files*, which on
        an update also carries the performance closure: files re-walked for
        their call paths, whose tokens did not move and whose clone pairs are
        already in the persisted index.

        *stored* is what the index holds of the other files. With it, the report
        names the ones this run's changes moved (:mod:`.neighbours`).
        """
        from repowise.core.pipeline.phase_timing import timed

        run = _RunConfig.read(config)
        changed_set = set(changed_files) if changed_files is not None else None
        dup_report = self._duplication(
            run,
            set(duplication_files) if duplication_files is not None else changed_set,
            timings,
            stored.git_meta if stored is not None else None,
        )
        with timed(timings, "analysis.health.walk"):
            walked = self._walk_files(
                self._target_files(changed_set),
                run.vocab,
                on_step,
                partial=changed_set is not None,
                save=stored is None,
            )
        report = self._score(
            run,
            walked,
            dup_report,
            changed_files=changed_files,
            repo_function_mod_p80=repo_function_mod_p80,
            on_step=on_step,
            timings=timings,
            stored=stored,
        )
        if stored is not None:  # with the walks of the unchanged files it judged again
            self._save_walk_cache(keep_unused=True)
        return report

    def measure_complexity(self, config: dict | None, paths: set[str]) -> set[str]:
        """Stamp the symbols of *paths* as :meth:`analyze` does, and score nothing.

        Returns the files it could walk.
        """
        run = _RunConfig.read(config)
        targets = self._target_files(paths)
        for pf, fcx in self._walk_files(targets, run.vocab, None, partial=True):
            self._populate_symbol_complexity(pf, fcx.functions)
        return {pf.file_info.path for pf in targets} - self.incomplete

    async def analyze_async(
        self,
        config: dict | None = None,
        *,
        on_step: Any | None = None,
        changed_files: set[str] | list[str] | None = None,
        max_workers: int | None = None,
        repo_function_mod_p80: int | None = None,
    ) -> HealthReport:
        """Parallel variant of :meth:`analyze` for large repos.

        Splits the per-file work across an ``asyncio.gather`` of
        ``asyncio.to_thread`` calls. Tree-sitter parsing releases the
        GIL, so this gives a real wall-clock win even on single-process
        Python — the 30s budget on a 3,000-file synthetic repo (plan §4
        P4.6) is met by this path.

        Duplication still runs once up-front (cross-file by nature), and
        the symbol-complexity write-back still runs on the main thread
        so ORM objects don't cross thread boundaries unexpectedly.

        *repo_function_mod_p80* overrides the repo-wide percentile that
        gates the Function Hotspot biomarker (see :meth:`analyze`); on an
        incremental run the caller passes the value computed over the full
        repo so the gate is not biased by the changed-files subset.
        """
        run = _RunConfig.read(config)
        changed_set = set(changed_files) if changed_files is not None else None
        # Duplication is only consumed by the biomarker stage, so it can
        # overlap with the pre-walk instead of blocking it — on large
        # repos the scan takes seconds during which the progress bar
        # would otherwise sit at zero.
        dup_task = (
            None
            if self._duplication_off(run)
            else asyncio.ensure_future(asyncio.to_thread(self._duplication, run, changed_set, None))
        )
        target_files = self._target_files(changed_set)
        if not target_files:
            if dup_task is not None:
                dup_task.cancel()
            return HealthReport(
                repo_id="",
                analyzed_at=datetime.now(UTC),
                findings=[],
                metrics=[],
                kpis={},
            )
        walked = await self._walk_files_async(
            target_files, run.vocab, on_step, max_workers, partial=changed_set is not None
        )
        return self._score(
            run,
            walked,
            await dup_task if dup_task is not None else DuplicationReport(),
            changed_files=changed_files,
            repo_function_mod_p80=repo_function_mod_p80,
            on_step=on_step,
            timings=None,
        )

    def _duplication(
        self,
        run: _RunConfig,
        changed: set[str] | None,
        timings: Any | None,
        idle_git_meta: Mapping[str, dict] | None = None,
    ) -> DuplicationReport:
        """Clone pairs for the pass, found once up front so each file's
        biomarkers see their clone list; empty when disabled or on failure.

        Repo-wide even for an incremental run, since a changed file's clone
        partners may be unchanged files: *changed* lets the detector splice
        its persisted pair index instead of recomputing it all, and
        *idle_git_meta* weighs a pair by the history of its unchanged side.
        """
        from repowise.core.pipeline.phase_timing import timed

        self.clone_source = None
        self.clone_coverage = None
        self.clone_note = ""
        # An empty splice set: no file whose clone list a biomarker reads changed.
        if self._duplication_off(run) or changed == set():
            return DuplicationReport()
        if self.clone_index_dir is not None:
            report = self._clones_against_index()
            if report is not None:
                self.clone_source = "index"
                self.clone_coverage = report.coverage
                return report
        self.clone_source = "analyzed_files"
        try:
            with timed(timings, "analysis.health.duplication"):
                if self.clone_scan is not None and changed is None:
                    report = self.clone_scan.report()
                else:
                    report = detect_clones(
                        self.parsed_files,
                        {**(idle_git_meta or {}), **self.git_meta_map},
                        cache_dir=self.duplication_cache_dir,
                        source_reader=self.read_source,
                        changed_files=changed,
                    )
            _log_duplication_diagnostics(report)
            # Not in ``incomplete``: a repository too large for the limit would owe a
            # re-score of every file after each update.
            if report.diagnostics.get("timed_out"):
                self.clone_note = SEARCH_CUT
            return report
        except Exception as exc:
            log.warning("health_duplication_failed", error=str(exc))
            self.incomplete.add("clone detection")
            return self._last_clones(idle_git_meta)

    def _last_clones(self, idle_git_meta: Mapping[str, dict] | None) -> DuplicationReport:
        """The last search's pairs for a run whose own search failed, so the findings
        they made stay; empty when there are none to read."""
        report = None
        if self.duplication_cache_dir is not None:
            try:
                report = last_search(
                    self.parsed_files,
                    {**(idle_git_meta or {}), **self.git_meta_map},
                    Path(self.duplication_cache_dir),
                    source_reader=self.read_source,
                )
            except Exception as exc:
                log.warning("health_last_clones_failed", error=repr(exc))
        self.clone_note = SEARCH_FAILED if report is None else SEARCH_FAILED_KEPT
        return report or DuplicationReport()

    def _duplication_off(self, run: _RunConfig) -> bool:
        """Whether the pass skips clone detection, and with the switch off, drop its caches.

        Clone detection runs only for ``dry_violation`` (the duplicated
        assertion block marker and Extract Helper reuse its pairs). With
        ``health.duplication.enabled: false`` the token, delta and pair caches
        under ``.repowise`` are deleted so the disk is freed on the next pass;
        turning it back on rebuilds them on the pass after. A biomarker
        disabled in ``health-rules.json`` alone keeps them, as before.
        """
        if "dry_violation" not in run.disabled:
            return False
        if self.clone_scan is not None:
            self.clone_scan.stop()  # it would write the caches again
        if not run.duplication_enabled and self.duplication_cache_dir is not None:
            drop_clone_caches(Path(self.duplication_cache_dir))
        return True

    def _clones_against_index(self) -> DuplicationReport | None:
        # A missing, stale or truncated clone state is ``None`` without raising,
        # so anything raised here is a defect: say so at warning rather than let
        # the files-only fallback pass for the expected no-index case.
        try:
            report = clones_against_index(
                self.parsed_files,
                self.git_meta_map,
                Path(self.clone_index_dir),
                source_reader=self.read_source,
            )
        except Exception as exc:
            log.warning("health_index_clones_failed", error=repr(exc))
            return None
        return report

    def _target_files(self, changed_set: set[str] | None) -> list[Any]:
        """The parsed files this pass scores: only the changed ones on an incremental run."""
        return [
            pf
            for pf in self.parsed_files
            if (changed_set is None or pf.file_info.path in changed_set)
            and scores_language(pf.file_info.language)
        ]

    def _walk_files(
        self,
        targets: list[Any],
        vocab: AssertVocabulary,
        on_step: Any | None,
        *,
        partial: bool = False,
        save: bool = True,
    ) -> list[tuple[Any, FileComplexity]]:
        """Walk every target before any biomarker runs, so the repo-wide
        percentiles are computed once over the whole walked set. *partial*
        (a changed-files pass) keeps the cached walks of the files it skipped;
        without *save* the caller saves them, when no more walks can follow.

        An update walks here, and after a walker change its cache misses
        everything once: those walks go to the spawn pool as in
        :meth:`_walk_files_async`, the rest run one at a time.
        """
        self._load_walk_cache()

        def tick(pf: Any) -> None:
            # Walk tick — the phase total counts each file twice (walk +
            # evaluate).
            if on_step:
                on_step(pf.file_info.path)

        walked = self._walk_more(targets, vocab, tick)
        if save:
            self._save_walk_cache(keep_unused=partial)
        return walked

    def _walk_more(
        self, targets: list[Any], vocab: AssertVocabulary, tick: Any = lambda _pf: None
    ) -> list[tuple[Any, FileComplexity]]:
        """The walks of *targets* off the loaded cache; many misses go to the spawn pool."""
        requests = [_walk_request_or_empty(self, pf, vocab) for pf in targets]
        results: list[Any] = [PENDING] * len(targets)
        pending: list[int] = []
        for i, (pf, request) in enumerate(zip(targets, requests, strict=True)):
            if isinstance(request, FileComplexity):
                results[i] = request
                tick(pf)
            else:
                pending.append(i)
        if len(pending) >= _POOL_MIN_JOBS:
            self._walk_in_pool(targets, requests, pending, results, tick)
        for i in pending:
            if results[i] is PENDING:
                results[i] = self._finish_walk(targets[i], requests[i])
                tick(targets[i])
        return list(zip(targets, results, strict=True))

    async def _walk_files_async(
        self,
        targets: list[Any],
        vocab: AssertVocabulary,
        on_step: Any | None,
        max_workers: int | None,
        *,
        partial: bool = False,
    ) -> list[tuple[Any, FileComplexity]]:
        """:meth:`_walk_files` across processes.

        The walk is Python over the tree, so it holds the GIL: threads gave a
        large repo about one core. Reading each file, deciding its origin and
        the cache lookup stay here, in threads; the walks the cache did not
        serve run in the parse pool's spawn workers, falling back to threads
        when there are too few to repay starting it, or it cannot start.
        """
        self._load_walk_cache()
        semaphore = asyncio.Semaphore(max(1, int(max_workers or os.cpu_count() or 4)))

        def tick(pf: Any) -> None:
            # Walk tick — the phase total counts each file twice (walk +
            # evaluate) so the bar moves from the very first completed walk.
            if on_step:
                on_step(pf.file_info.path)

        async def _request(pf: Any) -> FileComplexity | tuple[str | None, WalkJob]:
            async with semaphore:
                return await asyncio.to_thread(_walk_request_or_empty, self, pf, vocab)

        requests = await asyncio.gather(*[_request(pf) for pf in targets])
        results: list[Any] = [PENDING] * len(targets)
        pending: list[int] = []
        for i, (pf, request) in enumerate(zip(targets, requests, strict=True)):
            if isinstance(request, FileComplexity):
                results[i] = request
                tick(pf)
            else:
                pending.append(i)
        if len(pending) >= _POOL_MIN_JOBS:
            await asyncio.to_thread(self._walk_in_pool, targets, requests, pending, results, tick)
        async def _finish(i: int) -> None:
            async with semaphore:
                results[i] = await asyncio.to_thread(self._finish_walk, targets[i], requests[i])
            tick(targets[i])

        await asyncio.gather(*[_finish(i) for i in pending if results[i] is PENDING])
        self._save_walk_cache(keep_unused=partial)
        return list(zip(targets, results, strict=True))

    def _walk_in_pool(
        self,
        targets: list[Any],
        requests: list[Any],
        pending: list[int],
        results: list[Any],
        tick: Any,
    ) -> None:
        """Run the *pending* walks in spawn workers, filling *results* in place.

        No deadline: a walk has never had one, and a timed-out walk would be
        an empty one, changing the file's findings. A pool that cannot start
        leaves its slots ``PENDING`` for the thread fallback.
        """

        def done(j: int, result: Any) -> None:
            i = pending[j]
            pf = targets[i]
            if isinstance(result, BaseException):
                results[i] = self.walk_failed(pf, result)
            else:
                results[i] = _cache_walk(self._walk_cache, requests[i][0], result)
            tick(pf)

        # The parse pool's sizing: REPOWISE_PARSE_WORKERS bounds both pools.
        from repowise.core.pipeline.phases.ingestion import parse_pool_workers

        try:
            run_with_deadline(
                run_walk_job,
                [requests[i][1] for i in pending],
                parse_pool_workers(len(pending)),
                [PENDING] * len(pending),
                timeout=None,
                on_done=done,
            )
        except Exception as exc:
            log.warning("health_walk_pool_unavailable", error=str(exc))

    def _walk_file(self, pf: Any, vocab: AssertVocabulary) -> FileComplexity:
        """One more file's walk after :meth:`_walk_files`, whose loaded cache serves it."""
        request = _walk_request_or_empty(self, pf, vocab)
        return request if isinstance(request, FileComplexity) else self._finish_walk(pf, request)

    def _finish_walk(self, pf: Any, request: tuple[str | None, WalkJob]) -> FileComplexity:
        key, job = request
        try:
            return _cache_walk(self._walk_cache, key, run_walk_job(job))
        except Exception as exc:
            return self.walk_failed(pf, exc)

    def walk_failed(self, pf: Any, error: BaseException) -> FileComplexity:
        """An empty walk for this pass, never cached."""
        log.debug("health_walk_failed", path=pf.file_info.path, error=str(error))
        self.note_failed(pf, error)
        return FileComplexity(functions=[], classes=[])

    def note_failed(self, pf: Any, error: BaseException) -> None:
        """Remember a file another run can read. Any other error comes again with the same
        text, and a fresh index has it too."""
        if isinstance(error, OSError | MemoryError | ParseWorkerCrashError):
            self.incomplete.add(pf.file_info.path)

    def _usage(
        self, evaluator: FileEvaluator, nloc: Mapping[str, int], stored: StoredSignals | None
    ) -> Usage | None:
        index = self._execution_graph()
        if self.incomplete or index is None:
            return None
        reads = beside = None
        if evaluator.run.refactoring_enabled:
            beside = beside_graph(self.community_label_map, evaluator.split_partial_types)
            held = stored is not None and stored.graph_held and stored.beside_graph == beside
            was = stored.graph_reads if held else None
            reads = self._graph_reads(evaluator, nloc, was, stored.files if was is not None else ())
        return Usage(self.file_dependents(), dict(index.in_degree), reads, beside)

    def _graph_reads(
        self,
        evaluator: FileEvaluator,
        nloc: Mapping[str, int],
        was: Mapping[str, str] | None,
        kept: Collection[str],
    ) -> dict[str, str]:
        """*nloc* is each scored file's own: a short file has no Split File plan. The files
        *kept* read the same graph as when *was* was made, so they keep what it says."""
        methods, split = evaluator.methods_by_file or {}, evaluator.split_partial_types
        reads: dict[str, str | None] = {path: (was or {}).get(path) for path in kept}
        for pf in self._target_files(None):
            path = pf.file_info.path
            if reads.get(path, UNREAD) != UNREAD:
                continue
            ctx = RefactoringContext(
                file_path=path,
                language=pf.file_info.language,
                nloc=nloc.get(path) or 0,
                community_label_map=self.community_label_map,
                graph=self.graph,
                file_methods=methods.get(path, ()),
            )
            split_types = () if ctx.language != "csharp" else split and split.get(path, ())
            # Any type may be split: C++ and others have more kinds than "class".
            types = [s.id for s in pf.symbols if s.kind not in ("function", "method")]
            try:
                reads[path] = graph_reads(ctx, types, split_types)
            except Exception as exc:  # the others keep theirs
                log.warning("health_graph_reads_failed", path=path, error=repr(exc))
                reads[path] = UNREAD
        return {path: read for path, read in reads.items() if read}

    def _leave_unjudged(self, usage: Usage | None) -> None:
        if usage is not None and usage.graph_reads is not None:
            usage.graph_reads.update(dict.fromkeys(self.unjudged, UNREAD))

    def _score(
        self,
        run: _RunConfig,
        walked: list[tuple[Any, FileComplexity]],
        dup_report: DuplicationReport,
        *,
        changed_files: set[str] | list[str] | None,
        repo_function_mod_p80: int | None,
        on_step: Any | None,
        timings: Any | None,
        stored: StoredSignals | None = None,
    ) -> HealthReport:
        """Everything after the walk, shared by :meth:`analyze` and
        :meth:`analyze_async` so the two paths cannot drift apart."""
        from repowise.core.pipeline.phase_timing import timed

        with timed(timings, "analysis.health.repo_stats"):
            function_churn = self._function_churn(walked)
            fn_mod_p80 = (
                repo_function_mod_p80
                if repo_function_mod_p80 is not None
                else function_mod_p80(function_churn or {})
            )
            full_repo_fn_mod_p80 = _full_repo_p80(
                fn_mod_p80, changed_files, repo_function_mod_p80
            )
        # Cross-file test oracles, same rule: resolve before the marker runs.
        with timed(timings, "analysis.health.oracle_reach"):
            self._apply_cross_file_oracles(walked)
        # One shared dataflow service for the whole pass: the promotion pass
        # and the Extract Method detector read the same lazily parsed
        # per-file object, so no file is parsed twice for dataflow.
        dataflow_cache = FileDataflowCache(self.read_source)
        self.perf_stage.run(walked, dataflow_cache, timings)
        # Before the evaluation: untested_complexity reads each function's nearest test.
        with timed(timings, "analysis.health.function_tests"):
            function_tests = self.test_index.function_tests()
        with timed(timings, "analysis.health.repo_stats"):
            evaluator = self._file_evaluator(
                run, dup_report, fn_mod_p80, dataflow_cache, function_tests, function_churn
            )
        with timed(timings, "analysis.health.evaluate"):
            metrics, findings, suggestions = self._evaluate_all(evaluator, walked, on_step)
        neighbours: list[NeighbourFile] = []
        other_plans: list[NeighbourPlans] = []
        if stored is not None:
            with timed(timings, "analysis.health.neighbours"):
                neighbours = evaluate_neighbours(self, evaluator, stored)
        # A partial pass that had no stored answers to compare judged only its own files.
        usage = None
        if changed_files is None or stored is not None:
            nloc = {path: was.nloc for path, was in stored.files.items()} if stored else {}
            with timed(timings, "analysis.health.usage"):
                usage = self._usage(
                    evaluator,
                    nloc | {metric.file_path: metric.nloc for metric in metrics},
                    stored,
                )
        if stored is not None:
            with timed(timings, "analysis.health.neighbour_plans"):
                other_plans = neighbour_plans(self, evaluator, stored, usage, neighbours)
        self._leave_unjudged(usage)
        # KPIs are repo-wide; on an incremental run they would be biased
        # by the changed-files subset. Skip them in that case — the
        # ``persist`` step recomputes KPIs from the merged DB rows.
        kpis = self._kpis(metrics, findings) if changed_files is None else {}
        with timed(timings, "analysis.health.finalize"):
            execution_roles = self._mark_perf_entry_reachability(findings)
            suggestions = self._with_performance_plans(run, findings, suggestions)
        blame_rows, blame_files = self._function_blame(walked)
        return HealthReport(
            repo_id="",
            analyzed_at=datetime.now(UTC),
            findings=findings,
            metrics=metrics,
            kpis=kpis,
            function_blame_rows=blame_rows,
            function_blame_files=blame_files,
            execution_roles=execution_roles,
            neighbours=neighbours,
            neighbour_plans=other_plans,
            function_facts=self._function_fact_rows(walked),
            function_tests=function_tests,
            usage=usage if not self.incomplete else None,
            incomplete=frozenset(self.incomplete),
            clone_note=self.clone_note,
            repo_function_mod_p80=full_repo_fn_mod_p80,
            function_churn=function_churn,
            model_reads=model_reads(self.perf_stage.model_index),
            refactoring_suggestions=suggestions,
            performance_plan_policy=PerformancePlanPolicy(
                enabled=run.performance_fix,
                min_confidence=run.refactoring_min_confidence,
            ),
        )

    def _file_evaluator(
        self,
        run: _RunConfig,
        dup_report: DuplicationReport,
        fn_mod_p80: int | None,
        dataflow_cache: FileDataflowCache,
        function_tests: FunctionTests | None = None,
        function_churn: Mapping[str, FileChurn] | None = None,
    ) -> FileEvaluator:
        """The repo-wide inputs every file's evaluation reads, built once per pass."""
        analyzed_paths = {pf.file_info.path for pf in self.parsed_files}
        return FileEvaluator(
            self,
            paired_tests=self.test_index.paired(analyzed_paths)
            | (self._tested_files & analyzed_paths),
            package_roots=self._package_boundaries(analyzed_paths),
            dup_report=dup_report,
            run=run,
            graph_view=ImportEdgeView(self.graph) if self.graph is not None else None,
            function_mod_p80=fn_mod_p80,
            function_churn=function_churn or {},
            dependents_p80=repo_dependents_p80(self.file_dependents()),
            active_contributors=_compute_repo_active_contributors(self.git_meta_map),
            file_scc_index=build_file_scc_index(self.graph),
            methods_by_file=build_methods_by_file(self.graph),
            split_partial_types=build_split_partial_types(self.graph),
            dataflow_cache=dataflow_cache,
            function_tests=function_tests,
            nearest_tests=nearest_in_files(function_tests or {}),
            paired_test_files=paired_test_index(self.test_index.all_test_files()),
        )

    def _evaluate_all(
        self,
        evaluator: FileEvaluator,
        walked: list[tuple[Any, FileComplexity]],
        on_step: Any | None,
    ) -> tuple[list[HealthFileMetricData], list[HealthFindingData], list[RefactoringSuggestion]]:
        """Score every walked file, then its refactorings.

        Extract Method's dataflow is most of a large repo's scoring time and
        holds the GIL, so the files it reads run in spawn workers between the
        two passes; a file without a worker result runs it here, as before.
        """
        assessed = []
        for pf, fcx in walked:
            # Side effect: stamp each matched symbol's complexity_estimate.
            self._populate_symbol_complexity(pf, fcx.functions)
            assessed.append((pf, fcx, *evaluator.assess(pf, fcx)))
        extract_method = self._extract_methods_in_pool(evaluator, assessed)
        metrics: list[HealthFileMetricData] = []
        findings: list[HealthFindingData] = []
        suggestions: list[RefactoringSuggestion] = []
        for i, (pf, fcx, file_metric, file_findings, file_assessed) in enumerate(assessed):
            file_suggestions = evaluator.suggest(
                pf, fcx, file_findings, file_assessed, extract_method.get(i)
            )
            # Every dataflow consumer has read this file by now.
            evaluator.dataflow_cache.release(pf.file_info.abs_path)
            metrics.append(file_metric)
            findings.extend(file_findings)
            suggestions.extend(file_suggestions)
            if on_step:
                on_step(pf.file_info.path)
        return metrics, findings, suggestions

    def _extract_methods_in_pool(
        self, evaluator: FileEvaluator, assessed: list[tuple[Any, ...]]
    ) -> dict[int, list[RefactoringSuggestion]]:
        """Extract Method's suggestions per file index, for the files run in workers.

        Each finding takes back the details the worker's copy ended with. A
        file whose job failed, or a pool that cannot start, leaves the file to
        :meth:`FileEvaluator.suggest`'s own in-process run.
        """
        jobs = {
            i: job
            for i, (pf, _fcx, _metric, file_findings, _a) in enumerate(assessed)
            if (job := evaluator.extract_method_job(pf, file_findings)) is not None
        }
        if len(jobs) < _POOL_MIN_JOBS:
            return {}
        order = list(jobs)
        out: dict[int, list[RefactoringSuggestion]] = {}

        def done(j: int, result: Any) -> None:
            i = order[j]
            if isinstance(result, BaseException):
                log.debug("extract_method_job_failed", path=jobs[i].file_path, error=str(result))
                return
            file_suggestions, details = result
            for finding, finding_details in zip(assessed[i][3], details, strict=True):
                finding.details = finding_details
            out[i] = file_suggestions

        from repowise.core.pipeline.phases.ingestion import parse_pool_workers

        try:
            run_with_deadline(
                run_extract_method_job,
                [jobs[i] for i in order],
                parse_pool_workers(len(order)),
                [PENDING] * len(order),
                timeout=None,
                on_done=done,
            )
        except Exception as exc:
            log.warning("extract_method_pool_unavailable", error=str(exc))
        return out

    def _kpis(
        self, metrics: list[HealthFileMetricData], findings: list[HealthFindingData]
    ) -> dict[str, Any]:
        hotspot_paths = {p for p, meta in self.git_meta_map.items() if self._is_hotspot(meta)}
        return compute_kpis(metrics, hotspot_paths, deductions=deduction_by_path(findings))

    def _with_performance_plans(
        self,
        run: _RunConfig,
        findings: list[HealthFindingData],
        suggestions: list[RefactoringSuggestion],
    ) -> list[RefactoringSuggestion]:
        """Link the performance findings into opportunities, add their fix
        plans to *suggestions*, and rank the whole list."""
        link_performance_findings(findings)
        opportunities = build_performance_opportunities(findings)
        if run.performance_fix:
            suggestions.extend(
                performance_fix_suggestions(
                    opportunities,
                    min_confidence=run.refactoring_min_confidence,
                )
            )
        return rank_suggestions(suggestions, centrality=self._refactoring_centrality(suggestions))

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _refactoring_centrality(self, suggestions: list[RefactoringSuggestion]) -> dict[str, float]:
        """File-dependency centrality (importer in-degree) for each file a
        suggestion targets or lists in its blast radius — the cheap,
        deterministic proxy ``rank`` blends with impact + blast radius, and sums
        into ``callers``. Read from the graph for every one of them, so a pass
        over a few files gives a plan the same numbers as a full one. Empty when
        the health pass ran without a graph (the ranking then degrades to
        impact + blast only)."""
        if self.graph is None:
            return {}
        out: dict[str, float] = {}
        for s in suggestions:
            for path in (s.file_path, *(s.blast_radius.get("files") or ())):
                if path not in out and path in self.graph:
                    out[path] = float(self._dependents(path))
        return out

    def _apply_cross_file_oracles(self, walked: list[tuple[Any, FileComplexity]]) -> None:
        """Resolve each test's oracle across file boundaries, in place.

        A test that hands its checks to an asserting helper in another file is
        not assertion-free, and the per-function count cannot see that. This
        attaches the resolved lines so ``assertion_free_test`` stays a pure
        function over its context. Failure-isolated and a no-op without a
        graph, in which case the marker behaves exactly as it did before.
        """
        try:
            index = self._execution_graph()
            if self.graph is None or index is None:
                return
            by_file = collect_cross_file_oracles(walked, self.graph, index=index)
            for _pf, fcx in walked:
                resolved = by_file.get(_pf.file_info.path)
                if resolved:
                    fcx.cross_file_oracles = resolved
        except Exception as exc:
            log.debug("health_cross_file_oracles_failed", error=str(exc))
            return

    def _mark_perf_entry_reachability(
        self, findings: list[HealthFindingData]
    ) -> ExecutionRoles | None:
        """Stamp entry reachability and execution role without walking once per row.

        The role is keyed on the loop-owning function: the path's first node
        when the cost crosses functions, else the symbol holding the finding.
        The owner is stored too, so the writer can restamp a stored finding
        this run did not rescan. Returns the roles for that writer.
        """
        index = self._execution_graph()
        perf = [finding for finding in findings if finding.dimension == "performance"]
        if index is None or self.graph is None:
            return None
        entry_files = {
            node_id
            for node_id, data in self.graph.nodes(data=True)
            if data.get("node_type") == "file" and data.get("is_entry_point")
        }
        seeds = {symbol for path in entry_files for symbol in index.declares.get(path, ())}
        reachable = index.forward_reachable(seeds) if seeds and perf else None
        try:
            roles = ExecutionRoles.build(self.graph, index)
        except Exception as exc:
            log.debug("health_execution_roles_failed", error=str(exc))
            roles = None
        for finding in perf:
            path = finding.details.get("path")
            if reachable is not None and isinstance(path, list) and path:
                finding.details["reliable_entry_reachability"] = path[0] in reachable
            if roles is not None:
                owner = roles.owner_of(finding.file_path, finding.line_start, finding.details)
                finding.details["role_owner"] = owner
                finding.details["execution_role"] = roles.role_of(owner, finding.file_path)
        return roles

    def _function_fact_rows(
        self, walked: list[tuple[Any, FileComplexity]]
    ) -> list[dict] | None:
        """One row per walked function the graph names, for the ``function_facts`` store.

        A function the graph holds no symbol for has no id to key on, and is left out.
        Test files are left out too: no reader needs their functions yet (perf and
        Extract Method serve production code). Drop the filter when one does.
        """
        index = self._execution_graph()
        if index is None:
            return None
        rows: list[dict] = []
        for pf, fcx in walked:
            path = pf.file_info.path
            if pf.file_info.is_test:
                continue
            for fc in fcx.functions:
                symbol = index.resolve_function(path, fc.start_line, func_end=fc.end_line)
                if symbol is None:
                    continue
                rows.append(fc.fact_row(symbol))
        return rows

    def _function_churn(
        self, walked: list[tuple[Any, FileComplexity]]
    ) -> dict[str, FileChurn] | None:
        """Each walked file's function changes, from its blame or else as stored.

        None when the pass has neither. A file under the commit floor has only a
        ``history_blame_index``, which still says that this git tier blames.
        """
        if self.stored_function_churn is None and not any(
            meta.get("blame_index") or meta.get("history_blame_index")
            for meta in self.git_meta_map.values()
        ):
            return None
        out: dict[str, FileChurn] = {}
        for pf, fcx in walked:
            path = pf.file_info.path
            judged = walked_functions(fcx.functions, pf.file_info.language)
            idx = (self.git_meta_map.get(path) or {}).get("blame_index")
            if isinstance(idx, BlameIndex) and idx.lines:
                counts, candidates = measure(fcx.functions, judged, idx)
            elif stored := (self.stored_function_churn or {}).get(path):
                counts, candidates = remeasure(stored, judged)
            else:
                continue
            _mark_function_facts(candidates, fcx.functions)
            _stamp_symbol_lines(candidates, fcx)
            if rows := as_rows(counts, candidates):
                out[path] = rows
        return out

    def _function_blame(
        self, walked: list[tuple[Any, FileComplexity]]
    ) -> tuple[list[dict], set[str]]:
        """Build the per-function blame rollup from the walked files + the
        FULL-tier blame indexes attached to ``git_meta_map``.

        Cheap (reads the already-materialised blame index; no extra git) and
        failure-isolated so a rollup hiccup never breaks the health report.
        No rows on the ESSENTIAL tier (no blame indexes). With them the files they are
        complete for: not one that could not be read.
        """
        try:
            from .function_blame_rollup import build_function_blame_rows, files_with_known_blame

            return (
                build_function_blame_rows(list(walked), self.git_meta_map),
                files_with_known_blame(walked, self.git_meta_map, self.repo_root)
                - set(self.incomplete),
            )
        except Exception as exc:
            log.debug("function_blame_rollup_failed", error=str(exc))
            return [], set()

    def _walk(self, pf: Any, vocab: AssertVocabulary) -> FileComplexity:
        request = _walk_request(self, pf, vocab)
        if isinstance(request, FileComplexity):
            return request
        key, job = request
        return _cache_walk(self._walk_cache, key, run_walk_job(job))

    def _project(self) -> str | None:
        """The repository's name (:func:`project_name`): one git call per pass, on first use."""
        if self._project_name is None and self.repo_root is not None:
            self._project_name = project_name(self.repo_root)
        return self._project_name

    def _origin(self, pf: Any, source: bytes | None = None) -> CodeOrigin:
        return code_origin(
            pf.file_info.path,
            source,
            is_test=bool(pf.file_info.is_test),
            project=self._project(),
            repo_root=self.repo_root,
        )

    def _installed(self, path: str) -> bool:
        return self.repo_root is not None and is_installed_component(
            self.repo_root, path, self._installed_ui_dirs
        )

    def _without_kit_clones(
        self, file_path: str, clones: list[ClonePair], dup_pct: float | None
    ) -> tuple[list[ClonePair], float | None]:
        """*clones* less those both of whose sides are components a component
        CLI installed.

        Copies of one upstream kit (shadcn/ui's ``dialog.tsx`` and
        ``alert-dialog.tsx``, or the repeated item wrappers inside one of them)
        are similar by design, so such a clone is not duplication anyone here
        wrote. Every other finding on those files stands, and a clone with a
        file outside the kit still counts.
        The file's duplication share shrinks with the lines the dropped clones
        alone covered.
        """
        if not clones or not self._installed(file_path):
            return clones, dup_pct
        kept = [p for p in clones if not self._installed(_partner(file_path, p))]
        return kept, _pct_of_kept(file_path, clones, kept, dup_pct)

    def _load_walk_cache(self) -> None:
        if self._walk_cache is not None and self._owns_walk_cache:
            self._walk_cache.load()

    def _save_walk_cache(self, *, keep_unused: bool = False) -> None:
        """Persist the walk entries this pass used or produced, if any."""
        if self._walk_cache is not None and self._owns_walk_cache:
            self._walk_cache.save(keep_unused=keep_unused)
            log.debug(
                "health_walk_cache",
                hits=self._walk_cache.hits,
                misses=self._walk_cache.misses,
            )

    def _populate_symbol_complexity(self, pf: Any, fc_list: list[FunctionComplexity]) -> None:
        if not fc_list:
            return
        # Index function metrics by (start_line, end_line) for fast lookup.
        by_range = {(fc.start_line, fc.end_line): fc for fc in fc_list}
        by_name = {fc.name: fc for fc in fc_list}
        for sym in pf.symbols:
            fc = by_range.get((sym.start_line, sym.end_line)) or by_name.get(sym.name)
            if fc is None:
                continue
            # Cap at the ORM Integer; CCN beyond ~10k is implausible.
            sym.complexity_estimate = int(min(fc.ccn, 9999))

    def _read_repo_lines(self, path: str) -> list[str] | None:
        """*path*'s lines: the parsed file's own path, else under the repo root
        (an update's parsed set is the whole tree, but a caller may pass less)."""
        abs_path = self._abs_paths.get(path)
        if abs_path is None and self.repo_root is not None:
            abs_path = str(Path(self.repo_root) / path)
        return _read_source_lines(abs_path, self.read_source) if abs_path else None

    def _is_hotspot(self, meta: dict | object) -> bool:
        if isinstance(meta, dict):
            return bool(meta.get("is_hotspot", False))
        return bool(getattr(meta, "is_hotspot", False))
