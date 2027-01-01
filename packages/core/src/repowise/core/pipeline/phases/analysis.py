"""Pipeline analysis phase.

Extracted from the former monolithic ``orchestrator.py``; ``run_pipeline`` (in
orchestrator.py) imports these phase functions. No CLI/click/rich imports.
"""

from __future__ import annotations

import asyncio
from collections.abc import Container
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from repowise.core.analysis.decisions.discovery import (
    DISCOVERY_SOURCE,
    DiscoveryOutcome,
    DiscoveryReport,
    run_update_discovery,
)
from repowise.core.analysis.held_origins import shown_hotspot_count
from repowise.core.index_scope import FAST_TO_FULL_COMMAND, MODEL_COMMAND
from repowise.core.pipeline.progress import ProgressCallback

from ._common import _phase_done

# Shown for the model-only decision sources of a deterministic run, which may
# well have a key configured.
STRUCTURAL_RUN_REASON = f"this run builds from code; {MODEL_COMMAND} adds them"
# The same for a fast run, which writes no pages for `generate` to work on.
INDEX_ONLY_RUN_REASON = f"this run writes no documentation; {FAST_TO_FULL_COMMAND} adds them"

if TYPE_CHECKING:
    from repowise.core.analysis.health.duplication.isolation import CloneScanAhead

logger = structlog.get_logger(__name__)


# Seconds the decision sources get together, and each session pass after them.
# Large repos with tens of thousands of files can take arbitrarily long.
DECISION_EXTRACTION_TIMEOUT_SECS = 300

# Where a decision came from, in report order, spelled the way a reader who has
# never seen the extractor would say it ("ADR" alone is unexplained jargon).
_DECISION_SOURCE_LABELS: tuple[tuple[str, str], ...] = (
    ("inline_marker", "from inline markers"),
    ("adr", "from ADR files"),
    ("pr", "from pull requests"),
    ("git_archaeology", "from git history"),
    ("comment", "from comments"),
    ("session", "from agent sessions"),
    ("session_discovery", "from session discovery"),
    ("conventions", "from code conventions"),
)


def _dead_code_line(report: Any) -> str:
    """The progress line's counts: the default list, and how many it leaves out."""
    from repowise.core.analysis.dead_code.serving import (
        NEED_A_LOOK_COMMAND,
        headline_counts,
        need_a_look_text,
    )

    # Health has not stored the origins yet: the path decides.
    counts = headline_counts(report.findings, {})
    kinds = counts["by_kind"]
    line = (
        f"→ {kinds.get('unreachable_file', 0)} unreachable files · "
        f"{kinds.get('unused_export', 0)} unused exports · "
        f"~{counts['deletable_lines']:,} deletable lines"
    )
    more = need_a_look_text(counts["need_a_look"], NEED_A_LOOK_COMMAND)
    return f"{line} · {more}" if more else line


async def _run_dead_code_analysis(
    graph_builder: Any,
    git_meta_map: dict[str, dict],
    *,
    source_map: dict[str, bytes] | None = None,
    repo_path: Any | None = None,
    traversal_stats: Any | None = None,
    progress: ProgressCallback | None,
) -> Any | None:
    """Run dead code detection (pure graph traversal, no LLM)."""
    try:
        from repowise.core.analysis.dead_code import DeadCodeAnalyzer

        # Five detectors run sequentially inside analyze(); drive a
        # determinate bar so users see progress instead of "0".
        dead_code_steps = 5
        if progress:
            progress.on_phase_start("dead_code", dead_code_steps)

        # Files the traverser dropped; see TraversalStats.unindexed_source_files.
        unindexed_source_files = (
            traversal_stats.unindexed_source_files() if traversal_stats is not None else []
        )

        analyzer = DeadCodeAnalyzer(
            graph_builder.graph(),
            git_meta_map,
            parsed_files=graph_builder._parsed_files,
            source_map=source_map,
            repo_root=repo_path,
            unindexed_source_files=unindexed_source_files,
            dotnet_index=getattr(graph_builder, "dotnet_index", None),
            build_units=getattr(graph_builder, "build_units", None),
        )

        def _step(_stage: str) -> None:
            if progress:
                progress.on_item_done("dead_code")

        report = await asyncio.to_thread(analyzer.analyze, None, on_step=_step)

        if progress:
            progress.on_message("info", _dead_code_line(report))

        _phase_done(progress, "dead_code")
        return report
    except Exception as exc:
        if progress:
            progress.on_message("warning", f"Dead code detection skipped: {exc}")
        _phase_done(progress, "dead_code")
        return None


