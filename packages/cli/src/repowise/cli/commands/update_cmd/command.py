"""``repowise update`` — incremental wiki regeneration for changed files.

This module holds the Click command + single-repo orchestration. The standalone
helpers it relies on live in sibling modules: mode resolution (:mod:`.mode`),
core delegators (:mod:`.incremental`), persistence + re-score
(:mod:`.persistence`), the workspace flow (:mod:`.workspace`), and report
rendering (:mod:`.reporting`).
"""

from __future__ import annotations

import contextlib
import functools
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

import click
import structlog

from repowise.cli._helpers.paths import STATE_FILENAME, refuse_user_config_root
from repowise.cli._setup import configure_cli_logging
from repowise.cli._stdio import stdin_is_console
from repowise.cli.commands._index_outcome import (
    record_index_outcome,
    refresh_read_snapshots,
    refresh_repo_contracts,
    refresh_stale_tables,
)
from repowise.cli.errors import failed_exit, reasoned_error
from repowise.cli.exit_codes import EXIT_DEGRADED, IntendedExit
from repowise.cli.helpers import (
    adopt_moved_repo_best_effort,
    clear_update_queued,
    console,
    consume_update_pending,
    ensure_repowise_dir,
    find_workspace_root,
    get_head_commit,
    get_repowise_dir,
    load_config,
    load_state,
    release_own_workspace_lock,
    release_update_lock,
    resolve_command_target,
    resolve_provider_or_prompt,
    resolve_reasoning,
    rotate_update_log_if_needed,
    run_async,
    save_state,
    silence_logs_for_machine_output_until_close,
    try_acquire_update_lock,
    try_acquire_update_locks,
    warn,
    write_update_pending,
)
from repowise.cli.ui.mode_names import scope_line
from repowise.core.analysis.health import health_analyzer_changed
from repowise.core.analysis.health.rescore_due import coverage_unread
from repowise.core.cache_seal import sweep_orphan_temps
from repowise.core.damaged_index import damaged_index
from repowise.core.docs_mode import docs_mode_state_fields, resolve_docs_mode
from repowise.core.gc_pause import full_gc_spaced
from repowise.core.ingestion.content_baseline import syncs_by_content
from repowise.core.ingestion.extractor_claims import (
    EXTRACTOR_CLAIMS_KEY,
    ClaimChanges,
    stamp_extractor_claims,
)
from repowise.core.ingestion.git_indexer import (
    GIT_HISTORY_BACKFILL_REWALK,
    GIT_HISTORY_FOLDER_REWALK,
    GIT_HISTORY_ISSUE_LINKS_REWALK,
    GIT_HISTORY_VERSION_KEY,
    git_history_stale,
)
from repowise.core.ingestion.language_set import (
    SUPPORTED_EXTENSIONS_KEY,
    stamp_supported_extensions,
)
from repowise.core.pipeline import PhaseTimings, stamp_timings, timed
from repowise.core.pipeline.held_files import tree_of_build
from repowise.core.pipeline.incremental.graph import persisted_paths
from repowise.core.pipeline.incremental.prune import (
    PRUNE_HOLD_MESSAGE,
    PRUNE_REFUSED_AT,
    PruneHoldError,
    clear_prune_refusal,
    standing_hold,
)
from repowise.core.pipeline.incremental.rescore import LeftOutPass
from repowise.core.pipeline.index_ahead import (
    clear_index_ahead,
    read_index_ahead,
    record_index_ahead,
)
from repowise.core.pipeline.uncommitted_reads import (
    UNCOMMITTED_READS,
    redone_paths,
    store_reads,
    uncommitted_reads,
    undone_reads,
    with_undone,
)
from repowise.core.reasoning import REASONING_MODES
from repowise.core.redaction import redact_secrets
from repowise.core.settings.model import flag

from .config_changes import classify_config_changes, retain_stale_buckets
from .decision_passes import _run_decision_evolution as _run_decision_evolution
from .decision_passes import run_decision_passes
from .incremental import (
    _build_update_vector_store,
    _load_stored_file_signals,
    _load_stored_function_mod_p80,
    _load_stored_git_meta,
    _load_stored_performance_callers,
    _load_unanswered_doc_names,
    _rebuild_graph_and_git,
    _refresh_knowledge_graph,
    _replace_changed_model,
    _run_doc_drift_partial,
    _run_partial_analysis,
    _vector_refresh_required,
    _waits_for_another_model,
)
from .mode import _resolve_index_only_mode
from .options import DocsPass, UpdateOptions, UpdateRun, own_diffs, rework_pending
from .page_generation import generate_pages, render_stale_structure
from .persistence import (
    FILE_PAGE_FILL_KEY,
    _ladder_step,
    _persist_index_only_update,
    _repair_module_attribution,
    _run_full_health_rescore,
    _stamp_git_history,
    _stamp_scope,
    accept_landed_decisions,
    heal_commit_offsets,
    keep_decisions_current,
    parser_changed,
    prune_orphan_vectors,
    renderer_changed,
    rescan_security_if_changed,
    save_prune_hold,
    security_scanner_changed,
    stamp_file_page_scope,
    stamp_head_commit,
)
from .reporting import (
    JsonProgressEmitter,
    _render_update_report,
    render_changed_files,
    render_header,
    render_slower,
    show_full_completion,
    show_index_only_completion,
)
from .stale_targets import (
    can_regenerate_pages,
    load_actionable_stale_targets,
    structure_ids_to_render,
)
from .wiki_rebuild import record_wiki_rebuilt, resolve_wiki_rebuild
from .wiki_refresh import give_up_wiki_refresh, plan_wiki_refresh, record_wiki_refresh
from .workspace import _print_member_error, _workspace_update

if TYPE_CHECKING:
    from repowise.core.analysis.dead_code.mentions import Words
    from repowise.core.persistence.vector_store import EmbedOutcome
    from repowise.core.workspace.repo_contracts import WalkedTree
    from repowise.core.workspace.repo_index import StoredSymbols

    from .full_persist import IndexSave

log = structlog.get_logger(__name__)

#: ``state.json`` key: the commit whose run last planned pages with the full graph.
STALE_PAGES_PLANNED_KEY = "stale_pages_planned_commit"


def _fail_on_embed_failure(
    repo_path: Path,
    embedder: str | None,
    embed_failed_pages: int,
    emitter: Any,
    error_type: str | None = None,
) -> None:
    """Exit non-zero, and say semantic search is unavailable, after a failed embed.

    Called once the run's pages and state are saved: full-text search is
    fine, so only the search leg and the exit status change. A zero exit here
    let a scripted run, or the post-commit log, read a failed write as a
    healthy index.
    """
    from repowise.cli.providers import embed_failure_message, semantic_search_command
    from repowise.core.index_scope import stamp_index_scope

    message = embed_failure_message(embedder, embed_failed_pages)
    if message is None:
        return
    state = load_state(repo_path)
    stamp_index_scope(
        state,
        load_config(repo_path),
        search={
            "semantic": "unavailable",
            "next_command": semantic_search_command(repo_path, embedder),
        },
    )
    save_state(repo_path, state)
    if emitter is not None:
        emitter.error(message)
    if error_type:
        from repowise.cli.platform import telemetry

        # The class of what failed it (a timeout, a refused key), never its text.
        telemetry.add_command_outcome(embed_error_type=error_type)
    raise reasoned_error(message, reason="embed_failed")


def _settle_embeddings(run: UpdateRun, stats: dict[str, Any] | None = None) -> None:
    """Embed the pages earlier runs still owe, and exit non-zero when embedding failed.

    *stats* counts what this run's own pages lost. After a failure the owed
    pages wait for the next update: the provider would fail them too. With
    ``--defer-docs`` or without an embedder they wait as well, since that run
    embeds nothing.
    """
    from rich.markup import escape

    from .owed_vectors import embed_owed_pages, embedder_of_run

    stats = stats or {}
    repo_path = run.repo_path
    embedder = embedder_of_run(repo_path, run.cfg, index_only=run.index_only)
    failed, error_type = stats.get("embed_failed_pages") or 0, stats.get("embed_error_type")
    if not failed and not run.defer_docs and not stats.get("unembedded"):
        try:
            with timed(run.timings, "owed_vectors"):
                outcome = embed_owed_pages(repo_path, embedder)
        except Exception as exc:
            log.debug("owed_vectors_failed", error=redact_secrets(str(exc)))
            message = f"Pages an earlier run left out of semantic search were not embedded: {redact_secrets(str(exc))}"
            warn(escape(message))
            run.degraded.append(message)
            return
        # The refused pages of this run were already reported with its pages.
        reported = stats.get("embed_refused_pages") or 0
        if outcome is not None and (outcome.failed or len(outcome.refused_ids) > reported):
            for message in outcome.warnings():
                warn(escape(message))
                run.degraded.append(message)
        if outcome is not None and outcome.failed:
            failed, error_type = len(outcome.failed), outcome.error_type
    _fail_on_embed_failure(repo_path, embedder, failed, run.emitter, error_type)


def _docs_provider_prompt_allowed(emitter: Any) -> bool:
    """Whether a docs run may block on an interactive provider prompt.

    Requires a real terminal on *both* ends: a terminal stdout (so the table
    renders) and a tty stdin (so the answer can actually be read). The stdin
    check is what keeps a background post-commit hook or CI run from hanging
    even when it inherits a ``FORCE_COLOR`` that makes ``console.is_terminal``
    report True. ``--progress json`` (emitter set) is always non-interactive.
    """
    # Not ``isatty()``: Windows answers true for ``< NUL``, how agents start it.
    return console.is_terminal and stdin_is_console() and emitter is None


def _record_update_outcome(
    *,
    index_only: bool,
    changed_count: int,
    provider: Any = None,
    generated_pages: list | None = None,
    docs_mode: str | None = None,
) -> None:
    """Attach an anonymous update-shape outcome to the ``command_run`` event.

    Changed-files bucket on top of the shared index shape.
    """
    # docs_mode carries the same three values as the state field of that
    # name; it was a bool until an index-only update started re-rendering
    # template pages, which that shape could not express. It comes from the
    # repo's persisted mode, not from this run's page count: a commit that
    # touched no source file re-renders nothing, and that is not the same
    # as the repo having no wiki.
    if docs_mode is None:
        docs_mode = "llm" if (not index_only and provider is not None) else "none"
    record_index_outcome(
        index_only=index_only,
        provider=provider,
        docs_mode=docs_mode,
        pages=generated_pages,
        buckets={"changed_files": changed_count},
    )


def _finish_outcome(
    repo_path: Any,
    agents_md: bool | None,
    degraded: list[str] | None = None,
    *,
    write: bool = True,
    timings: PhaseTimings | None = None,
    walked: WalkedTree | None = None,
    symbols: StoredSymbols | None = None,
) -> None:
    """Every update outcome ends here: the shared decision copies, the stored
    read views, then the editor files that quote them. ``write=False`` (a dry
    run) skips the first two. *walked* is the files the run's rebuild
    read and *symbols* the stored ones its route table read."""
    if write:
        with timed(timings, "orphan_vectors"):
            prune_orphan_vectors(repo_path)
        with timed(timings, "decisions_shared"):
            keep_decisions_current(repo_path)
        with timed(timings, "read_snapshots"):
            refresh_read_snapshots(repo_path, walked)
        with timed(timings, "routes"):
            refresh_stale_tables(repo_path)
        with timed(timings, "contracts"):
            refresh_repo_contracts(repo_path, walked, symbols)
    with timed(timings, "editor_files"):
        _refresh_editor_stamp(repo_path, agents_md, degraded)


def _record_timings(repo_path: Any, timings: PhaseTimings) -> None:
    """Store the run's final timings beside a state the persist already wrote.

    ``state.json`` keeps its write time: readers take a working-tree file edited
    after it as one the index has not seen, and the closing steps index nothing.
    The update is done by now, so a failed write costs only the timings.
    """
    path = get_repowise_dir(repo_path) / STATE_FILENAME
    try:
        written = path.stat()
        state = load_state(repo_path)
        stamp_timings(
            state,
            timings.totals,
            timings.cpu_totals,
            pages_rendered=state.get("pages_rendered"),
        )
        save_state(repo_path, state)
        os.utime(path, ns=(written.st_atime_ns, written.st_mtime_ns))
    except OSError as exc:
        log.debug("update.timings_not_stored", error=str(exc))


def _refresh_editor_stamp(
    repo_path: Any, agents_md: bool | None, degraded: list[str] | None = None
) -> None:
    """Refresh managed editor files (CLAUDE.md / AGENTS.md), best-effort.

    Runs on every update outcome — including the "already up to date" and
    "no changed files" fast paths, matching the workspace flow — so the block
    always reflects the latest successful sync check instead of freezing at the
    last content-changing run.
    """
    try:
        from repowise.cli.editor_integrations.defaults import get_default_project_file_overrides
        from repowise.cli.editor_setup import EditorSetupOptions, refresh_editor_project_files

        options = None
        if agents_md is not None:
            options = EditorSetupOptions(
                project_file_overrides=get_default_project_file_overrides(agents_md=agents_md),
            )
        refresh_editor_project_files(console, repo_path, options=options)
    except Exception as exc:
        # Editor project-file refresh must never fail the update command,
        # but a stale CLAUDE.md stamp is worth an honest mention.
        if degraded is not None:
            degraded.append(f"Editor file refresh: {exc}")
    # This run may have stored coverage (or the flag changed): keep the hook in step.
    from repowise.cli.commands.augment_cmd.coverage_reingest import sync_repo_hook

    sync_repo_hook(repo_path, console)


def _surface_release_news(*, written_by: str | None) -> None:
    """Show a post-upgrade "what's new" panel and a cached PyPI advisory.

    Best-effort and interactive-only (the caller gates on a terminal). The
    what's-new panel appears only when the store was written by an older repowise
    than the one running now.
    """
    from repowise.cli import __version__
    from repowise.cli.update_check import get_cli_update_check_cached
    from repowise.cli.whats_new import (
        load_changelog_entries,
        render_update_advisory,
        render_upgrade_summary,
    )

    if written_by and written_by != __version__:
        render_upgrade_summary(
            console,
            load_changelog_entries(),
            since_version=written_by,
            up_to_version=__version__,
        )
    render_update_advisory(console, get_cli_update_check_cached())


def _surface_reindex_recommendation(repo_path, verdict, *, emitter: Any, dry_run: bool) -> None:
    """Show the once-per-store reindex recommendation for *verdict*, if any.

    Read-only except for the shown-notice ledger, so it is safe to call on the
    no-op ("already up to date") path as well as the main assessment path. It
    never runs the verdict's auto actions — those stay behind the single-flight
    lock in the main path. Interactive-terminal only, so a background post-commit
    update never burns the one-shot into a log the user never reads; `doctor`
    reports the recommendation on demand regardless.
    """
    from repowise.cli.upgrade import (
        record_reindex_notice_shown,
        reindex_notice_already_shown,
    )

    if not (verdict.reindex_recommended and verdict.reindex_command):
        return
    if not (console.is_terminal and emitter is None):
        return
    if reindex_notice_already_shown(repo_path, verdict):
        return
    console.print(f"[yellow]Reindex recommended:[/yellow] {verdict.reindex_command}")
    if verdict.user_notice:
        console.print(f"[dim]{verdict.user_notice}[/dim]")
    if not dry_run:
        record_reindex_notice_shown(repo_path, verdict)


