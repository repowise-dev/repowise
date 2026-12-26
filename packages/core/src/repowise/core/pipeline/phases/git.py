"""Pipeline git phase.

Extracted from the former monolithic ``orchestrator.py``; ``run_pipeline`` (in
orchestrator.py) imports these phase functions. No CLI/click/rich imports.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import structlog

from repowise.core.co_change import parse_partners
from repowise.core.ingestion.git_indexer import GitIndexTier
from repowise.core.pipeline.progress import ProgressCallback, emit_phase_failed, emit_warning

from ._common import _phase_done

logger = structlog.get_logger(__name__)


_TRANSIENT_KEYS = ("blame_index", "history_blame_index")


def transient_git_signals(git_meta_map: dict[str, dict]) -> dict[str, dict]:
    """What :func:`drop_transient_git_signals` is about to drop, by path."""
    kept = {
        path: {key: meta[key] for key in _TRANSIENT_KEYS if key in meta}
        for path, meta in git_meta_map.items()
    }
    return {path: signals for path, signals in kept.items() if signals}


def drop_transient_git_signals(git_metadata_list: list[dict]) -> None:
    """Strip in-memory-only signals from git metadata dicts.

    The per-file ``BlameIndex`` (attached under ``"blame_index"``, or
    ``"history_blame_index"`` for a file blamed for function owners only) is consumed
    by the health biomarkers (``function_hotspot`` / ``code_age_volatility``)
    and is never meant to round-trip through the DB or JSON artifacts —
    serializing it raises "Object of type BlameIndex is not JSON serializable".
    Call this once the health phase has run, before the metadata reaches
    ``PipelineResult`` / persistence / artifact writers.

    Mutates the dicts in place; callers that also hold a ``git_meta_map`` built
    from the same dict objects see them cleaned too.
    """
    for meta in git_metadata_list:
        for key in _TRANSIENT_KEYS:
            meta.pop(key, None)


def label_co_change_structure(graph_builder: Any, git_meta_map: dict[str, dict]) -> int:
    """Stamp each persisted co-change record with what the graph says about it.

    The column holds JSON, so the records are decoded, labelled, and written
    back; labelling the decoded copies alone would be discarded on persist.
    Returns the number of pairs left unexplained.
    """
    decoded = {}
    for file_path, meta in git_meta_map.items():
        partners = parse_partners(meta.get("co_change_partners_json"))
        if partners:
            decoded[file_path] = [p.record for p in partners]
    if not decoded:
        return 0
    unexplained = graph_builder.label_co_change_structure(decoded)
    for file_path, records in decoded.items():
        git_meta_map[file_path]["co_change_partners_json"] = json.dumps(records)
    return unexplained


async def _run_git_indexing(
    repo_path: Path,
    *,
    commit_depth: int,
    follow_renames: bool,
    tier: GitIndexTier = GitIndexTier.FULL,
    exclude_patterns: list[str] | None = None,
    issue_links: tuple[Any, ...] = (),
    progress: ProgressCallback | None,
) -> tuple[Any | None, list[dict], dict[str, dict]]:
    """Run git history indexing.

    *issue_links* are the ``FetchedIssueLinks`` a host fetched before the
    index existed; their bug and incident links count as fixes in this walk.

    Returns (git_summary, git_metadata_list, git_meta_map).
    """
    # Announced before the repo-wide commit walk, which runs before the file
    # count is known and can take minutes on a long history; ``_on_start``
    # re-announces with the total.
    if progress:
        progress.on_phase_start("git", None)
    try:
        from repowise.core.ingestion.git_indexer import GitIndexer
        from repowise.core.issues.sync import fetched_tracker_fixes, stored_tracker_fixes

        git_indexer = GitIndexer(
            repo_path,
            commit_limit=commit_depth,
            follow_renames=follow_renames,
            tier=tier,
            exclude_patterns=exclude_patterns,
            # The indexing pass proper, and the one that knows the repo's
            # excludes, so this is where a git episode may be recorded.
            record_episodes=True,
            # Linked bug issues a re-index of an existing store already holds,
            # and those the host fetched for this run.
            tracker_fixes=fetched_tracker_fixes(issue_links, await stored_tracker_fixes(repo_path)),
        )

        started = False

        def _on_start(total: int) -> None:
            nonlocal started
            started = True
            if progress:
                progress.on_phase_start("git", total)

        def _on_file_done() -> None:
            if progress:
                progress.on_item_done("git")

        def _on_co_change_start(total: int) -> None:
            if progress:
                progress.on_phase_start("co_change", total)

        def _on_commit_done() -> None:
            if progress:
                progress.on_item_done("co_change")

        def _on_co_change_done() -> None:
            # Stop the co_change timer the moment accumulation finishes;
            # otherwise the recorded duration also includes the parallel
            # per-file git walk that keeps running afterwards (audit #29).
            _phase_done(progress, "co_change")

        def _on_warning(text: str) -> None:
            emit_warning(progress, text)

        git_summary, git_metadata_list = await git_indexer.index_repo(
            "",
            on_start=_on_start,
            on_file_done=_on_file_done,
            on_co_change_start=_on_co_change_start,
            on_commit_done=_on_commit_done,
            on_co_change_done=_on_co_change_done,
            on_warning=_on_warning,
            timings=getattr(progress, "table", None),
            progress=progress,
        )
        git_meta_map = {m["file_path"]: m for m in git_metadata_list}
        # No repository or no tracked files: the early row closes without a
        # done line claiming history was indexed. The done report still runs
        # for the phase's timing and hooks.
        if not started:
            emit_phase_failed(progress, "git")
        _phase_done(progress, "git")
        # co_change phase already closed inside the done-callback above;
        # call again only as a safety-net in case the callback was never
        # invoked (e.g. co-change skipped early). PhaseTimingRecorder
        # ignores done-without-start so this is a no-op in the happy path.
        _phase_done(progress, "co_change")
        return git_summary, git_metadata_list, git_meta_map
    except Exception as exc:
        if progress:
            progress.on_message("warning", f"Git indexing skipped: {exc}")
        emit_phase_failed(progress, "git")
        _phase_done(progress, "git")
        _phase_done(progress, "co_change")
        return None, [], {}
