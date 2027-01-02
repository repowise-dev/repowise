"""After generation: persistence, config and state, editor setup and the completion panel."""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any

import structlog

from repowise.cli._stdio import stdin_is_console
from repowise.cli.commands._index_outcome import (
    record_index_outcome,
    refresh_read_snapshots,
    refresh_repo_contracts,
)
from repowise.cli.cost_gate import _is_noninteractive_stream
from repowise.cli.editor_setup import (
    is_editor_setup_disabled,
    register_editor_clients,
    snapshot_agent_configs,
    write_editor_project_files,
)
from repowise.cli.helpers import (
    console,
    load_config,
    load_state,
    run_async,
    save_config_partial,
    save_state,
)
from repowise.cli.state_persistence import build_kg_state, save_knowledge_graph_json
from repowise.cli.ui import OK, mascot, print_stage, progress_steps
from repowise.cli.ui.glyphs import glyph
from repowise.core.analysis.decisions import mining_state
from repowise.core.decision_lanes import record_decision_lanes, record_decisions_read
from repowise.core.docs_mode import docs_mode_state_fields
from repowise.core.generation.styles import DEFAULT_STYLE
from repowise.core.pipeline.held_files import tree_of_result
from repowise.core.pipeline.phase_timing import stamp_timings
from repowise.core.settings.model import flag

from ._interactive import (
    offer_distill_rewrite_hook,
    offer_hook_install,
    warn_unresolved_hooks,
)
from ._options import InitRun
from .persistence import (
    apply_git_history_coverage_state,
    git_tier_for_run_mode,
    keep_prior_documentation,
    persist_result,
    save_full_state_and_config,
    save_kept_documentation_state,
    stamp_fresh_index,
)
from .reporting import show_completion

logger = structlog.get_logger(__name__)


def persist_index(run: InitRun) -> None:
    """Save to the database and build the search index, then bank agent savings."""
    print_stage(console, "persistence", run.total_phases)

    recorder = run.recorder
    with progress_steps(console, stage="persistence") as steps:
        persist_callback = recorder.rebind(steps)
        # Indeterminate, announced so the stage is never silent.
        persist_callback.on_phase_start("persist", None)
        from repowise.core.pipeline.incremental.feature import incremental_graph_enabled

        cache_incremental_graph = incremental_graph_enabled()
        if cache_incremental_graph:
            from repowise.core.pipeline.incremental.graph_seed import invalidate_seed_edge_cache

            invalidate_seed_edge_cache(run.repo_path)
        run_async(persist_result(run.result, run.repo_path, persist_callback, recorder.table))
        persist_callback.on_phase_done("persist")
        # Seed the incremental graph update from a sealed sequential cache.
        if cache_incremental_graph and run.result.graph_builder is not None:
            from repowise.core.pipeline.incremental.graph_seed import save_seed_edge_cache

            run_async(
                save_seed_edge_cache(
                    run.repo_path,
                    run.result.graph_builder,
                    health_report=run.result.health_report,
                )
            )
        # Persistence has its own callback; fold its warnings into the run record.
        run.run_warnings.extend(persist_callback.warnings)
        # Read last: every stage writes into the one table.
        recorder.table.stop("run")
        run.phase_timings = recorder.timings
        run.phase_cpu_seconds = recorder.table.cpu_totals
        with steps.step("savings"):
            catch_up_savings(run.repo_path)
    save_run_config(run)


def catch_up_savings(repo_path: Path) -> None:
    """Bank the token savings agents recorded before the first index. Best-effort.

    Init only: its cost scales with agent history, too much for every update.
    """
    try:
        from repowise.core.savings.transcript import sync_transcript_savings

        outcome = sync_transcript_savings(repo_path)
    except Exception:
        return
    if outcome.recorded:
        console.print(
            f"  [{OK}]{glyph('ok')}[/] Recovered {outcome.saved_input_tokens:,} saved tokens "
            f"from agent history"
        )