async def _run_doc_drift_analysis(
    source_map: dict[str, bytes] | None,
    *,
    file_infos: list[Any] | None = None,
    graph_builder: Any | None = None,
    repo_id: str = "",
    repo_path: Path | None = None,
    progress: ProgressCallback | None,
) -> Any | None:
    """Check the repository's own markdown against the tree (no LLM).

    Reads bytes ingestion already decoded rather than re-walking the tree: this
    runs on every ``init``, and the update path runs the same analyzer through
    :func:`~repowise.core.pipeline.incremental.run_doc_drift_partial`, so a
    second pass over the repository would be a real regression.
    """
    try:
        from repowise.core.analysis.doc_drift import DocDriftAnalyzer
        from repowise.core.analysis.doc_drift.symbols import SymbolOptions, graph_symbol_names

        # analyze() drives three stages: collect, index, resolve.
        if progress:
            progress.on_phase_start("doc_drift", 3)

        # Built here rather than at the call site: the gather has no
        # per-member exception wrapper, so an argument expression evaluated in
        # the caller's frame would raise outside this try and abort the whole
        # index run.
        tracked_paths = {fi.path for fi in file_infos} if file_infos else None

        analyzer = DocDriftAnalyzer(
            repo_id,
            source_map=source_map,
            tracked_paths=tracked_paths,
            repo_root=repo_path,
            symbols=(
                SymbolOptions(graph_symbol_names(graph_builder.graph())) if graph_builder else None
            ),
            cache_dir=Path(repo_path) / ".repowise" if repo_path else None,
        )

        def _step(_stage: str) -> None:
            if progress:
                progress.on_item_done("doc_drift")

        report = await asyncio.to_thread(analyzer.analyze, None, on_step=_step)

        if progress and report.documents_scanned:
            progress.on_message(
                "info",
                f"→ {report.total_findings} drift findings across "
                f"{report.documents_scanned} documents "
                f"({report.references_checked:,} references checked)",
            )

        _phase_done(progress, "doc_drift")
        return report
    except Exception as exc:
        if progress:
            progress.on_message("warning", f"Documentation drift check skipped: {exc}")
        _phase_done(progress, "doc_drift")
        return None


def _build_pipeline_coverage(
    repo_path: Path,
    parsed_files: list[Any],
    explicit_paths: list[Path] | None,
    *,
    progress: ProgressCallback | None,
) -> tuple[dict[str, dict], list[Any], str | None, Any]:
    """Discover/parse/resolve coverage reports for an indexing run.

    Returns ``(coverage_map, resolved_files, source_format, provenance)``, the
    last a ``CoverageProvenance`` or ``None`` when no report was read.
    Best-effort: any failure logs and yields an empty map so health analysis
    proceeds without coverage. Unmatched report files are surfaced via
    *progress* so "coverage didn't show up" is never silent.
    """
    try:
        from repowise.core.analysis.health.coverage import (
            CoverageConfig,
            build_coverage_map,
            prefix_hint,
        )
        from repowise.core.repo_config import load_repo_config

        cfg = CoverageConfig.from_repo_config(load_repo_config(repo_path))

        reports = dict.fromkeys(explicit_paths) if explicit_paths else cfg.reports(repo_path)
        report_paths = list(reports)
        if not report_paths:
            return {}, [], None, None

        repo_keys = {pf.file_info.path for pf in parsed_files}
        resolved, errors = build_coverage_map(
            repo_path,
            report_paths,
            repo_keys,
            coverage_format=cfg.format,
            strip_prefix=cfg.strip_prefix,
            path_prefix=cfg.path_prefix,
            report_prefixes=reports,
            ignore=cfg.ignore,
        )

        if progress:
            names = ", ".join(p.name for p in report_paths[:3])
            more = f" (+{len(report_paths) - 3} more)" if len(report_paths) > 3 else ""
            progress.on_message(
                "info",
                f"→ coverage: {0 if resolved.withheld else resolved.matched} files "
                f"matched from {names}{more}",
            )
            skipped = len(resolved.unmatched) + len(resolved.ambiguous)
            sample = ", ".join((resolved.unmatched + resolved.ambiguous)[:3])
            if resolved.withheld:
                progress.on_message(
                    "warning",
                    f"  ↳ {skipped} report file(s) did not map (e.g. {sample}), more "
                    "than half the report, so no coverage was kept; "
                    f"{prefix_hint(resolved.suggested_prefixes)}.",
                )
            elif skipped:
                progress.on_message(
                    "warning",
                    f"  ↳ {skipped} report file(s) did not map to the repo tree "
                    f"(e.g. {sample}). Set coverage.strip_prefix in "
                    f".repowise/config.yaml if paths are off.",
                )
            for path, err in errors:
                progress.on_message("warning", f"  ↳ coverage {path.name}: {err}")
            if stale := resolved.alignment.warning():
                progress.on_message("warning", f"  ↳ coverage: {stale}")

        return (
            resolved.coverage_map,
            resolved.files,
            resolved.source_format,
            resolved.provenance,
        )
    except Exception as exc:
        if progress:
            progress.on_message("warning", f"Coverage ingestion skipped: {exc}")
        logger.debug("pipeline_coverage_failed", error=str(exc))
        return {}, [], None, None