@click.command("update")
@click.argument("path", required=False, default=None)
@click.option("--provider", "provider_name", default=None, help="LLM provider name.")
@click.option("--model", default=None, help="Model identifier override.")
@click.option("--since", default=None, help="Base git ref to diff from (overrides state).")
@click.option("--concurrency", type=int, default=10, help="Max concurrent LLM calls.")
@click.option(
    "--reasoning",
    type=click.Choice(REASONING_MODES),
    default=None,
    help=(
        "Reasoning mode for supported providers: auto, off/none, minimal, "
        "low, medium, high, xhigh, or max."
    ),
)
@click.option(
    "--cascade-budget",
    type=int,
    default=None,
    help="Max pages to regenerate (auto-scaled if unset).",
)
@click.option(
    "--dry-run", is_flag=True, default=False, help="Show affected pages without regenerating."
)
@click.option(
    "--workspace",
    "-w",
    is_flag=True,
    default=False,
    help="Force workspace mode (update all stale repos in the workspace).",
)
@click.option(
    "--no-workspace",
    is_flag=True,
    default=False,
    help="Force single-repo mode even when invoked from a workspace.",
)
@click.option(
    "--repo",
    "repo_alias",
    default=None,
    help="Update only this repo alias within the workspace (implies --workspace).",
)
@click.option(
    "--index-only",
    is_flag=True,
    default=False,
    help=(
        "Skip LLM page regeneration. Re-parses files, rebuilds the dependency "
        "graph, and refreshes git/dead-code artifacts only. Useful for tight "
        "iteration on extractors / resolvers without spending tokens."
    ),
)
@click.option(
    "--refresh-git",
    is_flag=True,
    default=False,
    help=(
        "Re-read Git history within the current index scope, even at an unchanged HEAD. "
        "Requires --index-only --defer-docs."
    ),
)
@click.option(
    "--defer-docs",
    is_flag=True,
    default=False,
    help="With --index-only, persist facts and mark docs stale without rendering or embedding.",
)
@click.option(
    "--working-tree",
    "include_working_tree",
    is_flag=True,
    default=False,
    help=(
        "Also index uncommitted work (staged, unstaged and untracked files) on "
        "top of the commits since the last sync. In a workspace, a repo with "
        "uncommitted changes counts as stale and is updated the same way."
    ),
)
@click.option(
    "--docs/--no-docs",
    "docs_flag",
    default=None,
    help=(
        "Override the persisted init mode for this run. --no-docs is "
        "equivalent to --index-only; --docs forces LLM page regeneration "
        "even when the repo was indexed without docs. Without either flag, "
        "the value of `docs_mode` from .repowise/state.json is used "
        "(set during `repowise init`)."
    ),
)
@click.option(
    "--yes",
    "-y",
    "yes",
    is_flag=True,
    default=False,
    help="Skip the cost confirmation on `--full`.",
)
@click.option(
    "--full",
    "full",
    is_flag=True,
    default=False,
    help=(
        "Leave nothing stale. On a full index: bring the new commits in with no "
        "cascade cap, refresh every structural page, and have the model rewrite "
        "every stale page it wrote, after one cost preview. On an Index only "
        "(`--mode fast`) repo or one documented from code: backfill the full git "
        "history and build the documentation; with no model configured it is "
        "built from code (no model calls, no spend). One repo at a time (in a "
        "workspace, pass --repo <alias>)."
    ),
)
@click.option(
    "--no-cost-tracking",
    is_flag=True,
    default=False,
    help=(
        "Skip DB-backed LLM cost tracking for this run. Avoids opening a second "
        "engine on wiki.db, so cost writes can never contend with the "
        "generation writer. The live cost readout still works; only historical "
        "`repowise costs` rows are skipped. Also settable via the "
        "REPOWISE_NO_COST_TRACKING env var."
    ),
)
@click.option(
    "--agents/--no-agents",
    "agents_md",
    default=None,
    help="Write AGENTS.md after update (default: refresh an existing one only).",
)
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    default=False,
    help=(
        "Show the full changed-file list and per-phase internals (adaptive "
        "cascade budget, decision-marker/evolution counts, best-effort skip "
        "warnings, and the detailed generation report), plus debug logs. "
        "Without it, debug/info logging is suppressed so the progress bar is "
        "the only output."
    ),
)
@click.option(
    "--progress",
    type=click.Choice(["rich", "json"]),
    default="rich",
    help=(
        "Progress output. 'rich' (default) shows the interactive owl-spinner "
        "progress bar. 'json' silences it and prints one newline-delimited "
        "JSON event per line to stdout instead, for driving this from "
        "another process."
    ),
)
def update_command(
    path: str | None,
    provider_name: str | None,
    model: str | None,
    since: str | None,
    reasoning: str | None,
    cascade_budget: int | None,
    dry_run: bool,
    workspace: bool,
    no_workspace: bool,
    repo_alias: str | None,
    index_only: bool = False,
    docs_flag: bool | None = None,
    full: bool = False,
    yes: bool = False,
    agents_md: bool | None = None,
    concurrency: int = 10,
    no_cost_tracking: bool = False,
    verbose: bool = False,
    progress: str = "rich",
    include_working_tree: bool = False,
    defer_docs: bool = False,
    refresh_git: bool = False,
) -> None:
    """Incrementally update the index and pages for files changed since the last sync.

    Auto-detects workspace mode when invoked from a workspace root or when a
    workspace exists upstream of the working directory. Use --no-workspace to
    force single-repo mode and --workspace to force workspace mode.
    """
    options: dict[str, Any] = dict(
        full=full,
        provider_name=provider_name,
        model=model,
        reasoning=reasoning,
        cascade_budget=cascade_budget,
        index_only=index_only,
        docs_flag=docs_flag,
        yes=yes,
        agents_md=agents_md,
        concurrency=concurrency,
        no_cost_tracking=no_cost_tracking,
        verbose=verbose,
        include_working_tree=include_working_tree,
        defer_docs=defer_docs,
    )
    started = time.time()
    # Before the run: it can index a repo, which changes what no path resolves to.
    target = None
    with contextlib.suppress(click.ClickException):  # run_update reports it
        target = resolve_command_target(
            path=path,
            workspace_flag=workspace,
            no_workspace_flag=no_workspace,
            repo_alias=repo_alias,
        )
    outcomes = [
        run_update(
            path=path,
            since=since,
            dry_run=dry_run,
            workspace=workspace,
            no_workspace=no_workspace,
            repo_alias=repo_alias,
            progress=progress,
            refresh_git=refresh_git,
            **options,
        )
    ]
    updated = not dry_run and outcomes[0] not in (UpdateOutcome.DEFERRED, UpdateOutcome.DRY_RUN)
    if target is not None and updated:
        from repowise.core.workspace.update import member_error

        from .pending import member_alias, update_pending_commits

        def update_again(repo_path: Path, covered: bool) -> None:
            # Under JSON the first run sent the one ``done`` event and left the
            # console on stderr, where debug logs do not go.
            given = dict(options)
            if not covered:  # its own settings, but no pages this run was told not to write
                no_docs = False if docs_flag is False else None
                given = dict(concurrency=concurrency, index_only=index_only, docs_flag=no_docs)
            given["verbose"] = verbose and progress != "json"
            where: dict[str, Any] = dict(path=str(repo_path), no_workspace=True)
            alias = member_alias(target, repo_path)
            if alias is not None:  # a workspace update refreshes the links between repos too
                where = dict(path=str(target.ws_root), workspace=True, repo_alias=alias)
            try:
                outcomes.append(run_update(**where, **given))
            except Exception as exc:
                if repo_path == target.repo_path:
                    raise
                outcomes.append(UpdateOutcome.MEMBERS_FAILED)
                _print_member_error(repo_path.name, member_error(exc))

        update_pending_commits(target, started, update_again)
    if UpdateOutcome.PRUNE_REFUSED in outcomes:
        raise failed_exit("prune_held")
    if UpdateOutcome.MEMBERS_FAILED in outcomes:
        raise IntendedExit(EXIT_DEGRADED, "degraded")


class UpdateOutcome(StrEnum):
    """What a single-repo :func:`run_update` actually did.

    The workspace docs loop used to count every non-raising ``run_update``
    return as a regeneration, so a run that bailed on the single-flight lock
    (another update already in flight) still printed "N with docs
    regenerated". Returning the real outcome lets the caller report honestly.
    """

    REGENERATED = "regenerated"  # pages/index actually rewritten
    DEFERRED = "deferred"  # another update held the single-flight lock; queued
    NOOP = "noop"  # already current / no relevant changes to regenerate
    DRY_RUN = "dry_run"  # dry run, nothing written
    PRUNE_REFUSED = "prune_refused"  # writes ran, but the sync pointers did not advance
    MEMBERS_FAILED = "members_failed"  # workspace: some repos failed, the others are done


def _render_full_upgrade_dry_run(
    repo_path: Path,
    *,
    provider_name: str | None,
    model: str | None,
) -> None:
    """Describe a full upgrade without resolving providers or touching the store."""
    state = load_state(repo_path)
    config = load_config(repo_path)
    from repowise.core.index_scope import resolve_index_scope

    scope = resolve_index_scope(state, config)

    from repowise.core.providers.llm.resolve import resolve_llm

    # The names the run would resolve, not the ones the last index ran on: a
    # repo that names no provider follows the default, which may have changed.
    planned = resolve_llm(repo_path, provider=provider_name, model=model, autodetect=False)
    planned_provider = planned.provider or "auto-detect"
    planned_model = planned.model or "provider default"
    current_git_tier = scope["git_tier"].upper()
    recorded_pages = state.get("total_pages")
    page_label = f"{recorded_pages:,}" if isinstance(recorded_pages, int) else "unknown"

    console.print("[yellow]Dry run: full upgrade plan:[/yellow]")
    console.print(f"  Provider: [cyan]{planned_provider}[/cyan] / [cyan]{planned_model}[/cyan]")
    console.print(f"  Git tier: [cyan]{current_git_tier}[/cyan] -> [cyan]FULL[/cyan]")
    console.print(f"  Pages currently recorded: [cyan]{page_label}[/cyan]")
    console.print(f"  Persisted scope: [cyan]{scope_line(scope)}[/cyan]")
    console.print(
        "  Documentation for the whole repository: written by the model after a cost "
        "preview, or built from code when no model is configured. Completed stages "
        "are resumable. No changes made."
    )
    console.print("  With --yes or no terminal, a key that is only found is not used.")


def _renderer_inputs(repo_path):
    """The (language, style fingerprint, style template dir) a file page uses.

    Read from the persisted config so the fingerprint computed at the "up to
    date" gate matches the one the pages actually store. A wrong triple here
    would make every page look stale on every run (or none ever), so all three
    come from the same place generation reads them. The template dir is a
    custom style's own ``templates/`` (``None`` for a built-in style), tried
    ahead of the shipped template exactly as the generator's Jinja loader does.
    """
    from repowise.cli.helpers import load_config
    from repowise.core.generation.styles import resolve_style

    cfg = load_config(repo_path)
    style = resolve_style(cfg.get("wiki_style", "comprehensive"), repo_path=repo_path)
    return cfg.get("language", "en"), style.fingerprint, style.template_dir


def _head_commit_ts(repo_path) -> float | None:
    """Committer timestamp of the repo's HEAD, or None when git is unavailable.

    Lives in ``cli.helpers`` so ``init`` stamps the re-score gate in the units
    this path reads back. Kept as a thin module-level name because this module
    is where the gate is evaluated, and a caller reading ``_head_commit_ts``
    here should not have to know it resolves elsewhere.
    """
    from repowise.cli.helpers import head_commit_ts

    return head_commit_ts(repo_path)


def _current_renderer_fingerprint(repo_path) -> str:
    """This release's fingerprint for the structural renderers, or '' on failure.

    Covers every template with no model path behind it, because this value is
    what decides whether a repository with no new commits is "already up to
    date". Fingerprinting only the file page meant a release that improved the
    spotlight template alone returned before doing anything, and the change
    never reached an existing wiki.

    Cheap: reads the templates and a few constants, no parse. An empty result
    disables the renderer-staleness gate for this run rather than risking a
    spurious full re-render, which is the safe direction.
    """
    try:
        from repowise.core.generation.page_generator.structural import (
            FILE_PAGE_TEMPLATE,
            SYMBOL_SPOTLIGHT_TEMPLATE,
            structural_fingerprint,
        )

        language, style_fp, template_dir = _renderer_inputs(repo_path)
        return ":".join(
            structural_fingerprint(
                template,
                language=language,
                style_fingerprint=style_fp,
                template_dir=template_dir,
            )
            for template in (FILE_PAGE_TEMPLATE, SYMBOL_SPOTLIGHT_TEMPLATE)
        )
    except Exception as exc:
        log.debug("update.renderer_fingerprint_failed", error=str(exc))
        return ""


def _stale_renderer_paths(repo_path, parsed_files) -> list[str]:
    """File paths whose stored pages predate the current structural renderers.

    File pages only: each run compares every spotlight's own key where it
    renders them.

    Never raises: a failure here means the run behaves exactly as it did
    before the fingerprint existed, which is the safe direction. The style and
    language have to match what generation will actually use, or every page
    would look stale on every run.
    """
    try:
        from repowise.core.generation.page_generator.structural import stale_file_page_paths

        from .deterministic import load_file_page_render_keys

        language, style_fp, template_dir = _renderer_inputs(repo_path)
        stored_pages = load_file_page_render_keys(repo_path)
        if not stored_pages:
            return []
        return stale_file_page_paths(
            stored_pages,
            parsed_files,
            language=language,
            style_fingerprint=style_fp,
            template_dir=template_dir,
        )
    except Exception as exc:
        log.debug("update.stale_renderer_check_failed", error=str(exc))
        return []


def _start_run(opts: UpdateOptions) -> UpdateRun:
    """Start the run clock and pick the progress output (rich or JSON events)."""
    # ``run`` is the denominator of every stage row; stages nest and overlap.
    run = UpdateRun(start=time.monotonic(), timings=PhaseTimings(), defer_docs=opts.defer_docs)
    run.dry_run = opts.dry_run
    run.timings.start("run")

    if opts.progress == "json":
        # stdout carries only JSON events; the shared console moves to stderr
        # until the click context closes.
        silence_logs_for_machine_output_until_close()
        console.file = sys.stderr
        # None, not a captured file: the console then follows sys.stdout again.
        click.get_current_context().call_on_close(lambda: setattr(console, "file", None))
        run.emitter = JsonProgressEmitter()
        run.emitter.start(repo=str(opts.path or "."), since=opts.since)
    else:
        # Quiet library logs so they do not interleave with the progress bar.
        configure_cli_logging(verbose=opts.verbose)
    return run


def _emit_done(
    run: UpdateRun,
    outcome: UpdateOutcome,
    *,
    pages_generated: int = 0,
    cost_usd: float = 0.0,
    duration_s: float | None = None,
    degraded: list[str] | None = None,
) -> UpdateOutcome:
    """Send the JSON ``done`` event (when one is wanted) and hand back *outcome*."""
    if run.emitter is not None:
        extra: dict[str, Any] = {} if degraded is None else {"degraded": degraded}
        if run.defer_docs:
            from repowise.cli.commands._page_freshness import stale_page_count

            extra.update(docs_deferred=True, stale_pages=run_async(stale_page_count(run.repo_path)))
        run.emitter.done(
            ok=outcome not in (UpdateOutcome.PRUNE_REFUSED, UpdateOutcome.MEMBERS_FAILED),
            pages_generated=pages_generated,
            cost_usd=cost_usd,
            duration_s=time.monotonic() - run.start if duration_s is None else duration_s,
            **extra,
            outcome=outcome.value,
        )
    return outcome


@contextlib.contextmanager
def _errors_reported(run: UpdateRun):
    """Report an escaping error as a JSON ``error`` event, then re-raise it."""
    try:
        yield
    except PruneHoldError:
        raise  # The owning update reports this only after saving the hold.
    except Exception as exc:
        if run.emitter is not None:
            run.emitter.error(" ".join(damaged_index(exc) or (str(exc),)))
        raise


def _stage(run: UpdateRun, name: str) -> None:
    if run.emitter is not None:
        run.emitter.stage(name)


def _resolve_target(opts: UpdateOptions):
    """Resolve the target up front (single repo or workspace) and announce it."""
    target = resolve_command_target(
        path=opts.path,
        workspace_flag=opts.workspace,
        no_workspace_flag=opts.no_workspace,
        repo_alias=opts.repo_alias,
    )
    target.notice(console, command="update")
    return target


def _validate_update_options(opts: UpdateOptions) -> None:
    if opts.refresh_git and opts.full:
        raise reasoned_error(
            "--refresh-git keeps the current index scope; use --full separately to upgrade it.",
            reason="refresh_git_conflicts_with_full",
        )
    if opts.refresh_git and not (opts.index_only and opts.defer_docs):
        raise reasoned_error(
            "--refresh-git requires --index-only --defer-docs.",
            reason="refresh_git_needs_deferred_index",
        )
    if opts.defer_docs and (
        not (opts.index_only or opts.docs_flag is False) or opts.docs_flag is True or opts.full
    ):
        raise reasoned_error(
            "--defer-docs requires --index-only or --no-docs, without --docs or --full.",
            reason="defer_docs_needs_index_only",
        )


def _update_workspace_target(opts: UpdateOptions, run: UpdateRun, target) -> UpdateOutcome:
    if opts.refresh_git:
        raise reasoned_error(
            "--refresh-git supports one repo at a time. Pass its path and --no-workspace.",
            reason="refresh_git_needs_one_repo",
        )
    if opts.defer_docs:
        raise reasoned_error(
            "--defer-docs supports one repo at a time. Pass its path and --no-workspace.",
            reason="defer_docs_needs_one_repo",
        )
    if opts.full and opts.repo_alias:
        entry = target.ws_config.get_repo(opts.repo_alias)
        run.repo_path = (target.ws_root / entry.path).resolve()
        outcome = _full_upgrade(opts, run)
        if outcome == UpdateOutcome.REGENERATED and not opts.dry_run:
            _sync_workspace_entry(run.repo_path)
        return outcome
    if opts.full:
        raise reasoned_error(
            "--full upgrades one repo at a time. Run it inside that repo, or pass --repo <alias>.",
            reason="full_needs_one_repo",
        )
    with _errors_reported(run):
        outcome = _workspace_update(
            target,
            dry_run=opts.dry_run,
            agents_md=opts.agents_md,
            verbose=opts.verbose,
            docs_flag=opts.docs_flag,
            index_only=opts.index_only,
            since=opts.since,
            provider_name=opts.provider_name,
            model=opts.model,
            reasoning=opts.reasoning,
            cascade_budget=opts.cascade_budget,
            concurrency=opts.concurrency,
            no_cost_tracking=opts.no_cost_tracking,
            progress=opts.progress,
            include_working_tree=opts.include_working_tree,
        )
    return _emit_done(run, outcome)


def _full_upgrade(opts: UpdateOptions, run: UpdateRun) -> UpdateOutcome:
    """``--full``: catch a full index up, or upgrade a lesser one from the persisted graph."""
    from repowise.cli.commands.upgrade_flow import unused_model_note, written_by_a_model_error
    from repowise.core.ingestion.file_records import drop_records

    from .catch_up import bring_commits_in, catch_up, is_full_index

    if not opts.dry_run:
        drop_records(run.repo_path / ".repowise")
    if is_full_index(run.repo_path):
        note = unused_model_note(opts.provider_name, opts.model, run.repo_path, yes=opts.yes)
        if note is not None and not opts.dry_run:
            with _errors_reported(run):
                raise written_by_a_model_error(note)
        if note is not None:
            console.print(note, soft_wrap=True)
        return catch_up(opts, run.repo_path)
    if opts.dry_run:
        run.state = load_state(run.repo_path)
        if not run.state:
            _raise_no_sync_base(run)
        _render_full_upgrade_dry_run(
            run.repo_path,
            provider_name=opts.provider_name,
            model=opts.model,
        )
        return _emit_done(run, UpdateOutcome.DRY_RUN)
    if PRUNE_REFUSED_AT in load_state(run.repo_path):
        console.print(f"[yellow]{PRUNE_HOLD_MESSAGE}[/yellow]")
        return _emit_done(run, UpdateOutcome.PRUNE_REFUSED)

    from repowise.cli.commands.upgrade_flow import upgrade_to_full

    with _errors_reported(run):
        outcome = bring_commits_in(opts, run.repo_path)
        if outcome in (UpdateOutcome.DEFERRED, UpdateOutcome.PRUNE_REFUSED):
            return _emit_done(run, outcome)
        _stage(run, "full_upgrade")
        upgrade_to_full(
            run.repo_path,
            provider_name=opts.provider_name,
            model=opts.model,
            reasoning=opts.reasoning,
            concurrency=opts.concurrency,
            yes=opts.yes,
        )
        refresh_read_snapshots(run.repo_path)
        refresh_repo_contracts(run.repo_path)
    return _emit_done(run, UpdateOutcome.REGENERATED)