def save_run_config(run: InitRun) -> None:
    """Record this run's choices in config.yaml so later runs keep them."""
    opts = run.opts
    repo_path = run.repo_path
    # Defaults stay unrecorded; only overrides are written.
    if not opts.onboarding:
        save_config_partial(repo_path, enable_onboarding=False)

    # 0 (a refusal) is recorded; only None stays unwritten.
    if run.max_file_pages is not None and run.max_file_pages != run.config.get("max_file_pages"):
        save_config_partial(repo_path, max_file_pages=run.max_file_pages)

    # Folder floors (#633): an override is recorded, the default stays unwritten.
    if opts.folder_coverage_rules:
        save_config_partial(repo_path, folder_coverage=list(opts.folder_coverage_rules))

    # Written before the config fingerprint. A template wiki has no style or
    # language, and recording one would make `restyle` skip it.
    if opts.wiki_style != DEFAULT_STYLE and not run.effective_index_only:
        save_config_partial(repo_path, wiki_style=opts.wiki_style)

    if run.language != run.config.get("language", "en") and not run.effective_index_only:
        save_config_partial(repo_path, language=run.language)

    if opts.commit_limit is not None:
        save_config_partial(repo_path, commit_limit=run.resolved_commit_limit)

    # Written only when the run's choice differs from the file's (#5367): a
    # prompt answered with the default leaves the file alone.
    if opts.follow_renames is not None and opts.follow_renames != flag(
        run.config.get("follow_renames"), False
    ):
        save_config_partial(repo_path, follow_renames=opts.follow_renames)


def register_clients(run: InitRun) -> None:
    """Global client registration, then the workspace's distill verdict."""
    from repowise.cli.editor_integrations.global_mcp import (
        REGISTER_LATER_COMMAND,
        confirm_global_mcp,
    )

    no_editor_setup = not run.opts.editor_setup
    if not is_editor_setup_disabled(no_editor_setup):
        # A failed snapshot only costs the restart list its non-Claude hosts.
        with contextlib.suppress(Exception):
            run.agent_configs_before = snapshot_agent_configs(run.repo_path)
    if run.global_mcp_consent is False:
        console.print(
            "  [dim]Global Claude config left as is (this repo only). Run "
            f"'{REGISTER_LATER_COMMAND}' to point it here later.[/dim]"
        )
    elif confirm_global_mcp(
        console,
        run.repo_path,
        # Answered on the plan screen: print old and new, do not ask again.
        yes=run.opts.yes or run.global_mcp_consent is True,
        no_editor_setup=no_editor_setup,
    ):
        run.mcp_repointed = _mcp_entry_moves(run.repo_path)
        run.files_written += register_editor_clients(
            console, run.repo_path, no_editor_setup=no_editor_setup
        )

    # Before the config fingerprint: left unwritten, the first update writes it,
    # sees a fingerprint change and re-scores every file.
    from repowise.cli.commands.workspace_cmd import inherit_workspace_distill_verdict

    inherit_workspace_distill_verdict(run.repo_path)


def _mcp_entry_moves(repo_path: Path) -> bool:
    """Whether registering writes a new or moved global repowise MCP entry. Read-only.

    The consent gate's own probe, so the two cannot disagree; an unreadable
    config reads as no move, as it does there.
    """
    from repowise.cli.editor_integrations.global_mcp import _probe

    target = _probe(repo_path)
    return target is not None and (target.repoints or target.command_changes)


def _docs_mode(run: InitRun) -> str:
    """``llm``, ``deterministic`` (templates) or ``none`` (fast mode)."""
    if run.opts.run_mode == "fast":
        return "none"
    if run.keep_written_docs or (not run.effective_index_only and run.provider is not None):
        return "llm"
    return "deterministic"


def _search_scope(run: InitRun) -> dict[str, Any]:
    """The search leg of the scope: what works now, and the command that adds the rest."""
    from repowise.cli.providers import semantic_search_command, semantic_search_status

    result = run.result
    if not result.generated_pages:
        # Fast mode has no pages for reindex to embed.
        return {"full_text": "unavailable", "semantic": "unavailable", "next_command": None}
    semantic = semantic_search_status(
        run.scope_embedder,
        getattr(result, "embed_failed_pages", 0),
        getattr(result, "vector_store", None),
    )
    return {
        "full_text": "available",
        "semantic": semantic,
        "next_command": (
            semantic_search_command(run.repo_path, run.scope_embedder)
            if semantic == "unavailable"
            else None
        ),
    }