def _analyzer_config(repo_path: Path | None, parsed_files: list[Any]) -> dict[str, object] | None:
    """The overrides of ``.repowise/health-rules.json``; None without a usable file."""
    if repo_path is None:
        return None
    from repowise.core.analysis.health.config import HealthConfig

    return HealthConfig.analyzer_config(repo_path, [pf.file_info.path for pf in parsed_files])


def start_clone_scan(
    repo_path: Path, parsed_files: list[Any], git_meta_map: dict[str, dict]
) -> CloneScanAhead | None:
    """Start the health pass's clone scan now, so it runs beside the index checkpoint.

    None when the pass does not want it, when the scan would share this
    process, or when the machine has no core or memory for a second one: the
    pass then runs it itself.
    """
    from repowise.core.analysis.health.duplication.isolation import CloneScanAhead, runs_apart
    from repowise.core.ingestion.git_indexer.indexer import git_worker_count

    from .ingestion import parse_pool_workers

    files = len(parsed_files)
    if not runs_apart(files):
        return None
    if min(parse_pool_workers(files), git_worker_count(files)) < 2:
        return None
    try:
        config = _analyzer_config(repo_path, parsed_files) or {}
        if "dry_violation" in config.get("disabled_biomarkers", ()):
            return None
        return CloneScanAhead(parsed_files, git_meta_map, repo_path / ".repowise")
    except Exception as exc:
        logger.warning("clone_scan_not_started_ahead", error=str(exc))
        return None


async def _run_health_analysis(
    graph_builder: Any,
    git_meta_map: dict[str, dict],
    parsed_files: list[Any],
    *,
    repo_path: Path | None = None,
    coverage_report_paths: list[Path] | None = None,
    clone_scan: Any | None = None,
    progress: ProgressCallback | None,
) -> Any | None:
    """Run code-health analysis (complexity + biomarkers + scoring)."""
    try:
        from repowise.core.analysis.communities import file_community_labels
        from repowise.core.analysis.health import HealthAnalyzer

        if progress:
            # Two ticks per parsed file: one when its AST walk completes,
            # one when its biomarker evaluation completes. Without the
            # walk tick the bar sits at 0 through the duplication scan and
            # the entire pre-walk — most of the phase's wall-clock.
            progress.on_phase_start("health", 2 * len(parsed_files))

        # Ingest coverage (auto-discovered or explicitly passed) so biomarkers
        # see real line/branch coverage instead of the has_test_file fallback.
        coverage_map: dict[str, dict] = {}
        coverage_files: list[Any] = []
        coverage_format: str | None = None
        coverage_provenance: Any = None
        if repo_path is not None:
            (
                coverage_map,
                coverage_files,
                coverage_format,
                coverage_provenance,
            ) = _build_pipeline_coverage(
                repo_path, parsed_files, coverage_report_paths, progress=progress
            )

        analyzer = HealthAnalyzer(
            graph_builder.graph(),
            git_meta_map=git_meta_map,
            parsed_files=parsed_files,
            community_label_map=file_community_labels(graph_builder),
            coverage_map=coverage_map,
            duplication_cache_dir=(repo_path / ".repowise") if repo_path is not None else None,
            repo_root=repo_path,
            clone_scan=clone_scan,
        )
        analyzer_config = _analyzer_config(repo_path, parsed_files)

        def _step(_path: str) -> None:
            if progress:
                progress.on_item_done("health")

        # Parallel path for repos large enough to benefit (tree-sitter
        # releases the GIL during parsing, so asyncio.gather over a
        # thread pool actually scales). Threshold chosen so small repos
        # avoid the overhead.
        if len(parsed_files) >= 500:
            report = await analyzer.analyze_async(analyzer_config, on_step=_step)
        else:
            report = await asyncio.to_thread(analyzer.analyze, analyzer_config, on_step=_step)

        # Carry resolved coverage onto the report so the persister can write
        # the coverage_files table alongside the health metrics.
        if coverage_files:
            report.coverage_files = coverage_files
            report.coverage_format = coverage_format
            report.coverage_provenance = coverage_provenance

        if progress:
            progress.on_message("info", _health_summary(report, git_meta_map))
            if report.clone_note:
                # A search cut at its limit is cut on every run: no reason to exit as incomplete.
                failed = "clone detection" in report.incomplete
                progress.on_message("warning" if failed else "notice", report.clone_note)

        _phase_done(progress, "health")
        return report
    except Exception as exc:
        if progress:
            progress.on_message("warning", f"Health analysis skipped: {exc}")
        _phase_done(progress, "health")
        return None


