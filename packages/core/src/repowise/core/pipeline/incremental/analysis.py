"""Partial health, dead-code and doc-drift analysis for an incremental run."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from repowise.core.pipeline.phase_timing import PhaseTimings, timed

from ._common import LogFn, _noop_log
from .loaders import load_function_commits

if TYPE_CHECKING:
    from repowise.core.analysis.health.models import Usage
    from repowise.core.analysis.health.perf.model_reads import ModelReads
    from repowise.core.analysis.health.perf.orm_models import ModelIndex


def _performance_only_config(config: dict | None, performance_only: set[str]) -> dict | None:
    """Disable every non-performance detector on the closure's files.

    The closure adds files whose call paths reach a changed sink. Only their
    performance findings survive the filter below; every other detector's
    output for them is computed and discarded, and on a central helper the
    closure runs to hundreds of files. The walk still covers them, because the
    performance detectors read it.
    """
    if not performance_only:
        return config
    from repowise.core.analysis.health.biomarkers import registered_biomarkers
    from repowise.core.analysis.health.scoring import dimensions_for

    non_performance = {
        b.name for b in registered_biomarkers() if "performance" not in dimensions_for(b.name)
    }
    out = dict(config or {})
    per_file = {k: set(v) for k, v in (out.get("per_file_disabled") or {}).items()}
    for path in performance_only:
        per_file[path] = per_file.get(path, set()) | non_performance
    out["per_file_disabled"] = per_file
    return out


def _current_rows(
    paths: Iterable[str],
    stored_git_meta: dict[str, dict],
    git_decay_map: dict[str, dict] | None,
    git_meta_map: dict[str, dict],
) -> dict[str, dict]:
    """The stored git rows of *paths* under what this run read: the time-dependent
    fields, or the whole row when it read all history again."""
    aged = git_decay_map or {}
    return {
        path: {**stored_git_meta.get(path, {}), **aged.get(path, {}), **git_meta_map.get(path, {})}
        for path in paths
    }


def _co_change_known(
    repo_path: Any,
    idle: Iterable[str],
    stored_git_meta: dict[str, dict],
    git_decay_map: dict[str, dict] | None,
    git_meta_map: dict[str, dict],
) -> bool:
    """Whether this run knows who the *idle* files change with: it read their history, all of
    it or the part that ages, or there is none, as in a fast index and a folder without git."""
    from repowise.core.ingestion.git_indexer.tiers import GitIndexTier
    from repowise.core.workspace.state import read_repo_state

    return (
        bool(git_decay_map)
        or not (stored_git_meta or git_meta_map)
        or git_meta_map.keys() >= set(idle)
        or read_repo_state(Path(repo_path)).get("git_tier") == GitIndexTier.ESSENTIAL
    )


def _files_of_moved_hot_functions(
    usage: Usage | None,
    callers: Mapping[str, int],
    stored_file_signals: Mapping[str, Any] | None,
) -> set[str]:
    """Files with a function that became hot, stopped being hot or is hot with other
    callers. Without the stored *usage*, every file with a hot function or a finding
    that needs one."""
    from repowise.core.analysis.health.perf.ranking import moved_hot_functions
    from repowise.core.ingestion.symbol_identity import file_of_symbol

    was = usage.callers if usage is not None else {}
    moved = {file_of_symbol(symbol) for symbol in moved_hot_functions(was, callers)}
    if usage is None:
        moved |= {path for path, file in (stored_file_signals or {}).items() if file.ranked}
    return moved


def _lost_files(
    file_diffs: list,
    unparsed: set[str],
    graph_builder: Any,
    stored_file_signals: Mapping[str, Any] | None,
) -> set[str]:
    """The changed files scored before that ingestion could not parse now. A re-score of
    every file drops their rows, so each is owed once."""
    unparsed &= set(getattr(graph_builder, "traversed_file_paths", None) or ())
    scored = (stored_file_signals or {}).keys()
    return {fd.path for fd in file_diffs if fd.path in unparsed and scored & {fd.path, fd.old_path}}


def _files_of_moved_models(
    stored: ModelReads | None, models: ModelIndex, parsed_files: list
) -> set[str]:
    """The files whose loops *models* judges otherwise; with no answers known, every
    file whose loops could ask."""
    from repowise.core.analysis.health.perf.model_reads import files_answered_otherwise

    if stored is None:
        return {pf.file_info.path for pf in parsed_files if pf.file_info.language == "python"}
    return files_answered_otherwise(stored, models)


def _measure_changed(
    repo_path: Any, graph_builder: Any, parsed_files: list, file_diffs: list, log: LogFn
) -> set[str]:
    """Stamp the complexity of the changed files' symbols, without a health pass;
    returns the files measured."""
    changed = {fd.path for fd in file_diffs if fd.status != "deleted"}
    if not changed:
        return set()
    try:
        from repowise.core.analysis.health import HealthAnalyzer
        from repowise.core.analysis.health.config import HealthConfig

        # The walk is kept in the cache, so the re-score does not walk these files again.
        return HealthAnalyzer(
            graph_builder.graph(),
            parsed_files=parsed_files,
            duplication_cache_dir=Path(repo_path) / ".repowise",
            repo_root=repo_path,
        ).measure_complexity(
            HealthConfig.analyzer_config(repo_path, [pf.file_info.path for pf in parsed_files]),
            changed,
        )
    except Exception as exc:
        log(f"[yellow]Complexity of the changed files not measured: {exc}[/yellow]")
        return set()


def _callers_of_moved_calls(graph_builder: Any, changed: set[str]) -> set[str] | None:
    """Functions outside *changed* whose calls reach another place now, as those through a
    re-export do when it moves. ``None`` when that cannot be told.

    Compared with the last stored graph, so not for a move a ``--working-tree`` update
    stored: it judges no health, and judging every file on each commit after one costs
    seconds under ``repowise watch``. The weekly re-score settles those."""
    from .changes import SHORT_GRAPH, GraphDelta
    from .feature import incremental_graph_enabled

    delta = getattr(graph_builder, "graph_delta", None)
    if isinstance(delta, GraphDelta):
        return {
            edge.source
            for edge in delta.edges
            if edge.source_file not in changed
            and _execution_side(edge.before) != _execution_side(edge.after)
        }
    # With the snapshot switched off, or a file that never parses, no update ever knows:
    # a full pass each time.
    never = delta is None or getattr(delta, "reason", None) == SHORT_GRAPH
    return set() if never or not incremental_graph_enabled() else None


def _execution_side(edge: Mapping[str, Any] | None) -> tuple | None:
    """What the performance pass reads of a graph edge; ``None`` for one it leaves out."""
    from repowise.core.analysis.execution_graph import (
        call_line_values,
        is_reliable_execution_edge,
    )

    if edge is None or not is_reliable_execution_edge(
        edge.get("edge_type"), edge.get("resolution_origin")
    ):
        return None
    return call_line_values(edge), tuple(edge.get("spawn_lines") or ())


def run_partial_analysis(
    repo_path: Any,
    graph_builder: Any,
    git_meta_map: dict,
    parsed_files: list,
    file_diffs: list,
    *,
    source_map: dict[str, bytes] | None = None,
    stored_git_meta: dict[str, dict] | None = None,
    git_decay_map: dict[str, dict] | None = None,
    stored_performance_callers: set[str] | None = None,
    repo_function_mod_p80: int | None = None,
    stored_file_signals: dict[str, Any] | None = None,
    stored_model_reads: ModelReads | None = None,
    coverage_map: dict[str, dict] | None = None,
    coverage_moved: frozenset[str] = frozenset(),
    log: LogFn | None = None,
    timings: PhaseTimings | None = None,
    dead_code: bool = True,
    health: bool = True,
    measured: set[str] | None = None,
    base_ref: str | None = None,
) -> tuple[Any, Any]:
    """Run partial code-health + repo-wide dead-code analysis.

    Returns ``(partial_health_report, dead_code_report)`` — either may be
    ``None`` if its analysis failed (both are best-effort).

    *source_map* is ingestion's ``{path: raw bytes}`` for this rebuild; the
    dead-code prepasses read it instead of re-reading the repo from disk.

    *stored_git_meta* is the persisted per-file git metadata. ``git_meta_map`` holds this run's freshly
    indexed rows, which on an incremental update means the changed files and
    nothing else; every other file's finding would otherwise lose its owner and
    its commit dates. It is supplied whole to dead-code
    and to performance ranking, but deliberately not merged into health's
    general ``git_meta_map``: widening that aggregate would silently move
    nonperformance scores (the same reason idle-decay rows stay out of it).

    *stored_performance_callers* is the old-side caller set recovered in one
    store read. It keeps deletion and rename updates authoritative when the
    rebuilt graph can no longer contain the removed execution edge.

    *repo_function_mod_p80* is the repo-wide 80th percentile of per-function
    modification counts, loaded from the persisted ``git_function_blame``
    rollup (see :func:`load_stored_function_mod_p80`). It is passed through to
    the health analyzer so the Function Hotspot gate is scored against the full
    repo instead of this run's changed-files subset (issue #1484). ``None``
    makes the analyzer fall back to deriving it from the walked files.

    *stored_file_signals* is what the index says of each file's test and clones
    (:mod:`~repowise.core.analysis.health.neighbours`). An unchanged file whose
    answer this run's changes moved gets the markers reading it again, with
    *git_decay_map*, this run's time-dependent fields of the idle files, over
    *stored_git_meta* as its history. ``None`` keeps every stored answer.

    *coverage_map* is every file's stored coverage, *coverage_moved* the files whose rows
    were just replaced. ``None``: unreadable, so no unchanged file is judged this run.

    *stored_model_reads* is what the stored loops asked of the models. One that would get
    another answer is judged again; ``None`` judges every loop that may ask.

    ``None`` git metadata means the store could not be read, which is different from an
    empty mapping and narrows what the resulting report is allowed to
    overwrite. See ``load_stored_git_meta``.

    *git_decay_map* holds this run's time-dependent fields of the idle files. They
    are stored after this pass, so dead code reads them over *stored_git_meta*.

    ``timings`` records the two analyses as ``analysis.health`` and
    ``analysis.dead_code``. Their costs move independently with the edit, so
    they are never folded into one row.

    ``dead_code=False`` skips the dead-code pass and returns ``None`` for it,
    which keeps the stored findings. ``health=False`` skips the health pass
    the same way, for a caller that re-scores every file afterwards: the changed
    files' symbols still get their complexity, which the pages and the symbol rows
    written before that re-score read. *measured* collects those files.
    """
    log = log or _noop_log

    # Run partial code-health analysis up front so both the index-only
    # and full paths can upsert findings/metrics for changed files only.
    # The full file-list is needed because duplication is cross-file —
    # but only files in ``changed_paths`` produce new findings/metrics.
    partial_health_report = None
    if health:
        if timings is not None:
            timings.start("analysis.health")
        try:
            # Performance is interprocedural. Recompute one bounded bidirectional
            # execution closure so a changed caller can still see an unchanged sink
            # and an unchanged caller can react to a changed sink. The index is
            # built once; this is a multi-source walk, not one walk per finding.
            from repowise.core.analysis.communities import file_community_labels
            from repowise.core.analysis.execution_graph import ExecutionGraphIndex
            from repowise.core.analysis.health import HealthAnalyzer
            from repowise.core.analysis.health.config import HealthConfig
            from repowise.core.analysis.health.engine import repo_dependents_p80
            from repowise.core.analysis.health.models import Usage
            from repowise.core.analysis.health.neighbours import (
                OracleMoves,
                Standing,
                StoredSignals,
            )
            from repowise.core.analysis.health.perf.model_reads import UNKNOWN_READS, model_reads
            from repowise.core.analysis.health.perf.orm_models import build_model_index
            from repowise.core.analysis.health.scope import scores_language
            from repowise.core.analysis.health.source_reader import disk_source_reader
            from repowise.core.persistence.crud._shared import run_sync

            from .changes import SHORT_GRAPH, GraphDelta, Unknown, only_places_moved

            _health_changed = {
                fd.path for fd in file_diffs if fd.status in ("added", "modified", "renamed")
            }
            parsed_paths = {pf.file_info.path for pf in parsed_files}
            execution_index = ExecutionGraphIndex(graph_builder.graph())
            _performance_changed = execution_index.affected_files(_health_changed) & parsed_paths
            if stored_performance_callers is not None:
                historical_callers = stored_performance_callers & parsed_paths
                _performance_changed |= (
                    execution_index.affected_files(historical_callers) & parsed_paths
                )
            # A caller elsewhere, or the bar all callers set, makes a function hot or not
            # without an edge between its file and a changed one.
            _snapshot = getattr(graph_builder, "previous_seed_edges", None) or {}
            _judged_by = _snapshot.get("health_usage")
            _usage = Usage(**_judged_by) if _judged_by else None
            _moved_callers = _callers_of_moved_calls(
                graph_builder,
                _health_changed | {fd.old_path for fd in file_diffs if fd.status == "renamed"},
            )
            # A path has four calls at most, and the moved one is one of them.
            _performance_changed |= parsed_paths & (
                parsed_paths
                if _moved_callers is None
                else execution_index.files_around(_moved_callers, forward_depth=0, reverse_depth=3)
            )
            _performance_changed |= (
                _files_of_moved_hot_functions(
                    _usage, execution_index.in_degree, stored_file_signals
                )
                & parsed_paths
            )
            # A loop is also judged by the model it reads, which no edge from it shows.
            _models = None
            if file_diffs:
                with timed(timings, "analysis.health.models"):
                    _models = build_model_index(parsed_files, disk_source_reader)
                    _performance_changed |= parsed_paths & _files_of_moved_models(
                        stored_model_reads, _models, parsed_files
                    )
            # A loop owner the closure re-scores keeps a cross-function finding
            # only if the pass walks the sink its calls reach, and the closure
            # walks back to an owner without following the owner's other calls.
            # So the walk also covers every file the owners reach within the
            # cross-function depth (one hop to the loop callee, three to the
            # sink). Those files are read for their sinks, not re-scored.
            _sink_files = (
                execution_index.affected_files(
                    _performance_changed, forward_depth=4, reverse_depth=0
                )
                & parsed_paths
            ) - _performance_changed
            _health_scope = _health_changed | _performance_changed | _sink_files
            # Scored files that are gone: nothing to walk, but the files they used or
            # were a clone or a test of are judged without them.
            _gone = (stored_file_signals or {}).keys() & {
                fd.path if fd.status == "deleted" else fd.old_path
                for fd in file_diffs
                if fd.status in ("deleted", "renamed")
            }
            _delta = getattr(graph_builder, "graph_delta", None)
            _oracle_moves = None
            _short = isinstance(_delta, Unknown) and _delta.reason == SHORT_GRAPH
            if _short:
                # A helper may be what is missing. The next update judges every test.
                _oracle_moves = OracleMoves()
            # When no health pass followed the last graph (``--working-tree``), what moved
            # since is not what moved since the findings.
            elif (
                _usage is not None
                and not _snapshot.get("health_behind")
                and isinstance(_delta, GraphDelta)
            ):
                _tests = {pf.file_info.path for pf in parsed_files if pf.file_info.is_test}
                _before = {
                    node.node_id: bool(node.before.get("is_test"))
                    for node in _delta.nodes
                    if node.before is not None and node.before.get("node_type", "file") == "file"
                }
                _oracle_moves = OracleMoves(
                    edges=tuple((e.source, e.target, e.before, e.after) for e in _delta.edges),
                    tests=frozenset(_tests | {path for path, was in _before.items() if was}),
                    turned=frozenset(
                        path for path, was in _before.items() if was != (path in _tests)
                    ),
                    edited=frozenset(_health_changed & _tests),
                )
            _health_analyzer = HealthAnalyzer(
                graph_builder.graph(),
                git_meta_map=git_meta_map,
                parsed_files=parsed_files,
                community_label_map=file_community_labels(graph_builder),
                duplication_cache_dir=Path(repo_path) / ".repowise",
                repo_root=repo_path,
                coverage_map=coverage_map,
                execution_graph=execution_index,
                model_index=_models,
            )
            # Any change can move the graph: a deleted manifest takes the imports it resolved.
            if file_diffs:
                _analyzer_config = HealthConfig.analyzer_config(
                    repo_path, [pf.file_info.path for pf in parsed_files]
                )
                _stored = None
                # Without the stored git rows no file would read as a hotspot.
                if None not in (stored_file_signals, stored_git_meta, coverage_map):
                    _idle = {
                        path: signals
                        for path, signals in stored_file_signals.items()
                        if path not in _health_changed
                    }
                    _stored = StoredSignals(
                        files=_idle,
                        git_meta=_current_rows(
                            _idle, stored_git_meta, git_decay_map, git_meta_map
                        ),
                        co_change_known=_co_change_known(
                            repo_path, _idle, stored_git_meta, git_decay_map, git_meta_map
                        ),
                        config=_analyzer_config,
                        coverage_moved=coverage_moved,
                        graph_reads=_usage.graph_reads if _usage else None,
                        graph_held=not _snapshot.get("health_behind")
                        and isinstance(_delta, GraphDelta)
                        and only_places_moved(_delta),
                        beside_graph=_usage.beside_graph if _usage else None,
                        function_commits=lambda paths: run_sync(
                            lambda: load_function_commits(repo_path, paths)
                        ),
                        standing=None
                        if _usage is None
                        else Standing(
                            _usage.dependents,
                            repo_dependents_p80(_usage.dependents),
                            stored_git_meta,
                        ),
                        oracle_moves=_oracle_moves,
                        graph_short=_short,
                    )
                _analyzer_config = _performance_only_config(
                    _analyzer_config, (_performance_changed | _sink_files) - _health_changed
                )
                partial_health_report = _health_analyzer.analyze(
                    _analyzer_config,
                    changed_files=_health_scope,
                    repo_function_mod_p80=repo_function_mod_p80,
                    timings=timings,
                    # Clone pairs are read only for code; a prose-only change splices nothing.
                    duplication_files={
                        pf.file_info.path
                        for pf in parsed_files
                        if pf.file_info.path in _health_changed
                        and scores_language(pf.file_info.language)
                    }
                    | _gone,
                    stored=_stored,
                )
                # The users of a file it is short of are not counted.
                if _short:
                    partial_health_report.usage = None
                # The rows are written all the same, so no later run would see what moved.
                if _stored is None:
                    partial_health_report.incomplete |= {"the unchanged files"}
                if lost := _lost_files(
                    file_diffs, _health_changed - parsed_paths, graph_builder, stored_file_signals
                ):
                    partial_health_report.incomplete |= lost
                # The closure exists only to refresh interprocedural performance.
                # Preserve the historical changed-file scope for every other
                # dimension, metric, blame row, and refactoring detector.
                partial_health_report.authoritative_paths = set(_health_changed)
                partial_health_report.performance_authoritative_paths = set(_performance_changed)
                partial_health_report.follow_change(file_diffs, base_ref)
                partial_health_report.metrics = [
                    metric
                    for metric in partial_health_report.metrics
                    if metric.file_path in _health_changed
                ]
                partial_health_report.findings = [
                    finding
                    for finding in partial_health_report.findings
                    if finding.file_path in _health_changed
                    or (
                        finding.dimension == "performance"
                        and finding.file_path in _performance_changed
                    )
                ]
                partial_health_report.refactoring_suggestions = [
                    suggestion
                    for suggestion in partial_health_report.refactoring_suggestions
                    if suggestion.file_path in _health_changed
                    or suggestion.refactoring_type == "performance_fix"
                ]
                partial_health_report.function_blame_rows = [
                    row
                    for row in partial_health_report.function_blame_rows
                    if row.get("file_path") in _health_changed
                ]
                partial_health_report.function_blame_files &= _health_changed
                _rescored = _health_changed | _performance_changed
                _left = partial_health_report.deleted_paths | partial_health_report.renamed_paths.keys()
                _asked = stored_model_reads
                if _asked is None:  # every loop parsed now was judged, and only those
                    _asked = {
                        path: UNKNOWN_READS
                        for path in (stored_file_signals or {}).keys() - parsed_paths
                        if path.endswith(".py")
                    }
                partial_health_report.model_reads = {
                    path: asked
                    for path, asked in _asked.items()
                    # One this run could not parse keeps its questions for the next.
                    if path not in _left and path not in _rescored
                } | model_reads(_models, _rescored)
                # The writer replaces facts only for the re-scored files, so a
                # sink file's rows would land on top of its stored ones.
                if partial_health_report.function_facts is not None:
                    from repowise.core.ingestion.symbol_identity import file_of_symbol

                    partial_health_report.function_facts = [
                        row
                        for row in partial_health_report.function_facts
                        if file_of_symbol(row["symbol_id"]) in _rescored
                    ]
                log(
                    f"Health analysis (partial): [cyan]{len(_health_changed)} changed[/cyan], "
                    f"[cyan]{len(_performance_changed)} performance-affected[/cyan], "
                    f"[yellow]{len(partial_health_report.findings)} findings[/yellow]"
                )
                if partial_health_report.clone_note:
                    log(f"[yellow]{partial_health_report.clone_note}[/yellow]")
        except Exception as exc:
            log(f"[yellow]Health analysis skipped: {exc}[/yellow]")
            partial_health_report = None  # half prepared, it must not pass for a whole one
        finally:
            if timings is not None:
                timings.stop("analysis.health")
    else:
        found = _measure_changed(repo_path, graph_builder, parsed_files, file_diffs, log)
        if measured is not None:
            measured |= found

    # Run dead-code analysis up front so both branches can persist its
    # results. Previously this sat below the ``if index_only``
    # short-circuit, which left the closure's reference to
    # ``dead_code_report`` unbound and crashed every ``--index-only`` run.
    dead_code_report = None
    if not dead_code:
        return partial_health_report, None
    if timings is not None:
        timings.start("analysis.dead_code")
    try:
        from repowise.core.analysis.dead_code import DeadCodeAnalyzer

        # parsed_files enables the source-scan rescues (dynamic markers,
        # bundler aliases, export aliases) on the update path, matching init.
        #
        # This run's freshly indexed rows win over the stored ones for the
        # files they cover; the stored rows carry every other file, which is
        # what init's analyzer had and this path did not.
        _dead_code_git_meta = dict(stored_git_meta or {})
        for _path, _row in (git_decay_map or {}).items():
            if _path in _dead_code_git_meta:
                _dead_code_git_meta[_path] = {**_dead_code_git_meta[_path], **_row}
        _dead_code_git_meta.update(git_meta_map)
        # Files the walk dropped (size, no language spec, generated). This
        # report is persisted repo-wide (see below), so without them an update
        # would re-derive the verdicts init had clamped and write them back
        # unclamped — the #1237 cascade would return, looking like the fix had
        # regressed.
        _traversal_stats = getattr(graph_builder, "traversal_stats", None)
        _dead_code_analyzer = DeadCodeAnalyzer(
            graph_builder.graph(),
            _dead_code_git_meta,
            parsed_files=graph_builder._parsed_files,
            source_map=source_map,
            repo_root=repo_path,
            unindexed_source_files=(
                _traversal_stats.unindexed_source_files() if _traversal_stats is not None else []
            ),
            dotnet_index=getattr(graph_builder, "dotnet_index", None),
            build_units=getattr(graph_builder, "build_units", None),
        )
        # Repo-wide, and persisted repo-wide. The detectors were always
        # repo-wide — the update path just discarded everything outside the
        # change set before writing, which is why an unchanged file that the
        # change had made dead (or brought back to life) kept its old verdict
        # until someone re-indexed from scratch.
        dead_code_report = _dead_code_analyzer.analyze()

        # What this report is allowed to overwrite.
        #
        # When the stored read succeeded, this run's git knowledge is the same
        # knowledge a full index had — the stored rows ARE what the last full
        # index wrote, with this run's fresher ones on top — so every finding
        # carries the same facts here as there and the report speaks for the
        # whole repository. That includes files with no git row at all: a
        # full index had no row for them either, so holding them back would
        # protect nothing while leaving
        # exactly the stale verdicts this is meant to fix. Coverage is not the
        # test, and cannot be: ``git_metadata`` legitimately covers only the
        # files ``index_repo`` produced.
        #
        # When the read FAILED, this run knows strictly less than the index it
        # would be overwriting: every finding outside the change set would be
        # written back without its owner and its commit dates. So it speaks
        # only for the
        # files it re-indexed this run, which is the behavior this path had
        # before it was widened.
        dead_code_report.authoritative_paths = (
            None if stored_git_meta is not None else frozenset(git_meta_map)
        )
        if dead_code_report.authoritative_paths is not None:
            log(
                "[yellow]Dead-code findings limited to "
                f"{len(dead_code_report.authoritative_paths)} re-indexed files; "
                "the rest keep their previous verdict[/yellow]"
            )
    except Exception as exc:
        log(f"[yellow]Dead code analysis skipped: {exc}[/yellow]")
    finally:
        if timings is not None:
            timings.stop("analysis.dead_code")

    return partial_health_report, dead_code_report


@dataclass(frozen=True)
class DocDriftUpdate:
    """What an update tells the drift pass about the change it is applying."""

    base_ref: str | None = None
    """The commit the update diffs from, to the working tree."""
    changed_paths: tuple[str, ...] = ()
    """Every path the update adds, edits, deletes or renames (both sides)."""
    symbol_names: frozenset[str] | None = None
    """The index's symbol names; ``None`` reads them from the graph."""
    unanswered_names: Mapping[str, int] | None = field(default_factory=dict)
    """What :func:`~.loaders.load_unanswered_doc_names` returned."""

    @classmethod
    def from_file_diffs(
        cls,
        base_ref: str | None,
        file_diffs: Iterable[Any],
        unanswered_names: Mapping[str, int] | None,
    ) -> DocDriftUpdate:
        paths = tuple(p for fd in file_diffs for p in (fd.path, fd.old_path) if p)
        return cls(base_ref, paths, unanswered_names=unanswered_names)