def _prepare_repo(repo_path: Path, *, dry_run: bool = False, creates: bool = True) -> bool:
    """Seed an unindexed worktree, create ``.repowise/``, inherit workspace verdicts.

    ``creates=False`` leaves a repository without a ``.repowise/`` as it is: the
    run has nothing to update there, and an empty folder would read as an index.

    A dry run writes nothing. It only checks the seed, and returns True when an
    unindexed worktree would be seeded, so the caller can report that and stop.
    """
    # A fresh linked worktree seeds from its base checkout (best-effort).
    if not (repo_path / ".repowise" / "state.json").exists():
        from repowise.cli.worktree import (
            base_is_seedable,
            detect_worktree_base,
            seed_index_from_base,
        )

        wt_base = detect_worktree_base(repo_path)
        if wt_base is not None and base_is_seedable(wt_base):
            console.print(
                f"[dim]\\[worktree][/dim] Unindexed linked worktree of {wt_base}; "
                f"{'checking its index for a seed' if dry_run else 'seeding its index'}."
            )
            seeded = seed_index_from_base(
                root=repo_path,
                repo_paths=[repo_path],
                seed_base=wt_base,
                require_ancestor=False,
                dry_run=dry_run,
            )
            if dry_run:
                return seeded
    if dry_run or not (creates or get_repowise_dir(repo_path).exists()):
        return False

    ensure_repowise_dir(repo_path)

    # A workspace member inherits the workspace's distill verdict (best-effort).
    from repowise.cli.commands.workspace_cmd import inherit_workspace_distill_verdict

    inherit_workspace_distill_verdict(repo_path)
    return False


def _load_sync_base(opts: UpdateOptions, run: UpdateRun) -> None:
    """Load state and settle the mode, the base ref and HEAD for this run."""
    repo_path = run.repo_path
    # The post-commit hook appends to .update.log on every run; cap it here.
    rotate_update_log_if_needed(repo_path)

    # Saved API keys; existing env vars win.
    from repowise.cli.ui import load_dotenv

    load_dotenv(repo_path)
    run.state = state = load_state(repo_path)
    # One-time migration: drop informational notices saved into state["degraded"]
    # by pre-v0.56.0 init runs (#4224, #3272).
    from repowise.core.index_scope import clean_legacy_degraded_state

    clean_legacy_degraded_state(state)
    run.index_only = _resolve_index_only_mode(
        index_only=opts.index_only, docs_flag=opts.docs_flag, state=state
    )
    if not run.index_only and PRUNE_REFUSED_AT in state:
        _defer_docs_while_prune_held(run)
    from .lost_base import commit_lost, start_rebuild

    run.head = get_head_commit(repo_path)
    synced = state.get("last_sync_commit")
    lost = bool(opts.since is None and run.head and commit_lost(repo_path, synced))
    run.index_ahead = read_index_ahead(
        state, docs=not (run.index_only or opts.defer_docs or lost)
    )
    if lost:
        start_rebuild(run)
        return
    # ``or``, not a ``get`` default: ``last_docs_commit`` can be an explicit null.
    base_ref = opts.since or (
        synced if run.index_only else state.get("last_docs_commit") or synced
    )
    if synced and base_ref != synced and opts.since is None and commit_lost(repo_path, base_ref):
        # The index is fine; the wiki catches up from what its pages were written from.
        run.docs_base_lost = True
        base_ref = synced

    if base_ref is None and syncs_by_content(state):
        _load_content_baseline(run)
        return
    if base_ref is None:
        _raise_no_sync_base(run)
    run.base_ref = base_ref

    # Re-cover a range an earlier update failed to persist; --since wins. A docs update
    # with no new commit asks no model and re-reads nothing, so it leaves the marker.
    if opts.since is None and (run.index_only or run.head != run.base_ref):
        _widen_to_pending_repair(run)
    else:
        from repowise.core.pipeline.incremental.repair import unchecked_repair_marker

        # Another base re-covers none of the marker's range: keep it.
        run.unchecked_repair = unchecked_repair_marker(run.state, run.base_ref, None)

    _verify_sync_base(run)


def _defer_docs_while_prune_held(run: UpdateRun) -> None:
    """Run a held retry index-only: its commit is stamped only once all of it is published.

    A clean prune advances ``last_sync_commit`` and leaves ``last_docs_commit`` where it is,
    so the first update after the hold regenerates the pages for the range.
    """
    console.print(
        "[yellow]The deleted-file prune is unresolved, so this update re-checks the "
        "index only and writes no documentation. Pages for this range are "
        "regenerated on the first update after the prune clears.[/yellow]"
    )
    run.index_only = True


def _load_content_baseline(run: UpdateRun) -> None:
    """Diff file contents against the stored baseline instead of a commit range."""
    from repowise.core.ingestion.content_baseline import load_baseline

    baseline = load_baseline(run.repo_path)
    if baseline is None:
        message = (
            f"The index of {run.repo_path} was built without a git commit and has no "
            "content baseline to diff against. Run 'repowise init' there once to record one."
        )
        if run.emitter is not None:
            run.emitter.error(message)
        raise reasoned_error(message, reason="no_sync_base")
    run.base_ref = None
    run.content_baseline = baseline


def _verify_sync_base(run: UpdateRun) -> None:
    """Refuse a base ref that git cannot resolve before diffing."""
    from repowise.core.git_repo import Repo

    try:
        repo = Repo(run.repo_path, search_parent_directories=True)
    except Exception:
        return
    try:
        try:
            _ = repo.commit(run.base_ref).committed_date
        except Exception as exc:
            _raise_missing_sync_base(run, exc)
    finally:
        repo.close()


def _raise_missing_sync_base(run: UpdateRun, exc: Exception) -> None:
    message = (
        f"Sync base '{run.base_ref}' is not in the git history of {run.repo_path}. "
        "Pass a commit git has with --since, or run 'repowise update' without it."
    )
    if run.emitter is not None:
        run.emitter.error(message)
    raise reasoned_error(message, reason="missing_sync_base") from exc


def _raise_no_sync_base(run: UpdateRun) -> NoReturn:
    hint = ""
    upstream_ws = find_workspace_root(run.repo_path)
    if upstream_ws is not None:
        hint = (
            f"\nA workspace was detected at {upstream_ws}. "
            "Did you mean: repowise update --workspace?"
        )
    message = (
        f"No previous sync found for {run.repo_path}. "
        "Run 'repowise init' there first, or pass --since <ref>." + hint
    )
    if run.emitter is not None:
        run.emitter.error(message)
    # An empty state means the repo was never indexed; a state without a sync
    # commit means it was, but no sync completed.
    raise reasoned_error(message, reason="no_sync_base" if run.state else "no_index")


def _widen_to_pending_repair(run: UpdateRun) -> None:
    from repowise.core.pipeline.incremental.repair import (
        dropped_repair_line,
        resolve_repair_base,
        unchecked_repair_marker,
    )

    # A docs update keeps its base, which may be older or newer than the marker's commit.
    base = run.base_ref if run.index_only else run.head
    repaired_ref, give_up = resolve_repair_base(run.repo_path, run.state, base, run.head)
    run.unchecked_repair = unchecked_repair_marker(run.state, repaired_ref, give_up)
    if give_up is not None:
        if PRUNE_REFUSED_AT in run.state:
            return  # Keep the repair reasons; use the existing base for this retry.
        console.print(dropped_repair_line(give_up, run.repo_path), style="yellow", markup=False)
        # Dropped in memory only: every save_state past the lock builds on this dict.
        run.state.pop("pending_repair", None)
        run.repair_dropped = True
    # A marker at HEAD follows a reset: the diff from the synced commit is that range.
    elif repaired_ref not in (base, run.head):
        console.print(
            f"[dim]Re-covering commits an earlier update did not finish "
            f"persisting (from {repaired_ref[:8]}).[/dim]"
        )
        if run.index_only:
            run.base_ref = repaired_ref
        else:
            run.repair_from = repaired_ref


def _check_config_and_renderer(run: UpdateRun) -> None:
    """Compare the stored config and renderer fingerprints with the live ones."""
    repo_path = run.repo_path
    # The tolerant loader: a malformed file warns and falls back to defaults.
    run.cfg = load_config(repo_path)
    run.config = classify_config_changes(repo_path, run.state, run.cfg, run.index_ahead)

    # A renderer upgrade retires the "up to date" shortcut for one run so stale
    # structural pages re-render.
    run.prev_renderer_fp = run.state.get("renderer_fingerprint")
    run.curr_renderer_fp = _current_renderer_fingerprint(repo_path)
    run.renderer_changed = renderer_changed(
        run.prev_renderer_fp,
        run.curr_renderer_fp,
        resolve_docs_mode(run.state),
        index_only=run.index_only,
    )


def _collect_working_tree(opts: UpdateOptions, run: UpdateRun) -> None:
    """Uncommitted work, when asked for; read before the "up to date" gate."""
    from repowise.core.ingestion import ChangeDetector

    run.detector = detector = ChangeDetector(
        run.repo_path,
        exclude_patterns=run.cfg.get("exclude_patterns"),
        include_submodules=bool(run.state.get("include_submodules", False)),
        include_nested_repos=bool(run.state.get("include_nested_repos", False)),
    )
    if run.content_baseline is not None:
        _collect_content_changes(run)
    run.undone_reads = undone_reads(run.state, detector)
    if not opts.include_working_tree:
        return
    run.working_tree_diffs = detector.get_working_tree_changes()
    dirty_paths = {fd.path for fd in run.working_tree_diffs}
    # Paths the last working-tree run indexed that now match HEAD again.
    run.working_tree_diffs += detector.stale_working_tree_diffs(
        run.state.get("working_tree_paths") or [], dirty_paths
    )
    # On ``state`` so every later save_state, early exits included, persists it.
    run.state["working_tree_paths"] = sorted(dirty_paths)
    if run.working_tree_diffs:
        console.print(
            f"[dim]Uncommitted changes: [bold]{len(run.working_tree_diffs)}[/bold] file(s)[/dim]"
        )


def _collect_content_changes(run: UpdateRun) -> None:
    """Snapshot the walk now and diff it against the stored content baseline."""
    from repowise.core.ingestion.content_baseline import snapshot, snapshot_digest

    with timed(run.timings, "detect_changes"):
        run.content_snapshot = snapshot(
            run.repo_path,
            exclude_patterns=run.cfg.get("exclude_patterns"),
            include_submodules=bool(run.state.get("include_submodules", False)),
            include_nested_repos=bool(run.state.get("include_nested_repos", False)),
        )
        run.content_diffs = run.detector.get_content_changes(
            run.content_baseline or {}, run.content_snapshot
        )
    run.content_digest = snapshot_digest(run.content_snapshot)


def _repair_before_detection(opts: UpdateOptions, run: UpdateRun) -> None:
    """Repairs that must not wait for a new commit; skipped on a dry run."""
    if opts.dry_run:
        return
    _repair_module_attribution(run.repo_path)
    accept_landed_decisions(run.repo_path)
    # Opt-in edit capture binds pending agent edits before the git walk.
    with contextlib.suppress(Exception):
        from repowise.core.edit_capture.binder import bind_repo

        bind_repo(Path(run.repo_path))


def _assess_staleness(opts: UpdateOptions, run: UpdateRun) -> None:
    """Decide whether git, the analyzers or the store leave anything to do."""
    state = run.state
    run.analyzer_changed = health_analyzer_changed(state)
    _request_folder_rewalk(run)
    # Git rows written under older history rules force one full walk.
    run.history_stale = git_history_stale(state)
    run.refresh_git = opts.refresh_git
    run.claim_changes = _extractor_claim_changes(run)
    run.language_changes = _newly_covered_language_extensions(run)
    # Current but for a config edit: the run that would otherwise take the
    # config-only path, which a parser change must also keep off.
    current_but_config = bool(
        _at_sync_base(run)
        and PRUNE_REFUSED_AT not in state
        and (not run.renderer_changed or opts.defer_docs)
        and not run.wiki_rebuild
        and not run.working_tree_diffs
        and not run.analyzer_changed
        and not run.history_stale
        and not run.refresh_git
        and not run.claim_changes
        and not run.language_changes
    )
    run.git_is_current = current_but_config and not run.config.changed
    # A store read, so only asked when the run would otherwise exit or take the
    # config-only path.
    run.extraction_changed = current_but_config and parser_changed(run.repo_path)
    run.coverage_unread = current_but_config and coverage_unread(run.repo_path)
    if run.extraction_changed or run.coverage_unread:
        run.git_is_current = False
    _announce_rework(run)
    # Not in ``git_is_current``: every exit that skips the re-parse runs the rescan
    # itself, with a parse of its own.
    run.scanner_changed = security_scanner_changed(state)
    if run.scanner_changed:
        console.print(
            "[yellow]Security scanner changed since this index was scanned; " "rescanning.[/yellow]"
        )
    # Pages stale for reasons no commit explains; read only when git is current.
    if run.git_is_current:
        run.stale_pages_deferred = load_actionable_stale_targets(run, opts)
        _keep_planned_pages_stale(opts, run)
        run.fill_file_pages = _file_pages_to_fill(run, opts)


def _request_folder_rewalk(run: UpdateRun) -> None:
    from repowise.core.pipeline.incremental import request_folder_rewalk

    run_async(request_folder_rewalk(run.repo_path, run.state))


def _extractor_claim_changes(run: UpdateRun) -> ClaimChanges:
    """Extensions whose document extractor moved since the last index.

    A plugin installed, removed or upgraded leaves its files unchanged in git,
    so no commit range ever names them. The stamp compare is offline; only an
    index written before the stamp, with an extractor installed now, reads the
    store once to settle what it already holds.
    """
    from repowise.core.ingestion.extractor_claims import (
        extractor_claims_moved,
        resolve_claim_changes,
    )

    if not extractor_claims_moved(run.state):
        return ClaimChanges()
    return run_async(resolve_claim_changes(run.repo_path, run.state))


def _newly_covered_language_extensions(run: UpdateRun) -> frozenset[str]:
    """Source-code extensions newly supported since the last index.

    When a release adds language support (e.g. ``.vb``), those tracked files are
    unchanged in git so commit diffs skip them. Comparing the stamped extension
    set offline is O(1); only a missing or changed stamp inspects what the
    index owes.
    """
    from repowise.core.ingestion.language_set import (
        language_set_moved,
        resolve_newly_covered_extensions,
    )

    if not language_set_moved(run.state):
        return frozenset()
    resolved = run_async(
        resolve_newly_covered_extensions(
            run.repo_path,
            run.state,
            exclude_patterns=run.exclude_patterns or list(run.cfg.get("exclude_patterns") or []),
        )
    )
    if resolved is None:
        run.language_check_failed = True
        return frozenset()
    return resolved


def _at_sync_base(run: UpdateRun) -> bool:
    """HEAD is the synced commit, or with no commit the files match the baseline.

    A commit that appeared since a content-synced index is never current: the
    run must go on to record it as ``last_sync_commit``. Nor is an index that a
    stopped docs run left ahead: the files it holds may have gone back.
    """
    if run.index_ahead is not None or run.docs_base_lost or run.undone_reads:
        return False
    if run.content_baseline is not None:
        return run.head is None and not run.content_diffs
    return bool(run.head and run.head == run.base_ref)


def _keep_planned_pages_stale(opts: UpdateOptions, run: UpdateRun) -> None:
    """Stale pages a run at this commit left stale wait for the next commit.

    That run held the full graph and left them stale on purpose (the cascade
    budget). Healing them here would rebuild the whole index for a commit it
    already indexed, so an update with nothing new stays a no-op; the next
    update that brings a commit renders them. An uncapped run
    (``update --full``'s catch-up) renders them now.
    """
    from .catch_up import UNCAPPED_CASCADE

    if opts.cascade_budget == UNCAPPED_CASCADE:
        return
    if run.state.get(STALE_PAGES_PLANNED_KEY) != run.sync_point:
        return
    run.stale_pages_planned = len(run.stale_db_paths) + len(run.stale_deterministic_ids)
    run.stale_db_paths, run.stale_deterministic_ids = [], set()


def _file_pages_to_fill(run: UpdateRun, opts: UpdateOptions) -> bool:
    """Whether the stored scope omits file pages that a run at this commit has not tried.

    Omitted pages a cap explains stay omitted. Tried once per commit, so a page
    that cannot be built never turns every later update into a re-parse.
    """
    omitted = _stored_file_pages(run).get("omitted")
    if not omitted or _file_page_cap_reached(run):
        return False
    if run.state.get(FILE_PAGE_FILL_KEY) == run.sync_point:
        return False
    if not can_regenerate_pages(run, opts):
        return False
    console.print(f"[yellow]{omitted} eligible files have no page yet; rendering them.[/yellow]")
    return True


def _stored_file_pages(run: UpdateRun) -> dict:
    from repowise.core.index_scope import resolve_index_scope

    return resolve_index_scope(run.state, run.cfg)["file_pages"]


def _file_page_cap_reached(run: UpdateRun) -> bool:
    """Whether the stored scope already holds as many file pages as its cap allows."""
    pages = _stored_file_pages(run)
    cap = pages.get("effective_cap")
    return cap is not None and (pages.get("generated") or 0) >= cap


def _announce_rework(run: UpdateRun) -> None:
    """Say why a run with no new commit still re-scores, re-parses or re-renders."""
    if run.analyzer_changed or run.extraction_changed:
        # Falls through to a re-parse that re-scores and writes no pages.
        console.print(
            "[yellow]Health analyzer changed since this index was scored; re-scoring.[/yellow]"
            if run.analyzer_changed
            else "[yellow]Another Repowise version built this index's graph; "
            "rebuilding it once.[/yellow]"
        )
    elif run.coverage_unread:
        console.print("[yellow]Coverage was added since this index was scored; re-scoring.[/yellow]")
    if run.renderer_changed:
        console.print(
            "[yellow]Wiki renderer changed since these pages were written; "
            "re-rendering structural pages once, no model needed.[/yellow]"
        )
    if run.history_stale:
        console.print(_history_stale_reason(run.state.get(GIT_HISTORY_VERSION_KEY)))
    if run.refresh_git and not run.index_lost:
        console.print("[yellow]Re-reading Git history within the current index scope.[/yellow]")


def _history_stale_reason(stamp: object) -> str:
    if stamp == GIT_HISTORY_BACKFILL_REWALK:
        return (
            "[yellow]Re-reading git history once to label commits from the "
            "attribution backfill.[/yellow]"
        )
    if stamp == GIT_HISTORY_ISSUE_LINKS_REWALK:
        return (
            "[yellow]Linked bug issues changed on indexed commits; "
            "re-reading git history once to recount fixes.[/yellow]"
        )
    if stamp == GIT_HISTORY_FOLDER_REWALK:
        return (
            "[yellow]This index of a subfolder kept git history under the repository's paths; "
            "re-reading it once under the index's.[/yellow]"
        )
    return (
        "[yellow]Git history rules changed since this index was built; "
        "re-reading the full history once.[/yellow]"
    )