def _stamp_scope(run: InitRun, base_state: dict[str, Any], docs_mode: str) -> None:
    from repowise.core.generation.selection import count_documentable_files
    from repowise.core.index_scope import dropped_files_scope, file_page_scope, stamp_index_scope

    result = run.result
    run_mode = run.opts.run_mode
    provider = run.provider
    scope_embedder = run.scope_embedder
    unavailable = []
    if getattr(result, "health_report", None) is None:
        unavailable.append("health")
    skipped = ["generation"] if run_mode == "fast" else []
    stamp_index_scope(
        base_state,
        {"commit_limit": run.resolved_commit_limit, "max_file_pages": run.max_file_pages},
        run_mode=run_mode,
        content_provenance={"none": "none", "deterministic": "template", "llm": "model"}[docs_mode],
        git_tier=git_tier_for_run_mode(run_mode),
        git_commit_cap=run.resolved_commit_limit,
        dropped_files=dropped_files_scope(getattr(result, "traversal_stats", None)),
        test_run=run.opts.test_run and docs_mode == "llm",
        file_pages={
            "configured_cap": run.max_file_pages,
            **(
                result.generation_scope
                if getattr(result, "generation_scope", None)
                else file_page_scope(
                    configured_cap=run.max_file_pages,
                    eligible=count_documentable_files(result.parsed_files),
                    generated_pages=result.generated_pages,
                )
            ),
        },
        analysis={"unavailable": unavailable, "skipped": skipped},
        provider={
            "name": provider.provider_name if provider is not None else None,
            "model": provider.model_name if provider is not None else None,
            "embedder": scope_embedder,
            "reused": False,
            "model_cost_possible": docs_mode == "llm",
        },
        search=_search_scope(run),
        upgrade={
            "status": "pending" if docs_mode != "llm" else "not_applicable",
            "retryable": docs_mode != "llm",
            "completed_stages": [],
            "next_stage": "git_backfill" if run_mode == "fast" else "generation",
        },
    )


def _base_state(run: InitRun) -> dict[str, Any]:
    """state.json for this run, before the mode-specific stamps.

    ``last_sync_commit`` is written in every mode so ``repowise update`` has a
    baseline to diff against.
    """
    repo_path = run.repo_path
    result = run.result
    run_mode = run.opts.run_mode
    head = run.indexed_commit
    prior_state = load_state(repo_path)
    base_state = load_state(repo_path)
    from repowise.core.pipeline.incremental.prune import clear_prune_refusal
    from repowise.core.pipeline.index_ahead import clear_index_ahead

    clear_prune_refusal(base_state, repo_path)
    clear_index_ahead(base_state)
    base_state["last_sync_commit"] = head
    docs_mode = _docs_mode(run)
    base_state.update(docs_mode_state_fields(docs_mode))
    base_state["total_pages"] = len(getattr(result, "generated_pages", None) or [])
    # So a later --resume keeps this git tier.
    base_state["run_mode"] = run_mode
    base_state["git_tier"] = git_tier_for_run_mode(run_mode)
    apply_git_history_coverage_state(base_state, result)
    _stamp_scope(run, base_state, docs_mode)
    record_decision_lanes(
        base_state,
        repo_path,
        getattr(result, "decision_report", None),
        ran_with_model=run.spend_accepted or run.decisions_read is not None,
    )
    record_decisions_read(base_state, run.decisions_read)
    # The ledger has to read "ran" from the first status page: init's
    # extraction is the only one this index has had (#6031).
    mining_state.record_extraction_report(
        base_state, getattr(result, "decision_report", None), head
    )
    keep_prior_documentation(base_state, prior_state, run_mode, kept=run.keep_written_docs)
    base_state["include_submodules"] = run.opts.include_submodules
    from repowise.core.pipeline.incremental.feature import stamp_graph_update

    stamp_graph_update(base_state)
    stamp_timings(base_state, run.phase_timings, run.phase_cpu_seconds)
    # Never inherit the previous run's degradation report.
    base_state.pop("degraded", None)
    if run.run_warnings:
        base_state["degraded"] = run.run_warnings
    kg = getattr(result, "knowledge_graph_result", None)
    if kg is not None:
        base_state["knowledge_graph"] = build_kg_state(kg)
        save_knowledge_graph_json(repo_path, kg)
    return base_state