def run_doc_drift_partial(
    graph_builder: Any,
    source_map: dict[str, bytes] | None,
    *,
    repo_path: Any | None = None,
    log: LogFn | None = None,
    timings: PhaseTimings | None = None,
    update: DocDriftUpdate | None = None,
) -> Any | None:
    """Re-check the repository's own markdown on the incremental path.

    Its own function rather than a third member of
    :func:`run_partial_analysis`'s tuple, mirroring the full path where drift is
    its own phase. Returns ``None`` when the pass could not run, which the
    caller must treat as "write nothing".

    The cheap kinds are re-derived for every document. Symbol references are
    re-resolved only where *update* could have changed them (see
    :class:`~repowise.core.analysis.doc_drift.symbols.SymbolRecheck`); the rest
    carry forward in the store.
    """
    log = log or _noop_log
    if not source_map:
        return None

    with timed(timings, "analysis.doc_drift"):
        try:
            from repowise.core.analysis.doc_drift import DocDriftAnalyzer

            # The traversal, not the parse set. ``source_map`` omits files that
            # failed to read or parse, and resolving against that narrower tree
            # turns a live path into a fabricated "missing" finding.
            tracked_paths = getattr(graph_builder, "traversed_file_paths", None)
            if not tracked_paths:
                return None

            root = Path(repo_path) if repo_path else None
            report = DocDriftAnalyzer(
                source_map=source_map,
                tracked_paths=tracked_paths,
                repo_root=root,
                symbols=_drift_symbol_options(graph_builder, root, update or DocDriftUpdate()),
                cache_dir=root / ".repowise" if root is not None else None,
            ).analyze()
            report.authoritative_paths = report.documents
            if report.total_findings:
                log(f"Doc drift findings: [yellow]{report.total_findings}[/yellow]")
            return report
        except Exception as exc:
            log(f"[yellow]Doc drift analysis skipped: {exc}[/yellow]")
            return None


def _drift_symbol_options(graph_builder: Any, root: Path | None, update: DocDriftUpdate) -> Any:
    """The drift pass's symbol options for *update*; ``None`` without a working tree."""
    from repowise.core.analysis.doc_drift.symbols import (
        SymbolOptions,
        graph_symbol_names,
        symbol_recheck,
    )

    if root is None:
        return None
    names = update.symbol_names
    if names is None:
        names = graph_symbol_names(graph_builder.graph())
    return SymbolOptions(
        names,
        symbol_recheck(root, update.base_ref, update.changed_paths, update.unanswered_names),
    )