def _already_up_to_date(opts: UpdateOptions, run: UpdateRun) -> UpdateOutcome:
    """Nothing changed: refresh stamps under the lock, show notices, exit NOOP."""
    console.print("[green]Already up to date.[/green]")
    # A template wiki is current but has no model-written pages yet.
    if resolve_docs_mode(run.state) == "deterministic":
        console.print(
            "[dim]Documentation is built from code. "
            "Run [bold]repowise generate[/bold] to write pages with a model.[/dim]"
        )
    if run.stale_pages_deferred:
        if opts.defer_docs and resolve_docs_mode(run.state) == "deterministic":
            console.print(
                f"[dim]{run.stale_pages_deferred} stale page(s) wait for documentation refresh: "
                "[bold]repowise update --index-only[/bold].[/dim]"
            )
        else:
            from .catch_up import catch_up_command

            console.print(
                f"[dim]{run.stale_pages_deferred} stale page(s) wait for a model run: "
                f"[bold]{catch_up_command(run.repo_path)}[/bold].[/dim]"
            )
    if run.stale_pages_planned:
        from repowise.cli.commands._page_freshness import WHOLE_WIKI_REMEDY, stale_remedy

        from .catch_up import catch_up_command

        model = stale_remedy(run.state, run.repo_path) == "model"
        console.print(
            f"[dim]{run.stale_pages_planned} page(s) the last update at this commit left "
            "stale will refresh with the next commit, or now with "
            f"[bold]{catch_up_command(run.repo_path)}[/bold]."
            + (f" It {WHOLE_WIKI_REMEDY}." if model else "")
            + "[/dim]"
        )
    if not opts.dry_run:
        _heal_up_to_date_store(opts, run)
    repo_path = run.repo_path
    # Best-effort: a notice must never turn a clean no-op into an error.
    try:
        from repowise.cli.upgrade import assess_store

        _surface_reindex_recommendation(
            repo_path, assess_store(repo_path), emitter=run.emitter, dry_run=opts.dry_run
        )
    except Exception as exc:
        log.debug("reindex_notice_skipped", error=str(exc))
    # This path skips generation, so it is the only place to name missing slots.
    from .commit_limit_notice import surface_pinned_commit_limit
    from .slot_notice import surface_missing_slots

    surface_missing_slots(repo_path, emitter=run.emitter, dry_run=opts.dry_run)
    surface_pinned_commit_limit(repo_path, emitter=run.emitter, dry_run=opts.dry_run)
    if not opts.dry_run:
        _settle_embeddings(run)
    return _emit_done(run, UpdateOutcome.NOOP, degraded=run.degraded or None)


def _heal_up_to_date_store(opts: UpdateOptions, run: UpdateRun) -> None:
    """Backfill fingerprints and re-stamp the store on the "up to date" path."""
    repo_path, state, head = run.repo_path, run.state, run.head
    # Backfill fingerprints an older index never wrote; an unset renderer stamp
    # would hide the next renderer upgrade.
    needs_backfill = (
        run.config.prev_fingerprint is None
        or run.prev_renderer_fp is None
        or not isinstance(state.get("config_dependency_fingerprints"), dict)
        or EXTRACTOR_CLAIMS_KEY not in state
        or (SUPPORTED_EXTENSIONS_KEY not in state and not run.language_check_failed)
    )
    # Writes only under the single-flight lock; if another update holds it, that
    # run heals instead.
    heal_lock = try_acquire_update_lock(repo_path, head)
    if heal_lock is not None:
        log.debug("self_heal_skipped", reason="another update holds the lock")
        return
    try:
        _recover_decision_vectors(repo_path)
        if opts.defer_docs and run.renderer_changed:
            from .stale_targets import defer_renderer_pages

            run_async(defer_renderer_pages(run))
        rescanned = run.scanner_changed and rescan_security_if_changed(
            repo_path, state, list(run.cfg.get("exclude_patterns") or [])
        )
        if needs_backfill or rescanned or run.repair_dropped:
            run.timings.stop("run")
            healed = {
                **state,
                "config_fingerprint": run.config.curr_fingerprint,
                "config_dependency_fingerprints": run.config.curr_dependency_fps,
                "renderer_fingerprint": (
                    state.get("renderer_fingerprint") if opts.defer_docs else run.curr_renderer_fp
                ),
            }
            stamp_timings(healed, run.timings.totals, run.timings.cpu_totals)
            # Up to date means no extractor or language change was owed: the sets are current.
            stamp_extractor_claims(healed)
            if not run.language_check_failed:
                stamp_supported_extensions(healed)
            save_state(repo_path, healed)
        stamp_head_commit(repo_path, head)
        heal_commit_offsets(repo_path)
        _finish_outcome(repo_path, opts.agents_md)
        # Current index: any pending marker is caught up.
        consume_update_pending(repo_path, head)
    finally:
        release_update_lock(repo_path)


def _detect_changes(opts: UpdateOptions, run: UpdateRun) -> None:
    """The diffed files since the base, plus stale pages whose files are gone."""
    from repowise.core.ingestion.change_detector import merge_file_diffs

    if run.content_baseline is not None:
        changed = run.content_diffs
    elif run.index_lost:
        from .lost_base import every_file

        with timed(run.timings, "detect_changes"):
            changed = every_file(run)
    else:
        try:
            with timed(run.timings, "detect_changes"):
                changed = run.detector.get_changed_files(run.base_ref, run.head or "HEAD")
                if opts.since is None:
                    changed = run.detector.with_undone_commits(
                        changed,
                        run.base_ref,
                        run.state.get("last_sync_commit"),
                        run.head or "HEAD",
                    )
        except Exception as exc:
            release_update_lock(run.repo_path)
            _raise_git_diff_failed(run, exc)
    changed = merge_file_diffs(changed, run.working_tree_diffs)
    if run.index_ahead is not None:
        known = {path for diff in changed for path in (diff.path, diff.old_path) if path}
        changed = changed + run.detector.stale_working_tree_diffs(run.index_ahead.paths, known)
    changed = with_undone(changed, run.undone_reads)
    run.file_diffs = run.detector.with_claim_changes(changed, run.claim_changes)
    run.file_diffs = run.detector.with_newly_covered_extensions(
        run.file_diffs, run.language_changes
    )
    if run.repair_from is not None:
        known = {path for diff in run.file_diffs for path in (diff.path, diff.old_path) if path}
        repaired = [
            diff
            for diff in run.detector.get_changed_files(run.repair_from, run.head or "HEAD")
            if diff.path not in known
        ]
        run.repair_only = frozenset(diff.path for diff in repaired)
        run.file_diffs = [*run.file_diffs, *repaired]
    if run.claim_changes:
        console.print(
            "[yellow]Document extractors changed since this index was built; "
            "re-reading the files they claim.[/yellow]"
        )
    if run.language_changes:
        exts = ", ".join(sorted(run.language_changes))
        console.print(
            "[yellow]Supported languages changed since this index was built; "
            f"indexing newly covered files ({exts}).[/yellow]"
        )
    if not opts.include_working_tree and run.state.get("working_tree_paths"):
        # A --working-tree run records its own list in ``_collect_working_tree``.
        run.state["working_tree_paths"] = run.detector.unsettled_working_tree_paths(
            run.state["working_tree_paths"], run.file_diffs
        )

    # Loaded already when git is current; otherwise load now so old structural
    # debt is carried forward.
    if not run.git_is_current:
        run.stale_pages_deferred = load_actionable_stale_targets(run, opts)

    # A stale page whose file is gone goes through the deletion path.
    if run.stale_db_paths:
        _tombstone_missing_stale_pages(run)


def _raise_git_diff_failed(run: UpdateRun, exc: Exception) -> None:
    message = (
        f"Git diff from '{run.base_ref}' to '{run.head or 'HEAD'}' failed: {exc}. "
        "Run 'repowise update --since <reachable ref>' or 'repowise init'."
    )
    if run.emitter is not None:
        run.emitter.error(message)
    raise reasoned_error(message, reason="git_diff_failed") from exc


def _tombstone_missing_stale_pages(run: UpdateRun) -> None:
    from repowise.core.ingestion.change_detector import FileDiff

    present: list[str] = []
    absent: list[str] = []
    for path in run.stale_db_paths:
        (present if (run.repo_path / path).exists() else absent).append(path)
    run.stale_db_paths = present
    known = {fd.path for fd in run.file_diffs}
    run.file_diffs = [
        *run.file_diffs,
        *(
            FileDiff(path, "deleted", None, None, None, None)
            for path in absent
            if path not in known
        ),
    ]
    if absent:
        console.print(f"Stale pages for deleted files: [cyan]{len(absent)}[/cyan]")


def _recover_decision_vectors(repo_path: Path) -> None:
    from repowise.cli.providers.vector_store import recover_pending_decision_vectors
    from repowise.core.persistence.decision_id_migration import DecisionVectorRecoveryError

    try:
        run_async(recover_pending_decision_vectors(repo_path))
    except DecisionVectorRecoveryError as exc:
        raise reasoned_error(str(exc), reason="decision_vectors_unsettled") from exc


def _acquire_update_lock(run: UpdateRun) -> UpdateOutcome | None:
    """Take the single-flight lock, or leave HEAD pending for the writer holding it.

    One lock domain (#5341): a workspace member takes the workspace lock in
    addition to its own per-repo lock, so this run can no longer race a
    workspace pass — or a ``workspace add`` — holding it. The cross-repo
    hooks at the end of this run then execute under the same guard.
    """
    repo_path, head = run.repo_path, run.head
    # A running `init` indexes the same store without taking the update lock
    # (#5512), so its marker is contention in its own right: taking the lock
    # here would not stop this run writing the store an init is writing.
    # Defer with the same pending HEAD a held lock leaves, so the next pass
    # picks this run up once the init has finished.
    from repowise.core.update_lock import read_init_lock

    init_owner = read_init_lock(repo_path)
    if init_owner is not None:
        from repowise.cli.platform import telemetry

        _leave_head_pending(run)
        console.print(
            "[yellow]A `repowise init` is running on this repo; "
            "deferring this update until it finishes.[/yellow]"
        )
        telemetry.add_command_outcome(outcome="deferred")
        return _emit_done(run, UpdateOutcome.DEFERRED)
    locks = try_acquire_update_locks(repo_path, head)
    if locks.blocking_owner is not None and _leave_head_pending(run):
        # The holder may have looked for the marker and gone before it was written.
        locks = try_acquire_update_locks(repo_path, head)
    if locks.blocking_owner is not None:
        if locks.blocking_scope == "workspace":
            _report_workspace_lock_held(run, locks.blocking_owner)
        else:
            _report_lock_held(run, locks.blocking_owner)
        from repowise.cli.platform import telemetry

        # Not a failure: another update holds the lock and this run defers to it.
        telemetry.add_command_outcome(outcome="deferred")
        return _emit_done(run, UpdateOutcome.DEFERRED)

    import atexit

    from repowise.core.update_lock import release_own_update_lock

    # The lock now owns the hook's suppression window; drop the queued marker.
    clear_update_queued(repo_path)
    atexit.register(release_own_update_lock, repo_path)
    atexit.register(clear_update_queued, repo_path)
    # Released when this run_update returns, not at exit: the watcher, the
    # workspace docs flow and `update --full`'s catch-up call run_update more
    # than once in one process, and a lock held to exit would defer every
    # later call to this process's own live pid.
    run.workspace_lock_root = locks.workspace_root
    return None


def _leave_head_pending(run: UpdateRun) -> bool:
    """Leave HEAD for the running update to pick up; a dry run asks for no update."""
    if not run.dry_run:
        write_update_pending(run.repo_path, run.head)
    return not run.dry_run


def _report_workspace_lock_held(run: UpdateRun, existing_lock: dict) -> None:
    """Defer to the workspace update in flight, leaving HEAD pending for it.

    Mirrors :func:`_report_lock_held`: the member's HEAD is written to the
    pending marker and this run exits instead of racing the workspace update.
    The workspace update indexes the HEAD it read when it started, then runs once
    more for each repo that has a newer commit waiting.
    """
    from repowise.core.update_lock import (
        UPDATE_LOCK_SUSPECT_AFTER_SECONDS,
        format_lock_age,
        lock_age_seconds,
    )

    head = run.head
    age = lock_age_seconds(existing_lock)
    console.print(
        f"[yellow]A workspace update is already running "
        f"(pid {existing_lock.get('pid')}, holding the workspace lock "
        f"{format_lock_age(age)}).[/yellow]"
    )
    # A live owner is never evicted on age; say where to look instead.
    if age is not None and age > UPDATE_LOCK_SUSPECT_AFTER_SECONDS:
        console.print(
            "[yellow]That is longer than a workspace update normally takes. "
            "If the workspace's repos have not advanced in that time, "
            f"pid {existing_lock.get('pid')} is stuck and can be stopped; "
            "this repo will update on the next run.[/yellow]"
        )
    if run.dry_run:
        return
    console.print(
        f"[dim]HEAD {head[:8] if head else 'HEAD'} marked as pending; "
        "the running update or the next one of this repo picks it up. This run "
        "regenerated nothing.[/dim]"
    )


def _report_lock_held(run: UpdateRun, existing_lock: dict) -> None:
    from repowise.core.update_lock import (
        format_lock_age,
        lock_age_seconds,
        lock_is_suspect,
        stuck_lock_advice,
    )

    head = run.head
    age = lock_age_seconds(existing_lock)
    target_short = (existing_lock.get("target_commit") or "")[:8]
    console.print(
        f"[yellow]Another `repowise update` is already running "
        f"(pid {existing_lock.get('pid')}, target {target_short}, "
        f"holding the lock {format_lock_age(age)}).[/yellow]"
    )
    # A live owner is never evicted on age; say where to look instead.
    if lock_is_suspect(age):
        advice = stuck_lock_advice(existing_lock, log="[bold].repowise/.update.log[/bold]")
        console.print(f"[yellow]{advice}[/yellow]")
    if run.dry_run:
        return
    console.print(
        f"[dim]HEAD {head[:8] if head else 'HEAD'} marked as pending; "
        "the running update or the next one picks it up. This run regenerated "
        "nothing; watch [bold].repowise/.update.log[/bold] for the one in "
        "flight.[/dim]"
    )


def _prepare_locked_run(opts: UpdateOptions, run: UpdateRun) -> None:
    """Under the lock: backfill the docs mode, upgrade the store, show notices."""
    repo_path, state = run.repo_path, run.state
    # Backfill the docs mode on legacy state, never from a one-off --docs/--no-docs.
    explicit_override = (
        # index_only=True always counts as an override.
        opts.index_only or opts.docs_flag is not None
    )
    if "docs_mode" not in state and not explicit_override:
        state.update(docs_mode_state_fields(resolve_docs_mode(state)))
        save_state(repo_path, state)

    _assess_store_upgrade(opts, run)
    from .page_history import trim_page_history

    trim_page_history(repo_path, dry_run=opts.dry_run)

    # This run only reaches changed files, so name the command for missing slots.
    from .commit_limit_notice import surface_pinned_commit_limit
    from .slot_notice import surface_missing_slots

    surface_missing_slots(repo_path, emitter=run.emitter, dry_run=opts.dry_run)
    surface_pinned_commit_limit(repo_path, emitter=run.emitter, dry_run=opts.dry_run)

    render_header(repo_path, run.base_ref, run.head)


def _assess_store_upgrade(opts: UpdateOptions, run: UpdateRun) -> None:
    """Run the store upgrade's no-model actions; reindex is only ever recommended."""
    repo_path = run.repo_path
    try:
        from repowise.cli.upgrade import apply_upgrade, assess_store

        verdict = assess_store(repo_path)
        if not verdict.is_noop:
            _surface_reindex_recommendation(
                repo_path, verdict, emitter=run.emitter, dry_run=opts.dry_run
            )
            if verdict.actions and not opts.dry_run:
                _announce_upgrade_actions(verdict)
                run_async(apply_upgrade(repo_path, verdict))
        # Interactive terminals only, so the post-commit hook never prints it.
        if console.is_terminal and run.emitter is None:
            _surface_release_news(written_by=verdict.written_by)
    except Exception as exc:  # never block a routine update on the upgrade layer
        log.debug("store_upgrade_skipped", error=str(exc))


def _announce_upgrade_actions(verdict) -> None:
    """One line per automatic upgrade step; the wiki rebuild announced itself already."""
    from repowise.core.upgrade import UpgradeActionKind

    for action in verdict.actions:
        if action.kind != UpgradeActionKind.REBUILD_WIKI:
            console.print(f"[dim]Upgrade: {action.reason}[/dim]")


def _nothing_to_do(run: UpdateRun) -> bool:
    # ``generation_changed`` alone (a run after a deferred-docs one, with no
    # file changes) is not nothing to do: the page generation the deferred run
    # skipped is still pending, so the run must fall through to the full path
    # that finishes it instead of stamping every bucket as current (#5944).
    # A repair alone waits for a commit with a file: the full path may ask a model.
    return not (
        own_diffs(run)
        or run.index_ahead is not None
        or run.config.changed
        or run.config.generation_changed
        or rework_pending(run)
        or run.stale_db_paths
        or run.stale_deterministic_ids
        or run.fill_file_pages
        or PRUNE_REFUSED_AT in run.state
    )


def _no_changed_files(opts: UpdateOptions, run: UpdateRun) -> UpdateOutcome:
    """Nothing changed in the range: advance the pointers and exit NOOP."""
    repo_path, state, head = run.repo_path, run.state, run.head
    console.print("[green]No changed files detected.[/green]")
    if run.scanner_changed and not opts.dry_run:
        rescan_security_if_changed(repo_path, state, list(run.cfg.get("exclude_patterns") or []))
    # Advance the sync pointer (and the docs pointer: no docs work is pending).
    persisted = {
        **state,
        "last_sync_commit": head,
        "config_fingerprint": run.config.curr_fingerprint,
        "config_dependency_fingerprints": run.config.curr_dependency_fps,
        "renderer_fingerprint": (
            state.get("renderer_fingerprint") if opts.defer_docs else run.curr_renderer_fp
        ),
    }
    # The widened range held nothing, so the repair is done. Gated as the widening
    # is: another base says nothing about the marker's range, and a marker git
    # could not check widened nothing.
    if (
        opts.since is None
        and run.unchecked_repair is None
        and not (run.file_diffs or opts.dry_run)
    ):
        persisted.pop("pending_repair", None)
    if not run.index_only and head:
        persisted["last_docs_commit"] = head
    # No file to re-read for an extractor or language change either: record the sets.
    stamp_extractor_claims(persisted)
    if not run.language_check_failed:
        stamp_supported_extensions(persisted)
    run.timings.stop("run")
    stamp_timings(persisted, run.timings.totals, run.timings.cpu_totals)
    save_state(repo_path, persisted)
    _advance_content_baseline(run)
    # The server reads head_commit from the DB row, not state.json.
    stamp_head_commit(repo_path, head)
    # No git phase here, so backfill commit offsets directly.
    if not opts.dry_run:
        heal_commit_offsets(repo_path)
    _finish_outcome(repo_path, opts.agents_md, write=not opts.dry_run)
    consume_update_pending(repo_path, head)
    if not opts.dry_run:
        _settle_embeddings(run)
    return _emit_done(run, UpdateOutcome.NOOP, degraded=run.degraded or None)