def _save_index_only_state(run: InitRun, base_state: dict[str, Any]) -> None:
    """Config and state for a run with no model, which skips save_config()."""
    from repowise.cli.providers.embedders import resolve_embedding_model

    repo_path = run.repo_path
    embedder = run.index_only_embedder
    # Embedder and model as a pair, so update, serve and the store-format check
    # keep embedding the way this run did.
    save_config_partial(
        repo_path,
        exclude_patterns=run.exclude_patterns if run.exclude_patterns else None,
        commit_limit=run.resolved_commit_limit if run.opts.commit_limit is not None else None,
        embedder=embedder,
        embedding_model=resolve_embedding_model(embedder, repo_path=repo_path)
        if embedder
        else None,
    )
    # After the config writes, so the first update doesn't false-positive.
    prior_state = load_state(repo_path)
    stamp_fresh_index(base_state, repo_path, run.result)
    if run.keep_written_docs:
        save_kept_documentation_state(repo_path, base_state, prior_state)
    else:
        save_state(repo_path, base_state, full_index=True)


def write_run_state(run: InitRun) -> None:
    """state.json always; config.yaml for the mode this run ran in."""
    run.scope_embedder = (
        run.embedder_name_resolved if not run.effective_index_only else run.index_only_embedder
    )
    base_state = _base_state(run)
    if run.effective_index_only or run.provider is None:
        _save_index_only_state(run, base_state)

    if not run.effective_index_only and run.provider:
        opts = run.opts
        save_full_state_and_config(
            indexed_commit=run.indexed_commit,
            repo_path=run.repo_path,
            result=run.result,
            provider=run.provider,
            phase_timings=run.phase_timings,
            phase_cpu_seconds=run.phase_cpu_seconds,
            degraded=run.run_warnings,
            embedder_name_resolved=run.embedder_name_resolved,
            exclude_patterns=run.exclude_patterns,
            commit_limit=opts.commit_limit,
            resolved_commit_limit=run.resolved_commit_limit,
            resolved_reasoning=run.resolved_reasoning,
            max_file_pages=run.max_file_pages,
            include_submodules=opts.include_submodules,
            save_key=opts.save_key,
        )
        _stamp_model_run(run)
    from repowise.core.ingestion.content_baseline import drop_baseline, save_baseline

    if run.content_snapshot is None:
        drop_baseline(run.repo_path)
    elif not run.keep_written_docs:
        # Kept pages describe the older files, so an update still diffs against those.
        save_baseline(run.repo_path, run.content_snapshot)


def _stamp_model_run(run: InitRun) -> None:
    """Record ``--test-run`` and the decisions read, as the model path re-reads state from disk.

    Stamped every run, so a whole-repo init clears an earlier sample's mark.
    """
    from repowise.core.index_scope import stamp_index_scope

    state = load_state(run.repo_path)
    stamp_index_scope(state, load_config(run.repo_path), test_run=run.opts.test_run)
    record_decisions_read(state, run.decisions_read)
    save_state(run.repo_path, state, full_index=True)


def _record_init_outcome(run: InitRun) -> None:
    """Attach the anonymous index-shape outcome to ``command_run``. Best-effort."""
    result = run.result
    try:
        lang_dist = getattr(
            getattr(result, "repo_structure", None), "root_language_distribution", None
        )
        top_language = None
        if isinstance(lang_dist, dict) and lang_dist:
            top_language = max(lang_dist.items(), key=lambda kv: kv[1])[0]

        pages = getattr(result, "generated_pages", None) or []
        docs_mode = _docs_mode(run)
        if docs_mode == "deterministic" and not pages:
            docs_mode = "none"
        buckets = {
            "file_count": getattr(result, "file_count", 0) or 0,
            "symbol_count": getattr(result, "symbol_count", 0) or 0,
        }
        if pages:
            buckets["deterministic_pages"] = sum(
                1 for p in pages if getattr(p, "provider_name", "") == "template"
            )
    except Exception:
        return
    record_index_outcome(
        index_only=run.effective_index_only,
        provider=run.provider,
        docs_mode=docs_mode,
        pages=pages,
        buckets=buckets,
        fields={
            "run_mode": run.opts.run_mode,
            "top_language": top_language,
            "embedder": run.embedder_name_resolved or None,
        },
    )