def _health_summary(report: Any, git_meta_map: dict[str, dict]) -> str:
    """The health phase's closing line. Its hotspot count is the one every
    surface quotes: the scored files' origins are known only from here.

    The worst file is picked from production code, and the average counts
    every scored file, so vendored, generated or test code can pull the average
    below the worst. Production's own average sits beside the worst whenever
    the two populations differ, labelled as ``repowise health`` labels it.
    """
    kpis = report.kpis
    avg = kpis.get("average_health")
    worst = kpis.get("worst_performer_score")
    production = kpis.get("production_average")
    hotspots = shown_hotspot_count(
        git_meta_map, {m.file_path: m.code_origin for m in report.metrics}
    )
    parts = [f"→ {len(report.findings)} health findings"]
    # ``None`` when no file was scored (only data, markup or config files).
    if avg is not None:
        parts.append(f"code health {avg}/10")
    if production is not None and kpis.get("production_file_count") != kpis.get("file_count"):
        parts.append(f"production code {production}/10")
    if worst is not None:
        parts.append(f"worst {worst}/10")
    if hotspots:
        parts.append(f"{hotspots:,} hotspots")
    return " · ".join(parts)


async def _run_session_discovery(
    repo_path: Path,
    *,
    llm_client: Any | None,
    policy: Any,
    report: Any,
    indexed: Container[str] | None = None,
) -> DiscoveryOutcome:
    """The one broad session-discovery call, folded into the decision report.

    Never raises: a discovery outage must degrade this phase's reporting, not
    lose the decisions every other source already found.
    """
    try:
        outcome = await asyncio.wait_for(
            run_update_discovery(
                repo_path,
                provider=llm_client,
                policy=policy,
                indexed=indexed,
            ),
            timeout=DECISION_EXTRACTION_TIMEOUT_SECS,
        )
    except Exception as exc:
        outcome = DiscoveryOutcome(report=DiscoveryReport(status="failed", reason=_why(exc)))
    if outcome.decisions:
        report.decisions.extend(outcome.decisions)
        report.by_source[DISCOVERY_SOURCE] = len(outcome.decisions)
        report.total_found = len(report.decisions)
    return outcome


async def _run_decision_extraction(
    repo_path: Path,
    *,
    llm_client: Any | None,
    graph_builder: Any,
    git_meta_map: dict[str, dict],
    parsed_files: list[Any],
    source_map: dict[str, bytes] | None = None,
    progress: ProgressCallback | None,
    no_model_reason: str | None = None,
    only_sources: Container[str] | None = None,
) -> Any | None:
    """Extract architectural decisions from source and git history.

    *no_model_reason* replaces the no-provider reason when the caller chose a
    run without a model rather than having none configured. *only_sources* runs
    just those index sources and skips the session passes: the later run that
    fills in the lanes a keyless index could not.
    """
    try:
        from repowise.core.analysis.decision_extractor import DecisionExtractor
        from repowise.core.analysis.decisions.policy import resolve_policy
        from repowise.core.repo_config import load_repo_config

        # Sources run concurrently inside extract_all(); drive a determinate
        # bar so users see live progress. The resolved policy decides which
        # sources run and which of them may call a model.
        repo_cfg = load_repo_config(repo_path)
        policy = resolve_policy(repo_cfg).policy
        enabled = _index_sources(policy, only_sources)
        if progress:
            progress.on_phase_start("decisions", len(enabled))

        # The indexed file set bounds what a session-mined record may claim
        # to govern: a transcript names scratch files, plan docs and sibling
        # checkouts, and only this set knows which paths are this codebase.
        indexed = frozenset(source_map) if source_map else None

        extractor = DecisionExtractor(
            repo_path=repo_path,
            provider=llm_client,
            graph=graph_builder.graph(),
            git_meta_map=git_meta_map,
            parsed_files=parsed_files,
            source_map=source_map,
            policy=policy,
        )

        def _decision_step(_source: str) -> None:
            if progress:
                progress.on_item_done("decisions")

        report = await extractor.extract_all(
            on_step=_decision_step,
            enabled_sources=enabled,
            timeout=DECISION_EXTRACTION_TIMEOUT_SECS,
        )

        if only_sources is None:
            await _session_passes_and_report(
                repo_path,
                llm_client=llm_client,
                policy=policy,
                report=report,
                indexed=indexed,
                enabled=enabled,
                progress=progress,
                no_model_reason=no_model_reason,
            )

        _phase_done(progress, "decisions")
        return report
    except Exception as exc:
        _report_extraction_failure(exc, progress, lane_only=only_sources is not None)
        return None