def _config_change_only(run: UpdateRun) -> bool:
    """A config edit with nothing else to do; anything more falls through to the full path.

    A moved version stamp (analyzer, parser, renderer, history) needs the full
    path, which also records the new config; this one would only record it.
    ``--defer-docs`` leaves a renderer change to the "up to date" path, as the
    staleness gate does.
    """
    config = run.config
    return config.changed and not (
        own_diffs(run)
        or run.index_ahead is not None
        or config.git_changed
        or run.full_generation
        or PRUNE_REFUSED_AT in run.state
        or rework_pending(run, defer_renderer=run.defer_docs)
    )


def _config_only_update(opts: UpdateOptions, run: UpdateRun) -> UpdateOutcome:
    """Re-score health (or just record the new config) without re-indexing."""
    repo_path, head, config = run.repo_path, run.head, run.config
    if opts.dry_run:
        action = "health would be re-scored" if config.health_changed else "state would be updated"
        console.print(f"[yellow]Dry run: {action}. No changes made.[/yellow]")
        return _emit_done(run, UpdateOutcome.DRY_RUN)
    # Stamps ``run.state``, which both branches below save. This path has no
    # file diffs, so an extractor or language change it sees left no file to re-read.
    stamp_extractor_claims(run.state)
    if not run.language_check_failed:
        stamp_supported_extensions(run.state)
    if run.scanner_changed:
        rescan_security_if_changed(
            repo_path, run.state, list(run.cfg.get("exclude_patterns") or [])
        )
    if config.health_changed:
        cfg = load_config(repo_path)
        exclude_patterns = list(cfg.get("exclude_patterns") or [])
        # Every file is scored from disk, the uncommitted ones too.
        edited = {diff.path for diff in run.detector.get_working_tree_changes()}
        store_reads(run.state, uncommitted_reads(run.state, run.detector, edited))
        _stage(run, "rescore_health")
        with _errors_reported(run):
            _run_full_health_rescore(
                repo_path,
                exclude_patterns,
                run.state,
                head,
                config.curr_fingerprint,
                dependency_fingerprints=config.curr_dependency_fps,
                timings=run.timings,
            )
    else:
        updated_state = {
            **run.state,
            "last_sync_commit": head,
            "config_fingerprint": config.curr_fingerprint,
            "config_dependency_fingerprints": config.curr_dependency_fps,
        }
        run.timings.stop("run")
        stamp_timings(updated_state, run.timings.totals, run.timings.cpu_totals)
        save_state(repo_path, updated_state)
    _advance_content_baseline(run)
    stamp_head_commit(repo_path, head)
    _finish_outcome(repo_path, opts.agents_md)
    consume_update_pending(repo_path, head)
    _settle_embeddings(run)
    return _emit_done(run, UpdateOutcome.REGENERATED, degraded=run.degraded or None)


def _advance_content_baseline(run: UpdateRun, *, clean: bool = True) -> None:
    from repowise.core.ingestion.content_baseline import advance_baseline

    advance_baseline(run.repo_path, run.head, run.content_snapshot, clean=clean)


def _rebuild_index(run: UpdateRun) -> None:
    """Re-parse the changed files and rebuild the graph and git metadata."""
    run.exclude_patterns = list(run.cfg.get("exclude_patterns") or [])

    _stage(run, "rebuild_graph")

    # Idle files' decay-only rows go to git_decay_map, outside git_meta_map, so
    # partial health's repo-wide aggregates are unaffected.
    run.working_tree_only = _working_tree_only(run)
    run.head_ts = None if run.working_tree_only else _head_commit_ts(run.repo_path)
    plan_wiki_refresh(run, rescores=_full_rescore_this_run(run))
    (
        run.parsed_files,
        run.source_map,
        run.graph_builder,
        run.repo_structure,
        run.file_count,
        run.git_meta_map,
    ) = _rebuild_graph_and_git(
        run.repo_path,
        run.file_diffs,
        run.cfg,
        run.exclude_patterns,
        git_tier=run.state.get("git_tier"),
        include_submodules=bool(run.state.get("include_submodules", False)),
        include_nested_repos=bool(run.state.get("include_nested_repos", False)),
        idle_decay_sink=None if run.working_tree_only else run.git_decay_map,
        # A full re-render quotes every file's history, as init does.
        force_full_git=(
            run.config.git_changed
            or run.history_stale
            or run.renderer_changed
            or run.wiki_rebuild
            or run.refresh_git
        ),
        retry_prune=PRUNE_REFUSED_AT in run.state,
        git_summary_sink=run.full_git_summaries,
        timings=run.timings,
        # The update that re-scores every file detects communities afresh too.
        fresh_communities=_full_rescore_this_run(run),
    )
    run.degraded.extend(_unavailable_grammar_entries(run.parsed_files))
    decision = getattr(run.graph_builder, "incremental_graph_decision", None)
    if decision is not None:
        # Persist the selected path and its reason alongside this run's phase
        # timings so a fallback is visible after the console output is gone.
        from repowise.core.pipeline.incremental.feature import stamp_graph_update

        stamp_graph_update(run.state, decision)


def _unavailable_grammar_entries(parsed_files: list) -> list[str]:
    """One degraded entry per runtime grammar that failed, so the summary and state show it."""
    from collections import Counter

    from repowise.core.ingestion.parser.grammars import (
        failed_runtime_grammars,
        runtime_grammar_warning,
    )

    missing = Counter(
        p.file_info.language for p in parsed_files if getattr(p, "grammar_missing", False)
    )
    return [
        runtime_grammar_warning(tag, reason, missing[tag])
        for tag, reason in failed_runtime_grammars()
        if missing[tag]
    ]


def _recorded_reads(run: UpdateRun, file_diffs: list) -> set[str]:
    return {diff.path for diff in file_diffs} & (run.state.get(UNCOMMITTED_READS) or {}).keys()


def _working_tree_only(run: UpdateRun) -> bool:
    """Only uncommitted files changed, so the history-driven phases have nothing new."""
    return bool(
        run.working_tree_diffs
        and run.head
        and run.head == run.base_ref
        and run.index_ahead is None
        # What only such a run indexed needs no more than another one.
        and not _recorded_reads(run, run.undone_reads)
        and not (
            run.config.health_changed
            or run.full_generation
            or rework_pending(run)
        )
    )


def _plan_pages(opts: UpdateOptions, run: UpdateRun) -> None:
    """Pick the pages to regenerate and the pages to only mark stale."""
    _stage(run, "plan_pages")

    run.timings.start("plan_pages")
    # Pages an older renderer wrote: the cascade only reaches changed files.
    stale_renderer_paths = _stale_renderer_paths(run.repo_path, run.parsed_files)
    file_diffs = own_diffs(run)
    if run.index_lost or run.docs_base_lost:
        from .lost_base import changed_since_written

        # A new renderer moves every page's hash, and marks what a model writes itself.
        moved = [] if run.renderer_changed else stale_renderer_paths
        file_diffs = changed_since_written(run, moved)
    cascade_budget = opts.cascade_budget
    if cascade_budget is None:
        from repowise.core.ingestion.change_detector import compute_adaptive_budget

        cascade_budget = compute_adaptive_budget(file_diffs, run.file_count)
        if opts.verbose:
            console.print(f"Adaptive cascade budget: [cyan]{cascade_budget}[/cyan]")
    run.cascade_budget = cascade_budget
    # What this plan leaves stale waits for the next commit, not the next idle run.
    # Only when it could render stale pages: one without a model leaves them for
    # an update at this commit that has one.
    if can_regenerate_pages(run, opts):
        run.state[STALE_PAGES_PLANNED_KEY] = run.sync_point
    # The builder's cached pagerank spares a full-graph pass.
    from .deterministic import load_stale_file_page_ages
    from .stale_targets import leave_moved_links_stale, pages_of_moved_links

    run.affected = pages_of_moved_links(run, opts, file_diffs)
    if run.affected is None:
        run.affected = run.detector.get_affected_pages(
            file_diffs,
            run.graph_builder.graph(),
            run.cascade_budget,
            pagerank=run.graph_builder.pagerank(),
            stale_pages=load_stale_file_page_ages(run.repo_path),
        )
        if not opts.dry_run:
            leave_moved_links_stale(run)
    from .stale_targets import (
        stale_flow_pages,
        stale_front_pages,
        stale_pages_naming_gone_files,
    )

    # The one step here that walks the whole graph.
    with timed(run.timings, "plan_pages.flows"):
        stale_flow_pages(run, file_diffs, dry_run=opts.dry_run)
    if not opts.dry_run:
        stale_front_pages(run, file_diffs)
    stale_pages_naming_gone_files(run, file_diffs, opts)
    # A run that writes no pages must not record the fill as tried.
    unpaged = _unpaged_file_paths(run) if can_regenerate_pages(run, opts) else []
    _add_stale_pages(run, stale_renderer_paths, unpaged)
    _add_moved_hotspots(opts, run)
    _widen_for_full_render(run)
    _report_page_plan(run)
    run.timings.stop("plan_pages")


def _unpaged_file_paths(run: UpdateRun) -> list[str]:
    """Eligible files with no file page yet; rendered with the changed files.

    Asked each time: a commit elsewhere can make a file eligible, as when the near-copy
    that had the page for its group goes. None while the cap is reached: the pages it
    leaves out are omitted on purpose.
    """
    from .persistence import file_paths_without_page

    if _file_page_cap_reached(run):
        return []
    # The rows the render reads. An untouched file that becomes a hotspot can come to
    # need a page; a run with a model does not see that flag, and leaves it to the next.
    rows = {**run.git_meta_map, **run.git_decay_map} if run.index_only else run.git_meta_map
    missing = file_paths_without_page(run.repo_path, run.parsed_files, run.graph_builder, rows)
    if missing:
        # Recorded so an up-to-date run retries a fill once per commit, not forever.
        run.state[FILE_PAGE_FILL_KEY] = run.sync_point
        console.print(f"Files with no page yet: [cyan]{len(missing)}[/cyan]")
    return missing


def _add_stale_pages(
    run: UpdateRun, stale_renderer_paths: list[str], unpaged_paths: list[str]
) -> None:
    if stale_renderer_paths:
        console.print(f"Pages from an older renderer: [cyan]{len(stale_renderer_paths)}[/cyan]")
    # Ceiling: a stale page whose file is no longer indexed is never re-rendered
    # and costs a full reparse on each idle run until it is retired.
    if run.stale_db_paths:
        console.print(f"Reconciling stale structural pages: [cyan]{len(run.stale_db_paths)}[/cyan]")
    if run.stale_deterministic_ids:
        console.print(
            "Reconciling stale repository structure: "
            f"[cyan]{len(run.stale_deterministic_ids)}[/cyan]"
        )
    stale_extra = list(dict.fromkeys([*stale_renderer_paths, *run.stale_db_paths, *unpaged_paths]))
    if stale_extra:
        run.affected.regenerate = list(dict.fromkeys([*run.affected.regenerate, *stale_extra]))
        _drop_from_decay(run.affected, set(stale_extra))


def _add_moved_hotspots(opts: UpdateOptions, run: UpdateRun) -> None:
    """Plan the pages of files this run did not touch but whose hotspot flag it moves.

    Only for pages built from code: a run with a model returns here, so a moved
    flag alone never asks it for a page. Uncommitted edits store no git rows, so
    they move no flag.
    """
    if run.working_tree_only or not run.index_only or not can_regenerate_pages(run, opts):
        return
    from .deterministic import pages_with_moved_hotspots

    moved = pages_with_moved_hotspots(run)
    if moved:
        run.affected.regenerate.extend(moved)
        _drop_from_decay(run.affected, set(moved))
        console.print(f"Pages whose hotspot flag moved: [cyan]{len(moved)}[/cyan]")


def _drop_from_decay(affected, rendered: set[str]) -> None:
    """A page re-rendered this run is current; decaying it would mark it stale."""
    # The budget overflow leads decay_only; keep its count in step.
    overflow = affected.decay_only[: affected.stale_due_to_budget]
    affected.stale_due_to_budget -= sum(p in rendered for p in overflow)
    affected.decay_only = [p for p in affected.decay_only if p not in rendered]


def _widen_for_full_render(run: UpdateRun) -> None:
    affected = run.affected
    if run.wiki_refresh:
        console.print("[dim]Whole wiki refresh: every page is rendered from code.[/dim]")
        run.ordinary_plan = replace(affected)
    if run.whole_wiki:
        # A generation-config, renderer or upgrade rebuild, or the weekly refresh,
        # re-renders the full page set.
        affected.regenerate = [pf.file_info.path for pf in run.parsed_files]
        _drop_from_decay(affected, set(affected.regenerate))
    if run.renderer_changed and not run.full_generation and not run.index_only:
        # A model run: the levels a model writes are only marked stale, for an opt-in
        # `generate --stale`.
        from .deterministic import load_cascade_overflow_split

        affected.decay_only = list(dict.fromkeys([*affected.decay_only, *affected.regenerate]))
        split = load_cascade_overflow_split(run.repo_path, affected.regenerate)
        if split and split[0]:
            from .catch_up import catch_up_command

            # Only `--docs` brings a wiki built from code here, and it asks for a
            # model, so `--full` after it writes the whole wiki with one.
            pages, remedy = (
                ("written by a model", "rewrite them")
                if resolve_docs_mode(run.state) == "llm"
                else ("of the types a model writes", "write the whole wiki with a model")
            )
            console.print(
                f"  {split[0]} pages {pages} are marked stale: run "
                f"[cyan]{catch_up_command(run.repo_path)}[/cyan] to {remedy} "
                "(it estimates the cost first)."
            )


def _report_page_plan(run: UpdateRun) -> None:
    affected = run.affected
    if affected.stale_due_to_budget > 0:
        from repowise.cli.commands._page_freshness import stale_remedy

        from .catch_up import catch_up_command
        from .deterministic import load_cascade_overflow_split
        from .reporting import render_cascade_budget_warning

        # A docs run asks for a model, so it gets the renderer notice's remedy.
        # shortcut: with no provider and no terminal the run then stops and `--full`
        # stays a code rebuild; resolve the provider before the plan to tell them apart.
        remedy = stale_remedy(run.state, run.repo_path)
        if remedy == "code" and not run.index_only:
            remedy = "model"
        # The detector puts the budget overflow first in decay_only.
        skipped = affected.decay_only[: affected.stale_due_to_budget]
        render_cascade_budget_warning(
            run.cascade_budget,
            affected.stale_due_to_budget,
            load_cascade_overflow_split(run.repo_path, skipped),
            catch_up_command(run.repo_path),
            remedy,
        )

    console.print(f"Pages to regenerate: [cyan]{len(affected.regenerate)}[/cyan]")
    if affected.decay_only:
        console.print(f"Pages to decay: [yellow]{len(affected.decay_only)}[/yellow]")


def _analyze_changes(run: UpdateRun) -> None:
    """Partial health, dead code and doc drift over the changed files."""
    # Unchanged files' pages need the complexity and git rows only the store still holds.
    from .deterministic import (
        hydrate_symbol_complexity,
        repo_wide_git_meta,
        with_stored_git_meta,
    )

    # Spotlights are ranked over the whole repository, so every file health does not
    # measure below. It measures none of the uncommitted ones.
    measured = set() if run.working_tree_only else {fd.path for fd in run.file_diffs}
    hydrate_symbol_complexity(
        run.repo_path,
        run.parsed_files,
        {pf.file_info.path for pf in run.parsed_files} - measured,
    )

    # Stored git rows and p80 keep the dead-code and hotspot gates repo-wide.
    if not run.working_tree_only:
        _run_partial_analyses(run)
    else:  # its paths are in ``working_tree_paths``; what is recorded has to follow
        run.redone_paths = _recorded_reads(run, run.file_diffs) or None

    # The transient BlameIndex must not reach persistence or generation.
    from repowise.core.pipeline.phases.git import drop_transient_git_signals

    drop_transient_git_signals(list(run.git_meta_map.values()))
    # No new commit: an empty map keeps the persist from walking for commits.
    run.persisted_git_meta = {} if run.working_tree_only else run.git_meta_map
    # A page built from code reads the rows this run stores; a model keeps its input.
    rows = run.persisted_git_meta if run.index_only else run.git_meta_map
    # The pages that count history repo-wide are among those of a full render.
    run.render_git_meta = (
        repo_wide_git_meta(
            run.repo_path, run.git_meta_map, run.git_decay_map, run.exclude_patterns
        )
        if run.whole_wiki
        else with_stored_git_meta(run.repo_path, rows, run.affected.regenerate)
    )
    if run.render_git_meta is None:
        _keep_pages_without_git(run)
    if run.index_only:
        run.render_git_meta = {
            path: {**row, **run.git_decay_map.get(path, {})}
            for path, row in run.render_git_meta.items()
        }


def _keep_pages_without_git(run: UpdateRun) -> None:
    """The store's git rows could not be read: leave the pages that need them as stored."""
    give_up_wiki_refresh(run)  # it quotes every file's history
    # This run's own rows and changed files render; only neighbours wait.
    current = set(run.git_meta_map) | {fd.path for fd in run.file_diffs}
    kept = [p for p in run.affected.regenerate if p not in current]
    run.affected.regenerate = [p for p in run.affected.regenerate if p in current]
    run.render_git_meta = run.git_meta_map
    message = f"Stored git history unreadable: {len(kept)} page(s) kept as they were"
    console.print(f"[yellow]{message}[/yellow]")
    run.degraded.append(message)