def _write_editor_files(run: InitRun, steps: Any) -> list[Path]:
    """Read views, project editor files and the coverage hook; returns the files written.

    Runs after state is saved so the guidance reads the final index_scope.
    """
    repo_path = run.repo_path
    editor_setup = run.opts.editor_setup
    walked = tree_of_result(run.result)
    # Before the editor files, which quote Fix first from these views.
    with steps.step("views"):
        refresh_read_snapshots(repo_path, walked)
    # No step row of its own: a repo without contracts would show one for nothing.
    refresh_repo_contracts(repo_path, walked)
    if not editor_setup:
        return write_editor_project_files(
            console, repo_path, options=run.editor_options, no_editor_setup=True
        )
    with steps.step("editor_files"):
        files_written = write_editor_project_files(
            console,
            repo_path,
            options=run.editor_options,
            no_editor_setup=False,
        )
        from repowise.cli.commands.augment_cmd.coverage_reingest import sync_repo_hook

        sync_repo_hook(repo_path, console)
    return files_written


def first_look_provider(run: InitRun) -> Any:
    """The provider the repo report is written with; ``None`` on a run meant
    to cost nothing (keyless, ``--no-prose``, a declined cost) or a dry run, even
    when a key sits in the environment."""
    opts = run.opts
    if opts.dry_run or opts.index_only or run.no_provider or run.effective_index_only:
        return None
    return run.provider


def _write_first_look(run: InitRun, steps: Any) -> Any:
    """Write the repo report from the finished index; ``None`` when off or failed.

    Written once: a later init keeps the stamped report (``--since-last`` shows
    progress against it). A failure is logged and never fails init.
    """
    try:
        from repowise.core.report.first_look.config import first_look_settings

        settings = first_look_settings(run.repo_path)
        if not settings.enabled:
            return None
        with steps.step("first_look"):
            return run_async(_first_look(run, settings))
    except Exception:
        logger.warning("first_look_report_failed", repo=str(run.repo_path), exc_info=True)
        return None


async def _first_look(run: InitRun, settings: Any) -> Any:
    from repowise.cli.commands.serve_cmd._lock import live_web_url
    from repowise.cli.helpers import (
        cross_repo_cut_inputs,
        find_workspace_root,
        repo_index_session,
    )
    from repowise.cli.ui.finish_panel import FirstLook
    from repowise.core.report.first_look.context import repository_scope
    from repowise.core.report.first_look.marks import item_statuses
    from repowise.core.report.first_look.store import read_report_file
    from repowise.core.report.first_look.write import rendered_path, write_files, write_first_look

    root = run.repo_path
    async with repo_index_session(root) as opened:
        if opened is None:
            return None
        session, repo_id = opened
        web = live_web_url(root)
        report = read_report_file(root, await repository_scope(session, repo_id, root))
        if report is not None and not rendered_path(root, ".html").exists():
            await write_files(session, repo_id, root, report, app_url=web)
        provider = first_look_provider(run)
        if report is None and provider is not None and run.cost_tracker is not None:
            provider._cost_tracker = run.cost_tracker
        report = report or await write_first_look(
            session,
            repo_id,
            root,
            provider=provider,
            settings=settings,
            app_url=web,
            cross_repo=cross_repo_cut_inputs(root, find_workspace_root(root)),
        )
        statuses = await item_statuses(session, repo_id, report.items())
    if provider is not None and run.cost_tracker is not None:
        await run.cost_tracker.flush()
    where = (
        f"{web}/repos/{repo_id}/report"
        if web
        else rendered_path(root, ".html").relative_to(root).as_posix()
    )
    return FirstLook(
        where,
        report.stamp.generator,
        report.stamp.cost,
        agent=_is_noninteractive_stream(),
        open_items=sum(s.status == "open" for s in statuses.values()),
    )