def _report_extraction_failure(
    exc: Exception, progress: ProgressCallback | None, *, lane_only: bool
) -> None:
    # Lane runs without a progress sink have a CLI handler for safe categories.
    if (
        lane_only
        and progress is None
        and isinstance(exc, (TimeoutError, PermissionError, ConnectionError))
    ):
        raise exc
    if progress:
        progress.on_message("warning", f"Decision extraction skipped: {exc}")
    _phase_done(progress, "decisions")


def _index_sources(policy: Any, only_sources: Container[str] | None) -> tuple[str, ...]:
    """The policy's enabled index sources, narrowed to *only_sources* when given."""
    enabled = policy.enabled_index_sources()
    if only_sources is None:
        return enabled
    return tuple(key for key in enabled if key in only_sources)


async def _session_passes_and_report(
    repo_path: Path,
    *,
    llm_client: Any | None,
    policy: Any,
    report: Any,
    indexed: Container[str] | None,
    enabled: Any,
    progress: ProgressCallback | None,
    no_model_reason: str | None = None,
) -> None:
    """Session mining, broad discovery, then the per-source summary lines."""
    await _add_session_decisions(
        repo_path,
        llm_client=llm_client,
        policy=policy,
        report=report,
        indexed=indexed,
        progress=progress,
    )
    # After the miner: its single read is what filled the discovery span queue.
    discovery = await _run_session_discovery(
        repo_path, llm_client=llm_client, policy=policy, report=report, indexed=indexed
    )
    if progress:
        _report_decision_sources(
            progress,
            report,
            policy=policy,
            enabled=enabled,
            discovery=discovery,
            provider_available=llm_client is not None,
            no_model_reason=no_model_reason,
        )


async def _add_session_decisions(
    repo_path: Path,
    *,
    llm_client: Any | None,
    policy: Any,
    report: Any,
    indexed: Container[str] | None,
    progress: ProgressCallback | None,
) -> None:
    """Append agent-session decisions to *report*; a mining failure only warns.

    Appended after ``extract_all``'s substring gate on purpose: the miner enforces
    its own grounding contract. Not gated on a provider, since the same pass
    records transcript episodes; the miner skips its model pass when it has none.
    """
    try:
        from repowise.core.sessions.miners.decisions import mine_session_decisions

        if policy.source_enabled("session"):
            session_provider = llm_client if policy.llm_allowed("session") else None
            session_decisions = await asyncio.wait_for(
                mine_session_decisions(
                    repo_path,
                    provider=session_provider,
                    harnesses=policy.harnesses,
                    collect_discovery_spans=policy.llm_allowed("session_discovery"),
                    indexed=indexed,
                ),
                timeout=DECISION_EXTRACTION_TIMEOUT_SECS,
            )
            if session_decisions:
                report.decisions.extend(session_decisions)
                report.by_source["session"] = len(session_decisions)
                report.total_found = len(report.decisions)
    except Exception as exc:
        if progress:
            progress.on_message("warning", f"Session decision mining skipped: {_why(exc)}")


def _why(exc: Exception) -> str:
    """*exc* in words; the ``TimeoutError`` of ``wait_for`` has none of its own."""
    if isinstance(exc, TimeoutError) and not str(exc):
        return f"stopped at the {DECISION_EXTRACTION_TIMEOUT_SECS:g} s limit"
    return str(exc) or type(exc).__name__