def _run_partial_analyses(run: UpdateRun) -> None:
    repo_path = run.repo_path
    with timed(run.timings, "analysis.stored_reads"):
        stored_git_meta = _load_stored_git_meta(repo_path)
        stored_performance_callers = _load_stored_performance_callers(repo_path, run.file_diffs)
        repo_function_mod_p80 = _load_stored_function_mod_p80(repo_path)
        stored_file_signals = _load_stored_file_signals(repo_path)
        unanswered_names = _load_unanswered_doc_names(repo_path)
    dead_code = not _dead_code_unchanged(run)
    analyze = functools.partial(
        _run_partial_analysis,
        repo_path,
        run.graph_builder,
        parsed_files=run.parsed_files,
        file_diffs=run.file_diffs,
        source_map=run.source_map,
        stored_git_meta=stored_git_meta,
        git_decay_map=run.git_decay_map,
        stored_performance_callers=stored_performance_callers,
        repo_function_mod_p80=repo_function_mod_p80,
        stored_file_signals=stored_file_signals,
        timings=run.timings,
        base_ref=run.base_ref,
    )
    rescored = _full_rescore_this_run(run)
    measured: set[str] = set()
    run.partial_health_report, run.dead_code_report = analyze(
        git_meta_map=run.git_meta_map,
        dead_code=dead_code,
        health=not rescored,
        measured=measured,
    )
    if rescored:
        run.left_out_health = _left_out_health(run, measured, analyze)
    run.dead_code_failed = dead_code and run.dead_code_report is None
    # Without a changed file the pass has nothing to say.
    run.health_failed = (
        bool(run.file_diffs) and run.partial_health_report is None and not rescored
    )
    every_file = rescored or run.scanner_changed
    report = None if every_file else run.partial_health_report
    run.redone_paths = redone_paths(run.file_diffs, run.graph_builder, run.parsed_files, report)
    run.doc_drift_report = _run_doc_drift_partial(
        run.graph_builder,
        run.source_map,
        repo_path=repo_path,
        timings=run.timings,
        base_ref=run.base_ref,
        file_diffs=run.file_diffs,
        unanswered_names=unanswered_names,
    )


def _left_out_health(
    run: UpdateRun, measured: set[str], analyze: Callable[..., tuple[Any, Any]]
) -> LeftOutPass:
    """The changed files' health pass, for the re-score that stands for it."""
    from repowise.core.pipeline.phases.git import transient_git_signals

    # The blame is taken off this run's rows before they are stored.
    rows = {path: dict(row) for path, row in run.git_meta_map.items()}
    return LeftOutPass(
        run.file_diffs,
        run.base_ref,
        transient_git_signals(rows),
        measured,
        lambda: analyze(git_meta_map=rows, dead_code=False)[0],
    )


def _prose_names_moved(run: UpdateRun) -> bool:
    """Whether the changed prose names a file, or a symbol with a finding, it did not before."""
    from repowise.core.analysis.dead_code.mentions import split_words
    from repowise.core.ingestion.languages.text_loads import ASCIIDOC_SUFFIXES, asciidoc_loads

    if not run.file_diffs:
        return False
    texts = _prose_before_and_now(run)
    if texts is None:
        return True
    names: set[bytes] = set()
    for path, moved, before, after in texts:
        then, now = split_words(before, is_js=False), split_words(after, is_js=False)
        # A relative path means another file once its writer has moved.
        if _paths_written(then) != (paths := _paths_written(now)) or (paths and moved):
            return True
        # The same path can turn from an include into plain text, and back.
        if path.endswith(ASCIIDOC_SUFFIXES) and asciidoc_loads(before) != asciidoc_loads(after):
            return True
        # A finding also says which document writes its name.
        names |= then.names | now.names if moved else then.names ^ now.names
    if not names:
        return False
    judged = _names_judged_dead(run)
    return judged is None or not names.isdisjoint(judged) or _names_a_computed_script(run, names)


def _prose_before_and_now(run: UpdateRun) -> list[tuple[str, bool, bytes, bytes]] | None:
    """``(path, moved, text at the last index, text now)`` of each changed document;
    ``None`` when the last index's text cannot be read."""
    from repowise.core.analysis.change_health.sources import read_blobs

    # ``./``: git names a file from the top of its tree, which can lie above the indexed folder.
    was = {fd.path: f"./{fd.old_path or fd.path}" for fd in run.file_diffs}
    base = run.base_ref or ""
    before = read_blobs(str(run.repo_path), [(base, old) for old in was.values()]) if base else None
    if before is None:
        return None
    return [
        (path, old != f"./{path}", before.get((base, old)) or b"", run.source_map.get(path) or b"")
        for path, old in was.items()
    ]


def _paths_written(text: Words) -> set[bytes]:
    """The paths of *text* as written. The last word of a sentence is none for its full stop."""
    return {token for token in text.paths if b"/" in token or b"." in token.rstrip(b".")}


def _names_a_computed_script(run: UpdateRun, names: set[bytes]) -> bool:
    """Whether one of *names* picks a script a page loads by a computed name: such a
    script has no finding while a document writes its name."""
    from repowise.core.analysis.dead_code.analyzer import unread_texts
    from repowise.core.analysis.dead_code.text_loads import computed_script_named

    stats = getattr(run.graph_builder, "traversal_stats", None)
    unread = stats.unindexed_source_files() if stats is not None else []
    return computed_script_named(
        names, run.source_map, unread_texts(run.repo_path, unread, pages_too=True)
    )


def _names_judged_dead(run: UpdateRun) -> set[bytes] | None:
    """The names a mention in a document speaks for: those of the symbols with a stored
    finding, and those an unreachable file declares. ``None`` when the store cannot be read.
    """
    from repowise.core.persistence.crud import get_dead_code_findings
    from repowise.core.persistence.crud.repository import read_repo_store

    async def _read(session: Any, repo: Any) -> list[tuple[str, str | None]]:
        rows = await get_dead_code_findings(
            session, repo.id, status=None, include_withheld=True, include_unverified=True
        )
        return [(row.file_path, row.symbol_name) for row in rows]

    try:
        found = read_repo_store(run.repo_path, _read)
    except Exception as exc:
        log.debug("dead_code_names_unread", error=str(exc))
        return None
    if found is None:
        return None
    unreached = {path for path, name in found if not name}
    declared = (
        symbol.name
        for pf in run.parsed_files
        if pf.file_info.path in unreached
        for symbol in pf.symbols
    )
    return {name.encode() for name in (*(name for _, name in found if name), *declared)}


def _dead_code_unchanged(run: UpdateRun) -> bool:
    """Whether the stored dead-code findings still stand and nothing this run reads new ones.

    True only when every changed file is prose that names the same files by path
    as before, no analyzer, parser, renderer, history or config change forces a
    re-score, and no page render in this run consumes the report. (The knowledge
    graph takes the report but does not read it.)
    """
    from repowise.core.analysis.dead_code.apex_reachability import is_metadata_record
    from repowise.core.analysis.dead_code.constants import is_prose

    config = run.config
    if rework_pending(run) or config.changed or run.repair_only:
        return False
    changed = [path for fd in run.file_diffs for path in (fd.path, fd.old_path) if path]
    if not all(is_prose(path) and not is_metadata_record(path.lower()) for path in changed):
        return False
    # A page can show a C# method being called, or embed its file.
    if changed and any(path.endswith(".cs") for path in run.source_map):
        return False
    # A path in a doc is a doubt about an unreachable file.
    if _prose_names_moved(run):
        return False
    # Index-only renders template wikis only.
    if run.index_only and resolve_docs_mode(run.state) != "deterministic":
        return True
    rendered = run.affected.regenerate if run.affected is not None else []
    return all(map(is_prose, rendered)) and not run.stale_deterministic_ids


def _kg_unchanged(run: UpdateRun, prior_fingerprint: str | None) -> tuple[bool, bool]:
    """Whether the refresh only patches the changed files' nodes, and whether the layers stand."""
    from repowise.core.analysis.knowledge_graph import (
        compute_kg_fingerprint,
        same_kg_shape,
        should_skip_kg_rebuild,
    )

    try:
        fingerprint = compute_kg_fingerprint(run.graph_builder)
    except Exception:
        return False, False
    kg_path = run.repo_path / ".repowise" / "knowledge-graph.json"
    return (
        should_skip_kg_rebuild(prior_fingerprint, fingerprint, kg_path),
        kg_path.exists() and same_kg_shape(prior_fingerprint, fingerprint),
    )


def _refresh_knowledge_graph_stage(run: UpdateRun) -> None:
    """Rebuild the knowledge graph when its fingerprint moved (not before a commit)."""
    prior_fingerprint = (run.state.get("knowledge_graph") or {}).get("fingerprint")
    unchanged, shape_unchanged = _kg_unchanged(run, prior_fingerprint)
    if run.working_tree_only:
        run.knowledge_graph_outdated = not unchanged
        return
    run.knowledge_graph_shape_unchanged = shape_unchanged
    failures: list[str] = []
    with timed(run.timings, "knowledge_graph"):
        run.knowledge_graph_result = _refresh_knowledge_graph(
            run.repo_path,
            run.parsed_files,
            run.graph_builder,
            run.repo_structure,
            run.git_meta_map,
            run.dead_code_report,
            prior_fingerprint,
            [fd.path for fd in run.file_diffs],
            run.git_decay_map,
            run.exclude_patterns,
            failures,
        )
    run.knowledge_graph_outdated = bool(failures)
    if failures and (run.config.generation_changed or (run.wiki_rebuild and not run.index_only)):
        # The whole wiki, and paid for with a model: not without its layers.
        raise RuntimeError(
            f"The knowledge graph the wiki is rebuilt from could not be refreshed "
            f"({failures[0]}); the next update retries."
        )
    run.degraded.extend(f"Knowledge graph refresh: {reason}" for reason in failures)


@dataclass
class _TemplatePages:
    """What the index-only template render produced."""

    docs_mode: str
    pages: list = field(default_factory=list)
    render_stats: dict[str, Any] = field(default_factory=dict)
    # False after a failed renderer-driven render: keep the old stamp and pages.
    renderer_render_ok: bool = True
    docs_deferred: bool = False
    # Every page was rendered, over the current knowledge graph.
    whole_wiki_written: bool = False


def _index_only_update(opts: UpdateOptions, run: UpdateRun) -> UpdateOutcome:
    """Index-only: re-render a template wiki (no model), persist, and finish."""
    docs_mode = resolve_docs_mode(run.state)
    pages = _TemplatePages(
        docs_mode=docs_mode,
        renderer_render_ok=docs_mode != "llm" and not opts.defer_docs,
        docs_deferred=opts.defer_docs,
    )
    if pages.docs_mode == "deterministic" and not opts.defer_docs:
        _render_template_pages(opts, run, pages)
    _stage(run, "persist")
    with _errors_reported(run):
        _persist_index_only(run, pages)
    repo_path = run.repo_path
    # The persist closed ``run`` at its state write; what follows counts as well.
    run.timings.start("run")
    _finish_outcome(
        repo_path,
        opts.agents_md,
        run.degraded,
        timings=run.timings,
        walked=tree_of_build(run.graph_builder, run.source_map),
        symbols=getattr(run.graph_builder, "stored_symbols", None),
    )
    if run.graph_builder is not None:
        run.graph_builder.stored_symbols = None
    consume_update_pending(repo_path, run.head)
    _record_update_outcome(
        index_only=True,
        changed_count=len(run.file_diffs),
        generated_pages=pages.pages,
        docs_mode=pages.docs_mode,
    )
    run.show_completion = partial(_show_index_only_panel, run, pages)
    _settle_embeddings(run, pages.render_stats)
    return _emit_done(
        run,
        UpdateOutcome.REGENERATED,
        pages_generated=len(pages.pages),
        degraded=run.degraded,
    )


def _show_index_only_panel(run: UpdateRun, pages: _TemplatePages) -> None:
    from repowise.core.index_scope import upgrade_command

    changed_paths = _persisted_changed_paths(run)
    show_index_only_completion(
        graph_builder=run.graph_builder,
        dead_code_report=run.dead_code_report,
        changed_count=len(changed_paths),
        git_files=len(run.persisted_git_meta or {}),
        elapsed=time.monotonic() - run.start,
        degraded=run.degraded,
        pages_rendered=len(pages.pages),
        template_wiki=pages.docs_mode == "deterministic" and not pages.docs_deferred,
        changed_paths=changed_paths,
        upgrade_command=upgrade_command(load_state(run.repo_path).get("index_scope")),
        ladder_step=_ladder_step(run.repo_path),
        steps=run.timings.totals,
        graph_update=getattr(run.graph_builder, "incremental_graph_decision", None),
    )


def _finish_run(run: UpdateRun) -> None:
    """Store the timings of the whole run and show its panel, now nothing is left to wait for."""
    if run.show_completion is None:
        return
    run.timings.stop("run")
    _record_timings(run.repo_path, run.timings)
    run.show_completion()


def _persisted_changed_paths(run: UpdateRun) -> list[str]:
    if run.config.traversal_changed:
        return [pf.file_info.path for pf in run.parsed_files]
    return persisted_paths(run.file_diffs, run.graph_builder)


def _render_template_pages(opts: UpdateOptions, run: UpdateRun, out: _TemplatePages) -> None:
    from .deterministic import (
        load_prior_page_ids,
        model_wrote_pages,
        persist_deterministic_pages,
    )

    _stage(run, "generate")
    if run.knowledge_graph_outdated:
        give_up_wiki_refresh(run)  # the pages would miss their layers
    full_scope = run.whole_wiki
    with timed(run.timings, "render.prior_pages"):
        prior_ids = load_prior_page_ids(
            run.repo_path, content_paths=None if full_scope else run.affected.regenerate
        )

    degraded = run.degraded
    degraded_before_render = len(degraded)
    unread = False
    if full_scope and not prior_ids and not run.user_asked_for_wiki:
        # Unread is not empty: a page a model wrote would be replaced.
        unread = run_async(model_wrote_pages(run.repo_path)) is not False
        if unread:
            degraded.append("The stored pages could not be read; the next update writes the wiki.")
    with timed(run.timings, "render"):
        if not unread:
            out.pages = _render_template_page_set(opts, run, out, prior_ids, full_scope)
        if not out.pages and run.wiki_refresh:
            # The changed files' pages must not wait for a wiki that cannot be rendered.
            give_up_wiki_refresh(run)
            full_scope = run.whole_wiki
            if not full_scope:
                prior_ids = load_prior_page_ids(
                    run.repo_path, content_paths=run.affected.regenerate
                )
                out.pages = _render_template_page_set(opts, run, out, prior_ids, False)
    out.renderer_render_ok = not (run.renderer_changed or run.wiki_rebuild) or (
        bool(out.pages)
        and len(degraded) == degraded_before_render
        # Rendered without layers: the next run renders the wiki again.
        and not run.knowledge_graph_outdated
    )
    out.whole_wiki_written = (
        full_scope and bool(out.pages) and not run.knowledge_graph_outdated
    )
    if run.config.generation_changed and len(degraded) > degraded_before_render:
        raise RuntimeError(
            "Page generation for the whole wiki failed; the previous "
            "state was retained so the next update retries."
        )

    if out.pages:
        # Before the pages are stored: a run stopped in between is still owed them.
        # A config run embeds after the store, which settles them again.
        if out.render_stats.get("unembedded") or run.config.generation_changed:
            _owe_vectors(run, out.pages, silent=run.config.generation_changed)
        # Its own session, so its own timing row.
        with timed(run.timings, "render.persist"):
            run.state["total_pages"] = persist_deterministic_pages(
                repo_path=run.repo_path,
                generated_pages=out.pages,
                # Cascade-reached pages the render did not touch.
                decay_paths=run.affected.decay_only,
                degraded=degraded,
            )
        console.print(
            f"  [green]✓[/green] Rebuilt [bold]{len(out.pages):,}[/bold] "
            "documentation pages from code"
        )


def _owe_vectors(
    run: UpdateRun, pages: list, prior: dict | None = None, *, silent: bool = False
) -> None:
    """Record *pages* as owed over a real embedder's vectors, which stay as they are."""
    from repowise.cli.providers.vector_store import say_vectors_kept
    from repowise.core.persistence.vector_store.numpy_store import vectors_dir

    from .owed_vectors import holds_real_vectors, owe_vectors
    from .page_generation import _load_prior_pages

    if not holds_real_vectors(run.repo_path):
        return
    owe_vectors(run.repo_path, pages, _load_prior_pages(run) if prior is None else prior)
    if not silent:
        say_vectors_kept(vectors_dir(run.repo_path))


def _render_template_page_set(
    opts: UpdateOptions, run: UpdateRun, out: _TemplatePages, prior_ids, full_scope: bool
) -> list:
    from .deterministic import (
        pages_to_keep,
        regenerate_deterministic_page_ids,
        regenerate_deterministic_pages,
        whole_render_prior,
    )

    assert run.config is not None
    kg_data = run.kg_data
    kept: set[str] = set()
    if full_scope:
        if not run.user_asked_for_wiki:
            kept = pages_to_keep(prior_ids, (fd.path for fd in run.file_diffs))
        prior_ids = whole_render_prior(prior_ids, kept)
    pages = regenerate_deterministic_pages(
        repo_path=run.repo_path,
        parsed_files=run.parsed_files,
        source_map=run.source_map,
        graph_builder=run.graph_builder,
        repo_structure=run.repo_structure,
        git_meta_map=run.render_git_meta,
        regenerate_paths=run.affected.regenerate,
        cfg=run.cfg,
        concurrency=opts.concurrency,
        degraded=run.degraded,
        # `init` writes its pages without one, and an update's covers part of the code.
        dead_code_report=None if full_scope else run.dead_code_report,
        prior_page_ids=prior_ids,
        full_scope=full_scope,
        kept_page_ids=kept,
        kg_data=kg_data,
        stats_out=out.render_stats,
        # Config persistence embeds the finalized pages (_embed_config_pages),
        # so a config run does not embed them twice here.
        embed_during_generation=not run.config.generation_changed,
    )
    structure_ids = set() if full_scope else structure_ids_to_render(run, prior_ids)
    if structure_ids:
        pages.extend(
            regenerate_deterministic_page_ids(
                repo_path=run.repo_path,
                parsed_files=run.parsed_files,
                source_map=run.source_map,
                graph_builder=run.graph_builder,
                repo_structure=run.repo_structure,
                git_meta_map=run.render_git_meta,
                git_decay_map=run.git_decay_map,
                page_ids=structure_ids,
                cfg=run.cfg,
                concurrency=opts.concurrency,
                degraded=run.degraded,
                dead_code_report=run.dead_code_report,
                prior_page_ids=prior_ids,
                kg_data=kg_data,
                stats_out=out.render_stats,
                # Same as above: a failed embed here would also land in
                # ``degraded`` and abort a config run before anything is saved.
                embed_during_generation=not run.config.generation_changed,
            )
        )
    return pages