def _keep_out_of_git(run: InitRun) -> None:
    """The plan screen's exclude offer, over the machine-specific files now on disk."""
    if not run.git_exclude:
        return
    from repowise.cli.git_exclude import add_to_exclude, keep_out_candidates

    added = add_to_exclude(run.repo_path, keep_out_candidates(run.repo_path))
    if added:
        console.print(f"  [dim]Kept out of git (.git/info/exclude): {', '.join(added)}[/dim]")


def _record_setup_answer(repo_path: Path) -> None:
    """Store the first setup answer in ``.repowise/setup.json``. Best-effort.

    An agent's first MCP call marks that answer called and offering
    (``setup_state.record_agent_call``) with no index read, so its next
    session is offered the pass even when the first one ended at once. With
    no answer stored there is nothing to mark until a full read runs.
    """
    from repowise.cli.commands.next_cmd import load_view

    load_view(repo_path)


def complete_setup(run: InitRun) -> None:
    """State, read views, editor files and the sync hook, then the completion panel.

    The rewrite hook comes after the panel, so its question never stands
    between a finished run and its result.
    """
    opts = run.opts
    repo_path = run.repo_path
    # The prompts below cannot run under a live display, so it closes first.
    with progress_steps(console) as steps:
        with steps.step("state"):
            write_run_state(run)
        files_written = _write_editor_files(run, steps)
        first_look = _write_first_look(run, steps)
    _keep_out_of_git(run)
    _record_init_outcome(run)
    _record_setup_answer(repo_path)

    run.files_written += files_written
    run.files_written += offer_hook_install(
        console,
        [repo_path],
        flag=opts.hook,
        yes=opts.yes,
        no_editor_setup=not opts.editor_setup,
    )

    # After registration and the sync hook, so the panel reflects what setup did.
    from repowise.cli.editor_setup import detect_editor_setup_outcome

    run.setup_outcome = setup_outcome = detect_editor_setup_outcome(
        repo_path,
        interactive=(stdin_is_console() and not opts.yes),
        first_index=run.first_index,
        no_editor_setup=not opts.editor_setup,
        configs_before=run.agent_configs_before,
        claude_repointed=run.mcp_repointed,
    )
    completion = show_completion(
        repo_path=repo_path,
        result=run.result,
        start=run.start,
        effective_index_only=run.effective_index_only,
        kept_docs=run.keep_written_docs,
        run_mode=opts.run_mode,
        provider=run.provider,
        setup=setup_outcome,
        files_written=files_written,
        verbose=opts.verbose,
        owl=_finish_owl(run),
        first_look=first_look,
    )
    run.next_steps = completion.steps
    run.stood_out = completion.stood_out
    run.first_prompt = completion.first_prompt or None
    run.onboarding = completion.onboarding
    run.first_look = first_look
    from repowise.cli.providers.vector_store import warn_truncated_embed_pages

    warn_truncated_embed_pages()

    run.files_written += offer_distill_rewrite_hook(
        console,
        [repo_path],
        opts.distill_hook,
        yes=opts.yes,
        no_editor_setup=not opts.editor_setup,
    )
    warn_unresolved_hooks(console, [repo_path], no_editor_setup=not opts.editor_setup)


def _gaps(run: InitRun) -> list[str]:
    """Everything the run was asked for and did not get; non-empty means exit 2."""
    from repowise.cli.providers import embed_failure_message

    from ._exit import run_gaps

    result = run.result
    return run.gaps + run_gaps(
        failed_page_ids=list(getattr(result, "failed_page_ids", None) or []),
        embed_error=embed_failure_message(
            run.scope_embedder, getattr(result, "embed_failed_pages", 0)
        ),
        from_code=run.effective_index_only,
    )


def _finish_owl(run: InitRun) -> str:
    """Failed when the run is about to exit non-zero, warn when it degraded, else done."""
    if _gaps(run):
        return mascot.FAILED
    return mascot.WARNED if run.run_warnings else mascot.DONE


def exit_with_gaps(run: InitRun) -> None:
    """Exit degraded when the run left a gap; last, so everything else is kept."""
    from repowise.cli.agent_events import active

    from ._agent_summary import run_summary
    from ._exit import exit_on_gaps

    gaps = _gaps(run)
    events = active()
    if events is not None:
        events.summary(run_summary(run, gaps))
    exit_on_gaps(gaps)