def _aside(reason: str) -> str:
    """A source's reason as the aside in a list: "switched off", not "(This source is switched off)"."""
    text = reason.rstrip(".").removeprefix("This source is ")
    return text[:1].lower() + text[1:] if text[1:2].islower() else text


def _report_decision_sources(
    progress: ProgressCallback,
    report: Any,
    *,
    policy: Any,
    enabled: Any,
    discovery: DiscoveryOutcome,
    provider_available: bool,
    no_model_reason: str | None = None,
) -> None:
    """Say per source what was found, found nothing, failed, or never ran.

    The four are kept apart so a failed or switched-off source never reads as an
    honest zero.
    """
    bs = report.by_source
    progress.on_message("info", _decision_headline(report))
    failures = dict(getattr(report, "failures", {}) or {})
    if discovery.report.status == "failed":
        failures["session_discovery"] = discovery.report.reason
    runtime, not_run = _decision_sources_not_run(
        policy, discovery, provider_available, no_model_reason
    )
    # ``session`` is mined outside the extractor, so it is never listed as empty.
    considered = set(enabled) | {DISCOVERY_SOURCE}
    # A grounded candidate is a finding even before a second sighting promotes it.
    staged = discovery.report.candidates_grounded
    empty = [
        label.removeprefix("from ")
        for source, label in _DECISION_SOURCE_LABELS
        if source in considered
        and _found_nothing(source, bs, not_run=not_run, failures=failures, staged=staged)
    ]
    if staged:
        progress.on_message("info", f"→ {staged} session-discovery candidate(s) staged for review")
    if empty:
        progress.on_message("info", f"→ Nothing found in: {', '.join(empty)}")
    for source, label in _DECISION_SOURCE_LABELS:
        if source in failures:
            progress.on_message(
                "warning",
                f"Decision source {label.removeprefix('from ')} failed, "
                f"so this run found none there: {failures[source]}",
            )
    skipped = [
        f"{label.removeprefix('from ')} ({_aside(runtime[source].reason)})"
        for source, label in _DECISION_SOURCE_LABELS
        if source in not_run
    ]
    if skipped:
        progress.on_message("info", f"→ Not run: {', '.join(skipped)}")


def _found_nothing(
    source: str, by_source: Any, *, not_run: set[str], failures: dict, staged: Any
) -> bool:
    """True when *source* ran, did not fail, and found nothing (staged discovery counts)."""
    return (
        source not in not_run
        and not by_source.get(source)
        and source not in failures
        and not (source == DISCOVERY_SOURCE and staged)
    )


def _decision_headline(report: Any) -> str:
    """Kept-vs-candidate totals plus the sources that found something.

    Per-source counts are taken before the evidence gate and the total after it,
    so the line names which number is which.
    """
    bs = report.by_source
    found = [f"{bs[source]} {label}" for source, label in _DECISION_SOURCE_LABELS if bs.get(source)]
    summary = ", ".join(found) if found else ""
    candidates = sum(bs.values())
    headline = (
        f"→ {report.total_found} architectural decisions kept from {candidates} candidates"
        if candidates > report.total_found
        else f"→ {report.total_found} architectural decisions found"
    )
    return headline + (f": {summary}" if summary else "")


def _decision_sources_not_run(
    policy: Any,
    discovery: DiscoveryOutcome,
    provider_available: bool,
    no_model_reason: str | None = None,
) -> tuple[dict[str, Any], set[str]]:
    """Runtime status per source and the togglable sources that never ran.

    Broad discovery is always considered; its own reason overrides the policy's
    as the more specific one.
    """
    runtime = {
        rt.key: _with_no_model_reason(rt, no_model_reason)
        for rt in policy.runtime(provider_available=provider_available)
    }
    not_run = {
        key
        for key, rt in runtime.items()
        if rt.togglable and rt.status in ("disabled", "skipped_no_provider")
    }
    if discovery.report.status in ("not_run", "skipped_no_provider"):
        not_run.add(DISCOVERY_SOURCE)
    discovery_reason = _with_no_model_reason(discovery.report, no_model_reason).reason
    if discovery_reason:
        runtime[DISCOVERY_SOURCE] = replace(runtime[DISCOVERY_SOURCE], reason=discovery_reason)
    return runtime, not_run


def _with_no_model_reason(status: Any, no_model_reason: str | None) -> Any:
    """*status* with *no_model_reason* when no model was chosen rather than missing."""
    if no_model_reason and status.status == "skipped_no_provider":
        return replace(status, reason=no_model_reason)
    return status