def _persist_index_only(run: UpdateRun, pages: _TemplatePages) -> None:
    config = run.config
    assert config is not None
    template_wiki = pages.docs_mode == "deterministic"
    persisted_changed_paths = _persisted_changed_paths(run)
    config_vector_store = _config_vector_store(run, pages)
    # Render-time embedding is off on a config run, so any count is the re-embed's.
    config_embed_failed = config.generation_changed and (
        _store_left_behind(pages.render_stats, config_vector_store)
        or (not run.index_lost and _waits_for_another_model(run))
    )
    if template_wiki and pages.renderer_render_ok:
        record_wiki_rebuilt(run)
    if template_wiki:
        record_wiki_refresh(
            run,
            written=pages.whole_wiki_written,
            failed_pages=pages.render_stats.get("failed_pages", 0),
            rescores=_full_rescore_this_run(run),
        )
    _persist_index_only_update(
        run.repo_path,
        run.graph_builder,
        run.persisted_git_meta,
        run.dead_code_report,
        run.partial_health_report,
        run.state,
        run.head,
        persisted_changed_paths,
        doc_drift_report=run.doc_drift_report,
        file_diffs=run.file_diffs,
        knowledge_graph_result=run.knowledge_graph_result,
        parsed_files=run.parsed_files,
        source_map=run.source_map,
        degraded=run.degraded,
        # The repo's docs mode, not this run's page count.
        template_wiki=template_wiki and not pages.docs_deferred,
        pages_rendered=len(pages.pages),
        git_decay_map=run.git_decay_map,
        exclude_patterns=run.exclude_patterns,
        head_ts=run.head_ts,
        force_full_rescore=config.health_changed,
        left_out_health=run.left_out_health,
        full_git_summary=(run.full_git_summaries[0] if run.full_git_summaries else None),
        unchecked_repair=run.unchecked_repair,
        content_snapshot=run.content_snapshot,
        content_docs_pending=pages.docs_mode == "llm" and not pages.docs_deferred,
        dead_code_failed=run.dead_code_failed,
        health_failed=run.health_failed,
        record_reads=partial(_record_uncommitted_reads, run),
        # Only a history-window change invalidates mined decisions.
        history_window_changed=config.git_changed,
        reconcile_full_scope=config.traversal_changed,
        full_generation_page_ids=_full_generation_page_ids(run, pages, template_wiki),
        stamp_renderer=pages.renderer_render_ok,
        stamp_languages=not run.language_check_failed,
        dependency_fingerprints=config.curr_dependency_fps,
        vector_store=config_vector_store,
        require_config_rebuild_success=config.rebuild_required,
        deferred_page_scope=(
            ("all" if run.full_generation else "template" if run.renderer_changed else "changed")
            if pages.docs_deferred
            else None
        ),
        deferred_page_paths=(
            list(dict.fromkeys([*run.affected.regenerate, *run.affected.decay_only]))
            if pages.docs_deferred
            else None
        ),
        # A deferred-docs run still finished the traversal, git and health
        # work the config edit asked for; only the generation bucket stays
        # stale, so the next run re-renders pages without re-indexing (#5944).
        stale_config_buckets=(
            ("generation",)
            if config.generation_changed and (pages.docs_deferred or config_embed_failed)
            else ()
        ),
        # Kept, the next update reads the config as changed and embeds again,
        # while this run's sync and other work are still saved.
        retain_config_fingerprint=config_embed_failed,
        timings=run.timings,
    )


def _config_vector_store(run: UpdateRun, pages: _TemplatePages):
    """The vector store a config-driven rebuild writes to, or None without one."""
    config = run.config
    if pages.docs_deferred:
        return None
    if not (config.traversal_changed or config.generation_changed):
        return None
    if run.index_lost:
        # Real vectors stay: their changed pages are owed to the next update.
        pages.render_stats["unembedded"] = True
        return None
    vector_store = _build_update_vector_store(
        run.repo_path,
        run.cfg,
        run.degraded,
        required=_vector_refresh_required(run),
    )
    if vector_store is None:
        pages.render_stats["unembedded"] = True
    if config.generation_changed and pages.pages and vector_store is not None:
        _replace_changed_model(run, vector_store)
        outcome = _embed_config_pages(vector_store, pages.pages)
        # The render step embeds a subset of these pages (structure pages),
        # so take the larger count rather than the sum. The run then exits through
        # _settle_embeddings once the index and state are saved.
        stats = pages.render_stats
        lost = {"failed": len(outcome.failed), "refused": len(outcome.refused_ids)}
        for kind, count in lost.items():
            key = f"embed_{kind}_pages"
            stats[key] = max(stats.get(key, 0), count)
        stats["embed_error_type"] = stats.get("embed_error_type") or outcome.error_type
    return vector_store


def _store_left_behind(stats: dict[str, Any], store: Any) -> bool:
    """Whether a failed re-embed left the store on the vectors of the earlier config.

    Once it holds the new model's, the pages still missing are recorded as owed
    and later updates embed only those, not the whole wiki again.
    """
    return bool(stats.get("embed_failed_pages")) and not (
        store is not None and run_async(store.holds_current_vectors())
    )


def _full_generation_page_ids(
    run: UpdateRun, pages: _TemplatePages, template_wiki: bool
) -> set[str] | None:
    """Page ids of a complete template render, which retires every page outside it."""
    full_render = run.config.generation_changed or (
        (run.renderer_changed or run.wiki_rebuild) and pages.renderer_render_ok
    )
    full_render = full_render or (run.wiki_refresh and pages.whole_wiki_written)
    # A page that failed to render keeps its stored version, so nothing retires.
    if pages.render_stats.get("failed_pages"):
        return None
    if template_wiki and full_render and not pages.docs_deferred:
        kept = pages.render_stats.get("kept_page_ids", set())
        return {page.page_id for page in pages.pages} | kept
    return None


def _embed_config_pages(vector_store, pages: list) -> EmbedOutcome:
    """Re-embed every page a config change re-rendered.

    A failure here is reported like any other failed embed rather than
    aborting the run: the graph, pages and sync pointer still land. Aborting
    kept the sync pointer behind, so a broken embedder failed every later
    update the same way.
    """
    from rich.markup import escape

    from repowise.core.persistence.vector_store import embed_item, embed_pages

    embed_items = [
        item
        for page in pages
        if (
            item := embed_item(
                page.page_id,
                title=page.title,
                page_type=page.page_type,
                target_path=page.target_path,
                summary=page.summary,
                content=page.content,
                page_metadata=page.metadata,
                digest=page.digest,
            )
        )
        is not None
    ]
    outcome = run_async(embed_pages(vector_store, embed_items))
    for message in outcome.warnings():
        warn(escape(message))
    return outcome


def _docs_update(opts: UpdateOptions, run: UpdateRun) -> UpdateOutcome:
    """Model-backed update: save the index, then decisions, pages, and save those."""
    repo_path = run.repo_path
    prior = dict(run.state)
    # Before the provider, so a missing key or a stopped model run costs no index.
    index = _save_index(run)
    # Not kept for the contracts: the model may write pages for hours first.
    run.graph_builder.stored_symbols = None
    docs = _start_docs_pass(opts, run)
    docs.index = index
    docs.failed_steps = index.failed_steps
    run_decision_passes(opts, run, docs)
    generate_pages(opts, run, docs)
    render_stale_structure(opts, run, docs)
    if docs.decision_vector_store is None:
        docs.full_stats["unembedded"] = True
        _owe_vectors(run, docs.generated_pages, docs.prior_pages)

    from repowise.cli.providers import flush_cost_tracker

    # Cost rows go through their own connection, so before the docs write.
    flush_cost_tracker(docs.cost_tracker)
    _enrich_knowledge_graph(run, docs)
    _persist_docs(run, docs)

    if run.full_git_summaries:
        _stamp_git_history(run.state, run.full_git_summaries[0], docs.failed_steps)
    if docs.failed_steps:
        from .persistence import record_repair_marker

        # With the first save below, whose ``graph_update`` record says the graph was
        # built: what reads the state next must see that it was not all stored.
        record_repair_marker(run.state, prior, docs.failed_steps)
    elif opts.since is None and run.unchecked_repair is None:
        run.state.pop("pending_repair", None)
    # Saved before the editor files quote it.
    _stamp_scope(repo_path, run.state, docs.failed_steps)
    stamp_file_page_scope(
        repo_path, run.state, run.parsed_files, run.graph_builder, run.persisted_git_meta
    )
    save_state(repo_path, run.state)
    _finish_outcome(
        repo_path,
        opts.agents_md,
        run.degraded,
        timings=run.timings,
        walked=tree_of_build(run.graph_builder, run.source_map),
    )
    _save_docs_state(run, docs)

    # ``_save_docs_state`` closed ``run``; what follows counts as well.
    run.timings.start("run")
    # A pending marker is kept only when it names a newer commit.
    consume_update_pending(repo_path, run.head)
    if not opts.skip_cross_repo_hooks:
        _run_cross_repo_hooks(run)
    return _report_docs_outcome(opts, run, docs)


def _covered_paths(run: UpdateRun) -> list[str]:
    """The files this run writes rows for: a config scope change re-covers every one."""
    if run.config.traversal_changed:
        return [parsed.file_info.path for parsed in run.parsed_files]
    return persisted_paths(run.file_diffs, run.graph_builder)


def _summary_sources(run: UpdateRun) -> list[str]:
    """A file rewrite can remove a name still used by the pages above it.

    Feed both writes the same cascade seeds. The index write marks summaries
    pending before generation; the docs write keeps only unwritten ones stale.
    A rename also appears in the symbol diff as a removal and an addition.
    """
    rewritten = set(run.affected.regenerate)
    removed = [
        diff.path
        for diff in run.file_diffs
        if diff.path in rewritten and diff.symbol_diff and diff.symbol_diff.removed
    ]
    return [*run.affected.decay_only, *removed]


def _record_uncommitted_reads(run: UpdateRun, failed_steps: list[str]) -> None:
    if run.redone_paths is not None:
        reads = uncommitted_reads(
            run.state, run.detector, run.redone_paths, failed=bool(failed_steps)
        )
        store_reads(run.state, reads)


def _save_index(run: UpdateRun) -> IndexSave:
    """Commit the rebuilt index, its re-scores and its sync pointer.

    One short transaction before the first model call: held open across
    generation it would block every write a model call makes.
    """
    from .full_persist import IndexSave, save_index
    from .persistence import save_index_state

    write = IndexSave(
        repo_path=run.repo_path,
        graph_builder=run.graph_builder,
        git_meta_map=run.persisted_git_meta,
        dead_code_report=run.dead_code_report,
        dead_code_failed=run.dead_code_failed,
        health_failed=run.health_failed,
        left_out=run.left_out_health,
        partial_health_report=run.partial_health_report,
        doc_drift_report=run.doc_drift_report,
        file_diffs=run.file_diffs,
        changed_paths=_covered_paths(run),
        parsed_files=run.parsed_files,
        source_map=run.source_map,
        git_decay_map=run.git_decay_map,
        full_git_summary=(run.full_git_summaries[0] if run.full_git_summaries else None),
        history_window_changed=run.config.git_changed,
        reconcile_full_scope=run.config.traversal_changed,
        rewritten_paths=run.affected.regenerate,
        decayed_paths=_summary_sources(run),
        require_config_rebuild_success=run.config.rebuild_required,
        log=console.print,
        degraded=run.degraded,
        failed_steps=[],
        timings=run.timings,
    )
    _stage(run, "persist")
    # On the stored state now, and on the run's for every later save of it.
    stored = load_state(run.repo_path)
    for state in (stored, run.state):
        # A repair's own files stay with its marker: here they would ask for pages.
        record_index_ahead(state, own_diffs(run), run.config.curr_dependency_fps)
    save_state(run.repo_path, stored)
    write_began = datetime.now(UTC)
    with _errors_reported(run):
        run_async(save_index(write))
    _rescore_after_persist(run, write.failed_steps, write_began)
    # The write above only rescanned the changed files.
    if run.scanner_changed:
        with timed(run.timings, "security_rescan"):
            rescan_security_if_changed(
                run.repo_path,
                run.state,
                run.exclude_patterns,
                parsed_files=run.parsed_files,
                source_map=run.source_map,
            )
    _record_uncommitted_reads(run, write.failed_steps)
    save_index_state(run, write.failed_steps)
    return write


def _start_docs_pass(opts: UpdateOptions, run: UpdateRun) -> DocsPass:
    """Generation config, the provider (prompting when allowed) and its cost tracker."""
    # Imported here so index-only updates never pay for the generation layer.
    from repowise.core.generation import GenerationConfig

    cfg = run.cfg
    generation_changed = run.config.generation_changed
    full_generation = run.full_generation
    language = cfg.get("language", "en")
    enable_onboarding_cfg = flag(cfg.get("enable_onboarding"), True)
    config = GenerationConfig.from_repo_config(
        cfg,
        max_concurrency=opts.concurrency,
        language=language,
        reasoning=resolve_reasoning(opts.reasoning, cfg),
        enable_onboarding=enable_onboarding_cfg,
        wiki_style=cfg.get("wiki_style", "comprehensive"),
        cache_enabled=not generation_changed,
        # Levels 3+ describe the whole repo; a changed-file slice would truncate them.
        file_pages_only=not full_generation,
    )

    # Prompts for a provider only in an interactive terminal.
    provider = resolve_provider_or_prompt(
        opts.provider_name,
        opts.model,
        run.repo_path,
        reasoning=opts.reasoning,
        interactive=_docs_provider_prompt_allowed(run.emitter),
        # --yes answers no questions: no package installed, no address confirmed.
        ask=not opts.yes,
    )

    # Persist this update's model spend to llm_costs, as init does.
    from repowise.cli.providers import build_cost_tracker

    cost_tracker = build_cost_tracker(
        run.repo_path, run.repo_path.name, no_cost_tracking=opts.no_cost_tracking
    )
    provider._cost_tracker = cost_tracker
    return DocsPass(config=config, provider=provider, cost_tracker=cost_tracker)


def _apply_page_summaries(run: UpdateRun, docs: DocsPass) -> None:
    """Same graph shape: the layers stand, so only this run's pages reach the KG.

    No model call. The stored artifact stands in when the refresh moved no node,
    and it is published only if a page changed a summary.
    """
    from repowise.core.analysis.knowledge_graph import KnowledgeGraphResult
    from repowise.core.generation.knowledge_graph import finalize_knowledge_graph

    kg = run.knowledge_graph_result
    if kg is None:
        if not docs.generated_pages:
            return
        kg = KnowledgeGraphResult.from_file(run.repo_path / ".repowise" / "knowledge-graph.json")
        if kg is None:
            return
        kg.fingerprint = (run.state.get("knowledge_graph") or {}).get("fingerprint") or ""
    before = [n.get("summary") for n in kg.nodes]
    kg = finalize_knowledge_graph(kg, kg.layers, kg.tour, docs.generated_pages)
    if run.knowledge_graph_result is not None or before != [n.get("summary") for n in kg.nodes]:
        run.knowledge_graph_result = kg


def _enrich_knowledge_graph(run: UpdateRun, docs: DocsPass) -> None:
    """Model enrichment of a refreshed KG (layer names, summaries), as init does."""
    # Also runs on a builder-version bump with an unchanged graph: restored layer
    # names were written against the old layers.
    if run.knowledge_graph_shape_unchanged:
        _apply_page_summaries(run, docs)
        return
    kg = run.knowledge_graph_result
    if kg is None:
        return
    try:
        from repowise.core.generation.knowledge_graph import enrich_knowledge_graph

        with timed(run.timings, "knowledge_graph.enrich"):
            run.knowledge_graph_result = run_async(
                enrich_knowledge_graph(
                    kg_skeleton=kg,
                    llm_client=docs.provider,
                    graph_builder=run.graph_builder,
                    repo_structure=run.repo_structure,
                    tech_stack=kg.project.get("tech_stack", []),
                    generated_pages=docs.generated_pages,
                    reasoning=docs.config.reasoning,
                )
            )
    except Exception as exc:
        console.print(f"[yellow]Knowledge-graph enrichment skipped: {exc}[/yellow]")
        run.degraded.append(f"Knowledge-graph enrichment: {exc}")


def _persist_docs(run: UpdateRun, docs: DocsPass) -> None:
    """Persist in one transaction: pages fail loudly, derived layers degrade."""
    from .full_persist import DocsSave, save_docs

    write = DocsSave(
        repo_path=run.repo_path,
        repo_name=run.repo_path.name,
        generated_pages=docs.generated_pages,
        pending_page_ids=[
            page_id
            for page_id in docs.index.pending_page_ids
            if page_id not in docs.failed_page_ids
        ],
        captured_shas=docs.index.captured_shas,
        # Again: only this write has the configured store, the index write no
        # more than the one on disk.
        vector_cleanup_ids=set(docs.index.vector_cleanup_ids),
        file_diffs=run.file_diffs,
        git_meta_map=run.persisted_git_meta,
        changed_paths=_covered_paths(run),
        new_decision_markers=[*docs.new_decision_markers, *docs.session_decisions],
        decision_vector_store=docs.decision_vector_store,
        provider=docs.provider,
        graph_builder=run.graph_builder,
        knowledge_graph_result=run.knowledge_graph_result,
        decay_paths=docs.index.decayed_paths,
        parsed_files=run.parsed_files,
        source_map=run.source_map,
        reconcile_full_generation=run.full_generation,
        full_generation_page_ids=(
            {page.page_id for page in docs.generated_pages} if run.full_generation else None
        ),
        require_config_rebuild_success=run.config.rebuild_required,
        # Only a full re-mine replaces the mined history records; without
        # one (update mining off) they are kept as they are.
        require_decision_persist_success=docs.git_history_remined,
        log=console.print,
        degraded=run.degraded,
        failed_steps=docs.failed_steps,
        timings=run.timings,
    )
    _stage(run, "persist")
    with _errors_reported(run), timed(run.timings, "persist"):
        docs.db_total_pages = run_async(save_docs(write))


def _full_rescore_this_run(run: UpdateRun) -> bool:
    """Whether this update re-scores every file: weekly, or forced by a config or parser
    change, or by coverage added without a commit."""
    from .persistence import full_rescore_due

    return bool(
        run.config.health_changed
        or run.extraction_changed
        or run.coverage_unread
        or full_rescore_due(run.state, run.head_ts)
    )


def _rescore_after_persist(
    run: UpdateRun, failed_steps: list[str], write_began: datetime
) -> None:
    """Re-score every file off this run's graph: weekly, or forced by a config or parser change."""
    from repowise.core.analysis.health import HEALTH_ANALYZER_VERSION
    from repowise.core.pipeline.incremental.repair import settle_health

    from .persistence import run_decay_health_rescore

    health_changed = run.config.health_changed
    rescored = False
    left_out = run.left_out_health
    if left_out is not None or _full_rescore_this_run(run):
        with timed(run.timings, "rescore"):
            rescored = run_decay_health_rescore(
                run.repo_path,
                run.graph_builder,
                run.parsed_files,
                run.exclude_patterns,
                timings=run.timings,
                rewrite_since=write_began,
                left_out=left_out,
                failed_steps=failed_steps,
                degraded=run.degraded,
                state=run.state,
            )
    # Scored over git rows that did not land: not stamped, so the next update
    # re-scores after the repair.
    if rescored and "Git persist" not in failed_steps:
        # No timestamp (git unavailable): keep the existing stamp.
        if run.head_ts is not None:
            run.state["last_full_rescore_at"] = run.head_ts
        run.state["health_analyzer_version"] = HEALTH_ANALYZER_VERSION
        settle_health(failed_steps)
    if health_changed and not rescored:
        raise RuntimeError(
            "Configuration-triggered health re-score failed; the previous "
            "fingerprint was retained so the next update retries."
        )


def _save_docs_state(run: UpdateRun, docs: DocsPass) -> None:
    """Write the run's state, holding both sync pointers if pruning stopped."""
    from repowise.cli.helpers import config_fingerprint

    repo_path, state, head = run.repo_path, run.state, run.head
    if run.knowledge_graph_result is not None:
        _export_knowledge_graph(run)

    # ``_docs_update`` recorded or cleared the marker, before the pointer moves here.
    clear_prune_refusal(state, repo_path)
    if docs.failed_steps:
        # A failed render retries at this commit.
        state.pop(STALE_PAGES_PLANNED_KEY, None)
        console.print(
            "[yellow]Some data for this commit range was not persisted; "
            "the next update will re-cover it.[/yellow]"
        )

    # Never write a null pointer over a commit. A content-synced run that failed a
    # step keeps its null pointer, so the next update diffs the same files again.
    if head and not (run.content_snapshot is not None and docs.failed_steps):
        state["last_sync_commit"] = head
        state["last_docs_commit"] = head
    # After a failed step only a repair range is left, which names neither files that
    # went back since an earlier stopped run nor files without a commit.
    if not docs.failed_steps or (run.index_ahead is None and run.content_snapshot is None):
        clear_index_ahead(state)
    # The DB total; regeneration upserts existing pages.
    state["total_pages"] = docs.db_total_pages
    record_wiki_rebuilt(run, clean=not docs.failed_steps)
    # As on the index-only path.
    config_embed_failed = (
        run.config.traversal_changed or run.config.generation_changed
    ) and _store_left_behind(docs.full_stats, docs.decision_vector_store)
    if not config_embed_failed:
        state["config_fingerprint"] = config_fingerprint(repo_path)
    state["config_dependency_fingerprints"] = retain_stale_buckets(
        state.get("config_dependency_fingerprints"),
        run.config.curr_dependency_fps,
        ("generation",) if config_embed_failed else (),
    )
    if not run.knowledge_graph_outdated:
        # Pages rendered without their layers do not settle a renderer change.
        state["renderer_fingerprint"] = _current_renderer_fingerprint(repo_path)
    if not docs.failed_steps:
        # A run that left work behind keeps the old stamps, so the next update
        # re-reads the files an extractor or language change moved.
        stamp_extractor_claims(state)
        if not run.language_check_failed:
            stamp_supported_extensions(state)
    # Closed at the state write, as on the index-only path.
    run.timings.stop("run")
    stamp_timings(
        state,
        run.timings.totals,
        run.timings.cpu_totals,
        pages_rendered=len(docs.generated_pages),
    )
    save_state(repo_path, state)
    _advance_content_baseline(run, clean=not docs.failed_steps)


def _export_knowledge_graph(run: UpdateRun) -> None:
    try:
        from repowise.cli.state_persistence import build_kg_state, save_knowledge_graph_json

        save_knowledge_graph_json(run.repo_path, run.knowledge_graph_result)
        run.state["knowledge_graph"] = build_kg_state(run.knowledge_graph_result)
    except Exception as exc:
        console.print(f"[yellow]Knowledge-graph export skipped: {exc}[/yellow]")
        run.degraded.append(f"Knowledge-graph export: {exc}")


def _run_cross_repo_hooks(run: UpdateRun) -> None:
    """Rebuild the cross-repo layer when this repo is a workspace member."""
    try:
        ws_root = find_workspace_root(run.repo_path)
        if ws_root is not None:
            from repowise.cli.commands.workspace_cmd._shared import print_pattern_changes
            from repowise.core.workspace import WorkspaceConfig
            from repowise.core.workspace.update import run_cross_repo_hooks

            ws_config = WorkspaceConfig.load(ws_root)
            alias = _workspace_alias(ws_root, ws_config, run.repo_path)
            if alias and len(ws_config.repos) >= 2:
                console.print("Running cross-repo analysis...")
                run_async(run_cross_repo_hooks(ws_config, ws_root, [alias]))
                console.print("[green]Cross-repo analysis updated.[/green]")
                print_pattern_changes(ws_root)
    except Exception as exc:
        # Never fails the update, but is not reported as clean either.
        run.degraded.append(f"Cross-repo analysis: {exc}")


def _workspace_alias(ws_root: Path, ws_config: Any, repo_path: Path) -> str | None:
    """This repo's alias in the workspace config, or None when it is not listed."""
    repo_abs = repo_path.resolve()
    for entry in ws_config.repos:
        if (ws_root / entry.path).resolve() == repo_abs:
            return entry.alias
    return None


def _sync_workspace_entry(repo_path: Path, *, holding_lock: bool = False) -> None:
    """Carry a workspace member's new commit into ``.repowise-workspace.yaml``.

    A whole-workspace update stamps each member it syncs. An update of one
    member, run inside it or with ``--repo``, left the config on the old commit,
    and doctor reported that as drift. Best-effort: the config mirrors
    ``state.json``, and the next workspace command reconciles it anyway.

    The config is workspace state (#5341): a run that does not already hold
    the workspace lock takes it for the write, and skips the write while a
    workspace update holds it, since that update syncs every member's state.
    """
    from repowise.core.update_lock import update_workspace_lock

    ws_root = find_workspace_root(repo_path)
    if ws_root is None:
        return
    if not holding_lock and update_workspace_lock(ws_root) is not None:
        log.debug("workspace_entry_sync_skipped", reason="workspace lock held")
        return
    try:
        from repowise.core.workspace import WorkspaceConfig
        from repowise.core.workspace.update import sync_workspace_state_from_disk

        sync_workspace_state_from_disk(ws_root, WorkspaceConfig.load(ws_root))
    except Exception as exc:
        log.debug("workspace_entry_sync_skipped", error=str(exc))
    finally:
        if not holding_lock:
            release_own_workspace_lock(ws_root)


def _report_docs_outcome(opts: UpdateOptions, run: UpdateRun, docs: DocsPass) -> UpdateOutcome:
    """Record the outcome and settle the vectors; the panel follows, or the JSON ``done`` event."""
    _record_update_outcome(
        index_only=False,
        changed_count=len(run.file_diffs),
        provider=docs.provider,
        generated_pages=docs.generated_pages,
    )

    run.show_completion = partial(_show_docs_panel, opts, run, docs)
    _settle_embeddings(run, docs.full_stats)
    return _emit_done(
        run,
        UpdateOutcome.REGENERATED,
        pages_generated=len(docs.generated_pages),
        cost_usd=docs.cost_tracker.session_cost,
        degraded=run.degraded,
    )


def _show_docs_panel(opts: UpdateOptions, run: UpdateRun, docs: DocsPass) -> None:
    if run.emitter is not None:
        return
    elapsed = time.monotonic() - run.start
    show_full_completion(
        generated_pages=docs.generated_pages,
        decay_count=len(run.affected.decay_only),
        decisions_changed=(
            len(docs.new_decision_markers) + len(docs.session_decisions) + docs.decisions_evolved
        ),
        provider=docs.provider,
        cost=docs.cost_tracker.session_cost,
        tokens=docs.cost_tracker.session_tokens,
        elapsed=elapsed,
        degraded=run.degraded,
        ladder_step=_ladder_step(run.repo_path),
        steps=run.timings.totals,
        graph_update=getattr(run.graph_builder, "incremental_graph_decision", None),
    )
    _render_update_report(
        docs.generated_pages, run.affected, docs.new_decision_markers, elapsed, detail=opts.verbose
    )


def run_update(
    path: str | None,
    provider_name: str | None = None,
    model: str | None = None,
    since: str | None = None,
    reasoning: str | None = None,
    cascade_budget: int | None = None,
    dry_run: bool = False,
    workspace: bool = False,
    no_workspace: bool = False,
    repo_alias: str | None = None,
    index_only: bool = False,
    docs_flag: bool | None = None,
    full: bool = False,
    yes: bool = False,
    agents_md: bool | None = None,
    concurrency: int = 10,
    no_cost_tracking: bool = False,
    verbose: bool = False,
    progress: str = "rich",
    skip_cross_repo_hooks: bool = False,
    include_working_tree: bool = False,
    defer_docs: bool = False,
    refresh_git: bool = False,
) -> UpdateOutcome:
    """Incrementally update wiki pages for files changed since last sync.

    If `since` is None, the base commit is read from state.json's last_sync_commit.

    ``skip_cross_repo_hooks`` is set only by the workspace docs flow, which
    calls this per repo and then runs the cross-repo hooks once over every
    updated repo instead of once per repo.

    ``include_working_tree`` folds uncommitted work (staged, unstaged and
    untracked) into the change set on top of the commit range. Off by default,
    because every other caller is anchored to a commit — the post-commit hook,
    a webhook, a manual sync — and indexing a half-finished edit under those is
    not what the user asked for. ``repowise watch`` sets it: watching for file
    saves and then only ever diffing commit-to-commit is what made the watcher
    a no-op until you committed. ``repowise update --working-tree`` sets it on
    request.
    """
    opts = UpdateOptions(
        path=path,
        provider_name=provider_name,
        model=model,
        since=since,
        reasoning=reasoning,
        cascade_budget=cascade_budget,
        dry_run=dry_run,
        workspace=workspace,
        no_workspace=no_workspace,
        repo_alias=repo_alias,
        index_only=index_only,
        docs_flag=docs_flag,
        full=full,
        yes=yes,
        agents_md=agents_md,
        concurrency=concurrency,
        no_cost_tracking=no_cost_tracking,
        verbose=verbose,
        progress=progress,
        skip_cross_repo_hooks=skip_cross_repo_hooks,
        include_working_tree=include_working_tree,
        defer_docs=defer_docs,
        refresh_git=refresh_git,
    )
    _validate_update_options(opts)
    from repowise.cli.providers.vector_store import warn_truncated_embed_pages
    from repowise.core.persistence.vector_store import reset_truncated_embed_count

    reset_truncated_embed_count()
    run = _start_run(opts)
    target = _resolve_target(opts)
    try:
        if target.is_workspace:
            return _update_workspace_target(opts, run, target)

        # --- Single-repo path from here on. ---
        repo_path = target.repo_path
        assert repo_path is not None  # single mode always sets repo_path
        refuse_user_config_root(repo_path)
        run.repo_path = repo_path
        from repowise.cli.commands.sources_cmd import sync_after_update

        if not opts.dry_run:
            with timed(run.timings, "sources"):
                sync_after_update(run.repo_path, before=True)
        try:
            outcome = _update_single_repo(opts, run)
            if not opts.dry_run and outcome in (UpdateOutcome.REGENERATED, UpdateOutcome.NOOP):
                with timed(run.timings, "sources"):
                    sync_after_update(run.repo_path)
                _sync_workspace_entry(
                    run.repo_path, holding_lock=run.workspace_lock_root is not None
                )
        except click.ClickException:
            _finish_run(run)  # The index was saved; only its search vectors failed.
            raise
        finally:
            # Only a lock this call took: a deferred call leaves the holder's.
            if run.workspace_lock_root is not None:
                release_own_workspace_lock(run.workspace_lock_root)
        _finish_run(run)
        return outcome
    finally:
        if not opts.dry_run:
            warn_truncated_embed_pages()


def _update_single_repo(opts: UpdateOptions, run: UpdateRun) -> UpdateOutcome:
    """The single-repo update, from preparing the checkout to the outcome."""
    # Only --since can start from nothing.
    if _prepare_repo(run.repo_path, dry_run=opts.dry_run, creates=opts.since is not None):
        # The cost of a --full catch-up is planned from the copied index, which
        # a dry run does not make, so it is named rather than priced.
        then = (
            "then rebuilt in full, pages written by a model included"
            if opts.full
            else "then caught up"
        )
        console.print(
            f"[yellow]Dry run: this worktree's index would be copied from its base "
            f"checkout and {then}. No changes made.[/yellow]"
        )
        return _emit_done(run, UpdateOutcome.DRY_RUN)
    if not opts.dry_run:
        # A moved or copied checkout still names its old path; adopt the store's
        # only row before any write keys on the new one and adds a second row.
        run_async(adopt_moved_repo_best_effort(run.repo_path))

    # --full reuses the persisted graph instead of diffing changed files.
    if opts.full:
        return _full_upgrade(opts, run)
    _load_sync_base(opts, run)
    _check_config_and_renderer(run)
    if run.index_lost:
        from .lost_base import rebuild_everything

        if opts.dry_run:
            console.print("[yellow]Dry run: the index would be rebuilt. No changes made.[/yellow]")
            return _emit_done(run, UpdateOutcome.DRY_RUN)
        opts = rebuild_everything(opts, run)
    if not opts.defer_docs:
        resolve_wiki_rebuild(opts, run)
    _collect_working_tree(opts, run)
    _repair_before_detection(opts, run)
    _assess_staleness(opts, run)
    if opts.refresh_git and opts.dry_run:
        console.print("[yellow]Dry run: Git history would be re-read. No changes made.[/yellow]")
        return _emit_done(run, UpdateOutcome.DRY_RUN)
    if run.git_is_current and not (
        run.stale_db_paths or run.stale_deterministic_ids or run.fill_file_pages
    ):
        return _already_up_to_date(opts, run)
    return _update_changed_files(opts, run)


def _index_moved_ahead(run: UpdateRun) -> bool:
    """Whether another docs update stopped since this run read the state.

    One that finished is no reason to wait: this run re-reads what it had left.
    """
    docs = not (run.index_only or run.defer_docs)
    ahead = read_index_ahead(load_state(run.repo_path), docs=docs)
    return ahead is not None and ahead != run.index_ahead


def _update_changed_files(opts: UpdateOptions, run: UpdateRun) -> UpdateOutcome:
    """Under the update lock: detect the changes, rebuild the index, write the pages."""
    deferred = _acquire_update_lock(run)
    if deferred is not None:
        return deferred
    if _index_moved_ahead(run):
        # Saving what this run read earlier would undo that update's record.
        release_update_lock(run.repo_path)
        _leave_head_pending(run)
        console.print(
            "[yellow]Another update changed this index while this one was starting. "
            "Nothing was written: run `repowise update` again.[/yellow]"
        )
        return _emit_done(run, UpdateOutcome.DEFERRED)
    if (
        not (opts.dry_run or console.is_terminal)
        and opts.since is None
        and standing_hold(run.repo_path, run.state)
    ):
        # The post-commit hook runs on every commit: the rebuild would end at the
        # same refusal and be thrown away.
        console.print(f"[yellow]{PRUNE_HOLD_MESSAGE}[/yellow]")
        release_update_lock(run.repo_path)
        return _emit_done(run, UpdateOutcome.PRUNE_REFUSED)
    if not opts.dry_run:
        # Temp files killed cache writes left; the age guard spares one in flight.
        sweep_orphan_temps(get_repowise_dir(run.repo_path))
        try:
            _recover_decision_vectors(run.repo_path)
        except BaseException:
            release_update_lock(run.repo_path)
            raise
    _prepare_locked_run(opts, run)

    _stage(run, "detect_changes")
    _detect_changes(opts, run)
    if _nothing_to_do(run):
        return _no_changed_files(opts, run)

    if run.config.health_changed and not run.index_lost:
        console.print("[yellow]Config files changed. Re-running health analysis.[/yellow]")
    if _config_change_only(run):
        return _config_only_update(opts, run)

    if not (opts.dry_run or run.index_only) and _waits_for_another_model(run):
        console.print(
            "[yellow]The wiki waits for the embedding model the config names, which this run "
            "cannot reach. Updating the code index only.[/yellow]"
        )
        opts = replace(opts, index_only=True, defer_docs=True)
        run.index_only = run.defer_docs = True
    try:
        return _apply_update(opts, run)
    except PruneHoldError as exc:
        try:
            # Do not save provisional stamps set on the in-memory run before persistence.
            save_prune_hold(run.repo_path, load_state(run.repo_path), exc)
        finally:
            release_update_lock(run.repo_path)
        return _emit_done(run, UpdateOutcome.PRUNE_REFUSED, degraded=run.degraded)


@full_gc_spaced()
def _apply_update(opts: UpdateOptions, run: UpdateRun) -> UpdateOutcome:
    render_changed_files(run.file_diffs, verbose=opts.verbose)
    _rebuild_index(run)
    _plan_pages(opts, run)
    if opts.dry_run:
        console.print("[yellow]Dry run: no pages regenerated.[/yellow]")
        return _emit_done(run, UpdateOutcome.DRY_RUN)
    if run.extraction_changed or run.coverage_unread:
        # Every score reads the graph, and may the coverage; :func:`full_rescore_due`
        # answers this stamp.
        from repowise.core.workspace.update.state import owe_rescore

        owe_rescore(run.repo_path)
        run.state["health_analyzer_version"] = 0
    _analyze_changes(run)
    _refresh_knowledge_graph_stage(run)
    outcome = _index_only_update(opts, run) if run.index_only else _docs_update(opts, run)
    render_slower(run.repo_path)
    return outcome
