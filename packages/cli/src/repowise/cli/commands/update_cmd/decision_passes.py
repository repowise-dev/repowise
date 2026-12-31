"""The decision passes a docs update runs before regenerating pages.

Each is best-effort and shares one ``decisions`` timing row; a failure lands in
the run's degraded list instead of failing the update.

Mining new history, structuring inline markers and judging evolution call a
model only when ``decisions.update_mining`` is on: init reads the history once,
and an update keeps the store current without one. The session lanes, off by
default, are switched on by their own sources and keep their own gates. A source's
mining pointer does not advance while that is off, so switching it on later
mines the missed range, bounded by each miner's own cap.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from repowise.cli.helpers import console, run_async
from repowise.core.analysis.decisions import mining_state
from repowise.core.pipeline import timed

from .incremental import (
    _build_update_vector_store,
    _replace_changed_model,
    _vector_refresh_required,
)
from .options import DocsPass, UpdateOptions, UpdateRun

# Wider than the update cadence: a late firing is re-judged once later calls exist.
_EFFICACY_LOOKBACK_SECONDS = 7 * 86400.0

# The model-only sources that read commit history; init mines them in full.
_HISTORY_SOURCES = ("pr", "git_archaeology")


def run_decision_passes(opts: UpdateOptions, run: UpdateRun, docs: DocsPass) -> None:
    """Run every decision pass in order; fills the decision fields of *docs*."""
    run.timings.start("decisions")

    from repowise.core.analysis.decisions.policy import resolve_policy

    policy = resolve_policy(run.cfg).policy
    # The provider every model-backed decision pass on this run may use.
    provider = docs.provider if policy.update_llm else None

    # A history-window change re-runs git archaeology; its failure must fail the
    # run, or the new fingerprint would suppress the only retry. Model-only, so
    # with no provider there is nothing to re-run.
    if run.config.git_changed and provider is not None and policy.llm_allowed("git_archaeology"):
        _rerun_git_archaeology(run, docs, policy, provider)

    with timed(run.timings, "decisions.history"):
        _mine_new_history(opts, run, docs, policy, provider)

    run.timings.start("decisions.rescan")
    _rescan_inline_markers(opts, run, docs, policy, provider)
    _rescan_adrs(opts, run, docs, policy, provider)
    run.timings.stop("decisions.rescan")

    run.timings.start("decisions.sessions")
    _run_session_passes(opts, run, docs, policy)
    run.timings.stop("decisions.sessions")

    # Shared by evolution and the decision upsert.
    with timed(run.timings, "decisions.vector_store"):
        docs.decision_vector_store = _build_update_vector_store(
            run.repo_path,
            run.cfg,
            run.degraded,
            required=_vector_refresh_required(run),
            # Model page generation reads earlier pages' summaries from it.
            summaries=True,
        )
        _replace_changed_model(run, docs.decision_vector_store)

    # Before generation: evolved decisions queue their governed pages for this run.
    run.timings.start("decisions.evolution")
    _evolve_decisions(opts, run, docs, provider)
    run.timings.stop("decisions.evolution")
    run.timings.stop("decisions")


def _rerun_git_archaeology(run: UpdateRun, docs: DocsPass, policy: Any, provider: Any) -> None:
    try:
        from repowise.core.analysis.decision_extractor import DecisionExtractor

        history_extractor = DecisionExtractor(
            repo_path=run.repo_path,
            provider=provider,
            graph=run.graph_builder.graph(),
            git_meta_map=run.git_meta_map,
            parsed_files=run.parsed_files,
            source_map=run.source_map,
            policy=policy,
        )
        with docs.cost_tracker.record_as("decision_extraction"):
            history_report = run_async(
                history_extractor.extract_all(enabled_sources={"git_archaeology"})
            )
        if history_report.failures:
            details = "; ".join(
                f"{source}: {error}" for source, error in sorted(history_report.failures.items())
            )
            raise RuntimeError(details)
        mining_state.record_success(getattr(run, "state", None), "git_archaeology", run.head)
        docs.new_decision_markers.extend(history_report.decisions)
        docs.git_history_remined = True
    except Exception as exc:
        raise RuntimeError(
            "Configuration-triggered Git decision extraction failed; the previous "
            "fingerprint was retained so the next update retries."
        ) from exc


def _history_sources(run: UpdateRun, provider: Any, policy: Any) -> set[str]:
    """The history sources this update may mine; empty when there is nothing to do."""
    if provider is None or not run.git_meta_map or not run.base_ref:
        return set()
    sources = {key for key in _HISTORY_SOURCES if policy.llm_allowed(key)}
    if run.config.git_changed:
        # The full re-run above already read every commit.
        sources.discard("git_archaeology")
    return sources


def _mine_new_history(
    opts: UpdateOptions, run: UpdateRun, docs: DocsPass, policy: Any, provider: Any
) -> None:
    """Mine the PR bodies and commit messages each source still owes.

    A source starts at its own last successful commit (see
    :mod:`repowise.core.analysis.decisions.mining_state`), not necessarily at the
    run's ``base_ref``: the run pointer advances even when one source failed, so
    starting there would silently drop that source's history. Sources that
    share a base share one extraction call; a source that failed keeps its
    pointer, and a source that succeeded advances to ``head``.

    Bounded by the range and by each miner's own cap, and gated like init:
    a source the policy keeps off the model, or a run with no provider, mines
    nothing. PR bodies that already produced a record are skipped by the miner.
    """
    sources = _history_sources(run, provider, policy)
    if not sources:
        return
    try:
        from repowise.core.analysis.decisions.evolution import commits_in_range
        from repowise.core.analysis.decisions.extractor import DecisionExtractor

        mined = 0
        state = getattr(run, "state", None)
        for base, group in _source_groups(run, sources):
            new_commits = commits_in_range(run.repo_path, base, run.head)
            if not new_commits:
                # An empty range is either already mined (base == head) or git
                # could not answer. Advancing on the second would make a
                # transient failure permanent, so leave the pointer alone.
                continue
            git_meta = _git_meta_for_range(run, base, new_commits)
            if git_meta is None:
                # A retried range needs rows the store no longer has. Say so and
                # keep the pointer, so the next run retries instead of silently
                # looping forever with no trace in the status report.
                _degrade_missing_history(run, state, group, base)
                continue
            if not git_meta:
                # The range was readable but holds no commit either miner reads.
                _record_successes(state, group, run.head)
                continue
            extractor = DecisionExtractor(
                repo_path=run.repo_path,
                provider=provider,
                graph=run.graph_builder.graph(),
                git_meta_map=git_meta,
                policy=policy,
            )
            with docs.cost_tracker.record_as("decision_extraction"):
                report = run_async(extractor.extract_all(enabled_sources=group))
            for source, error in sorted(report.failures.items()):
                run.degraded.append(f"Decision mining ({source}): {error}")
                mining_state.record_failure(state, source, run.head, error)
            _record_successes(state, group - set(report.failures), run.head)
            docs.new_decision_markers.extend(report.decisions)
            mined += len(report.decisions)
        if mined and opts.verbose:
            console.print(f"Decisions mined from new commits: [green]{mined}[/green]")
    except Exception as exc:
        _skipped(opts, run, "Commit decision mining", "Commit decision mining skipped", exc)


def _source_groups(run: UpdateRun, sources: set[str]) -> list[tuple[str, set[str]]]:
    """Sources grouped by the base commit each one still needs to mine."""
    state = getattr(run, "state", None)
    groups: dict[str, set[str]] = {}
    for source in sorted(sources):
        base = mining_state.source_base(state, source, run.base_ref)
        if base and base != run.base_ref and _unreachable(run, base):
            # History was rewritten under the stored pointer (force-push,
            # rebase, shallow clone). ``base..head`` can no longer name the
            # commits this source owes, and an empty range never advances it,
            # so the source would be stuck for good. Restart at the run's base.
            restart = run.base_ref or base
            run.degraded.append(
                f"Decision mining ({source}): stored commit {base[:8]} is no longer "
                f"in history; mining from {restart[:8]}"
            )
            base = restart
        if base:
            groups.setdefault(base, set()).add(source)
    return sorted(groups.items())


def _unreachable(run: UpdateRun, base: str) -> bool:
    """Whether *base* is provably not an ancestor of the run's head.

    ``False`` when git cannot answer at all, so a transient failure keeps the
    stored pointer (and its retry) instead of skipping the owed range.
    """
    from repowise.core import git_refs

    repo = str(run.repo_path)
    head = run.head or "HEAD"
    reachable = git_refs.is_ancestor(repo, base, head)
    if reachable is not None:
        return not reachable
    # No answer: an unknown sha (garbage-collected, or cut by a shallow clone)
    # looks the same as a broken git. Only the first, with a readable head,
    # is a rewritten history.
    return not git_refs.resolve(repo, base) and bool(git_refs.resolve(repo, head))


def _record_successes(state: dict | None, sources: set[str], commit: str | None) -> None:
    for source in sorted(sources):
        mining_state.record_success(state, source, commit)


def _degrade_missing_history(
    run: UpdateRun, state: dict | None, sources: set[str], base: str
) -> None:
    """Report a retry whose stored git rows could not be read, and keep retrying."""
    head = run.head or "HEAD"
    for source in sorted(sources):
        error = f"no indexed git metadata for {base[:8]}..{head[:8]}"
        run.degraded.append(f"Decision mining ({source}): {error}")
        mining_state.record_failure(state, source, run.head, error)


def _git_meta_for_range(run: UpdateRun, base: str, commits: set[str]) -> dict | None:
    """The range's commits restricted to the indexed files, or ``None`` without rows.

    An update re-indexes git metadata for changed files only. A per-source
    retry reaches commits from an earlier update, whose files are usually
    unchanged now, so their rows come from the store. ``None`` means those rows
    could not be assembled; ``{}`` means they were read and hold no commit in
    the range. The normal range uses this run's map directly.
    """
    from repowise.core.analysis.decisions.commit_mining import restrict_to_commits

    if base == run.base_ref:
        return restrict_to_commits(run.git_meta_map, commits)

    from repowise.core.git_refs import commit_file_sets

    touched = sorted(
        {
            path
            for files in commit_file_sets(str(run.repo_path), f"{base}..{run.head or 'HEAD'}")
            for path in files
        }
    )
    if not touched:
        # ``commit_file_sets`` drops commits that name no path (empty or merge
        # commits) and answers ``[]`` when git fails, so ask again. Commits
        # that git still lists touch no file: nothing to mine, like base_ref's
        # ``{}``. No answer is a git failure: retry later.
        from repowise.core.analysis.decisions.evolution import commits_in_range

        return {} if commits_in_range(run.repo_path, base, run.head) else None
    from .deterministic import with_stored_git_meta

    with_stored = with_stored_git_meta(run.repo_path, run.git_meta_map, touched)
    if with_stored is None:
        return None
    return restrict_to_commits(with_stored, commits)


def _rescan_inline_markers(
    opts: UpdateOptions, run: UpdateRun, docs: DocsPass, policy: Any, provider: Any
) -> None:
    try:
        from repowise.core.analysis.decision_extractor import DecisionExtractor

        changed_paths = [fd.path for fd in run.file_diffs if fd.status in ("added", "modified")]
        # Reads uncommitted files on purpose: a marker is source text, not history.
        # With no provider the markers are still read, just not restructured.
        if changed_paths and policy.source_enabled("inline_marker"):
            extractor = DecisionExtractor(
                repo_path=run.repo_path,
                provider=provider,
                graph=run.graph_builder.graph(),
                git_meta_map=run.git_meta_map,
                policy=policy,
            )
            with docs.cost_tracker.record_as("decision_extraction"):
                docs.new_decision_markers.extend(
                    run_async(extractor.scan_inline_markers(restrict_to_files=changed_paths))
                )
            if docs.new_decision_markers and opts.verbose:
                console.print(
                    f"New decision markers found: [green]{len(docs.new_decision_markers)}[/green]"
                )
    except Exception as exc:
        _skipped(opts, run, "Decision re-scan", "Decision re-scan skipped", exc)


def _rescan_adrs(
    opts: UpdateOptions, run: UpdateRun, docs: DocsPass, policy: Any, provider: Any
) -> None:
    """Re-read the ADRs this update added or changed; init is the only other ADR pass.

    A deleted or renamed ADR is the lifecycle pass's: ``apply_adr_presence``
    judges every ADR record against HEAD on each init and update.
    """
    try:
        from repowise.core.analysis.decision_extractor import DecisionExtractor

        changed_paths = [fd.path for fd in run.file_diffs if fd.status in ("added", "modified")]
        if not changed_paths or not policy.source_enabled("adr"):
            return
        # The parsed files are what an ADR's decision text is bound against.
        extractor = DecisionExtractor(
            repo_path=run.repo_path,
            provider=provider,
            graph=run.graph_builder.graph(),
            git_meta_map=run.git_meta_map,
            parsed_files=run.parsed_files,
            source_map=run.source_map,
            policy=policy,
        )
        with docs.cost_tracker.record_as("decision_extraction"):
            found = run_async(extractor.rescan_adrs(changed_paths))
        docs.new_decision_markers.extend(found)
        if found and opts.verbose:
            console.print(f"ADR decisions re-read: [green]{len(found)}[/green]")
    except Exception as exc:
        _skipped(opts, run, "ADR re-scan", "ADR re-scan skipped", exc)


def _skipped(opts: UpdateOptions, run: UpdateRun, label: str, verbose_label: str, exc) -> None:
    """Record a best-effort pass that failed, and say so under ``--verbose``."""
    run.degraded.append(f"{label}: {exc}")
    if opts.verbose:
        console.print(f"[yellow]{verbose_label}: {exc}[/yellow]")


def _run_session_passes(opts: UpdateOptions, run: UpdateRun, docs: DocsPass, policy: Any) -> None:
    # The indexed file set bounds which paths a session-mined record may govern.
    indexed_files = frozenset(run.source_map) if run.source_map else None
    _mine_session_decisions(opts, run, docs, policy, indexed_files)
    # Second: the mining pass is what fills discovery's queue.
    _discover_session_decisions(opts, run, docs, policy, indexed_files)
    _apply_injection_feedback(opts, run, policy)
    _classify_hook_efficacy(opts, run)


def _mine_session_decisions(
    opts: UpdateOptions, run: UpdateRun, docs: DocsPass, policy: Any, indexed_files
) -> None:
    try:
        from repowise.core.sessions.miners.decisions import mine_session_decisions

        if policy.source_enabled("session"):
            session_provider = docs.provider if policy.llm_allowed("session") else None
            docs.session_decisions = run_async(
                mine_session_decisions(
                    run.repo_path,
                    provider=session_provider,
                    harnesses=policy.harnesses,
                    collect_discovery_spans=policy.llm_allowed("session_discovery"),
                    indexed=indexed_files,
                )
            )
            if docs.session_decisions and opts.verbose:
                promoted_titles = {d.title for d in docs.session_decisions}
                console.print(f"Session decisions promoted: [green]{len(promoted_titles)}[/green]")
    except Exception as exc:
        _skipped(opts, run, "Session decision mining", "Session decision mining skipped", exc)


def _discover_session_decisions(
    opts: UpdateOptions, run: UpdateRun, docs: DocsPass, policy: Any, indexed_files
) -> None:
    try:
        from repowise.core.analysis.decisions.discovery import run_update_discovery

        with docs.cost_tracker.record_as("decision_extraction"):
            outcome = run_async(
                run_update_discovery(
                    run.repo_path,
                    provider=docs.provider,
                    policy=policy,
                    indexed=indexed_files,
                )
            )
        docs.session_decisions = [*docs.session_decisions, *outcome.decisions]
        if outcome.report.status == "failed":
            run.degraded.append(f"Session discovery: {outcome.report.reason}")
        if opts.verbose:
            funnel = outcome.report
            console.print(
                f"Session discovery: {funnel.status}"
                + (f" ({funnel.reason})" if funnel.reason else "")
                + f" · {funnel.calls} call(s) · {funnel.candidates_grounded} grounded"
                + f" · {funnel.spans_deferred} span(s) queued"
            )
    except Exception as exc:
        _skipped(opts, run, "Session discovery", "Session discovery skipped", exc)


def _apply_injection_feedback(opts: UpdateOptions, run: UpdateRun, policy: Any) -> None:
    """Judge injected decisions against their sessions' corrections (no model)."""
    # Gated on the session lane: its mined corrections are the only evidence, and
    # an evaluation is terminal, so judging with the lane off would settle every
    # row as unjudgeable for good.
    try:
        from repowise.core.sessions.miners.decisions import apply_injection_feedback

        if policy.source_enabled("session"):
            feedback = run_async(_injection_feedback(run.repo_path, apply_injection_feedback))
            if opts.verbose and (feedback.get("followed") or feedback.get("contradicted")):
                console.print(
                    f"Injected-decision feedback: [green]{feedback.get('followed', 0)} "
                    f"followed[/green], [yellow]{feedback.get('contradicted', 0)} "
                    "contradicted[/yellow]"
                )
    except Exception as exc:
        _skipped(opts, run, "Injection feedback", "Injection feedback skipped", exc)


async def _injection_feedback(repo_path: Path, apply_injection_feedback) -> dict:
    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
        upsert_repository,
    )

    url = get_db_url_for_repo(repo_path)
    engine = create_engine(url)
    await init_db(engine)
    sf = create_session_factory(engine)
    async with get_session(sf) as session:
        repo = await upsert_repository(session, name=repo_path.name, local_path=str(repo_path))
        res = await apply_injection_feedback(session, repo.id, repo_path)
    await engine.dispose()
    return res


def _classify_hook_efficacy(opts: UpdateOptions, run: UpdateRun) -> None:
    """Classify hook firings by what the agent did next (reads transcripts).

    ``hooks.measure`` is the privacy boundary for reading transcripts on
    update, off by default, so this fails closed; ``repowise hook backfill``
    fills the columns on demand either way. When on, it runs only while the
    ledger holds a recent firing still waiting to be judged.
    """
    try:
        from repowise.cli.commands.augment_cmd._shared import hook_flag_enabled
        from repowise.core.sessions.efficacy import (
            has_unsettled_firings,
            ingest_transcript_efficacy,
        )

        if not hook_flag_enabled(run.repo_path, "measure"):
            return
        since = time.time() - _EFFICACY_LOOKBACK_SECONDS
        if has_unsettled_firings(run.repo_path, since=since):
            classified = ingest_transcript_efficacy(run.repo_path, since=since)
            if opts.verbose and classified:
                console.print(f"Hook firings classified: [green]{sum(classified.values())}[/green]")
    except Exception as exc:
        _skipped(opts, run, "Hook efficacy", "Hook efficacy classification skipped", exc)


def _evolve_decisions(opts: UpdateOptions, run: UpdateRun, docs: DocsPass, provider: Any) -> None:
    # With no provider evolution still queues the governed pages a change
    # touched for regeneration; it only skips the judge that changes status.
    if run.base_ref is None:
        # A plain directory has no base commit for decisions to evolve from.
        return
    try:
        evo = _run_decision_evolution(
            run.repo_path,
            run.file_diffs,
            run.git_meta_map,
            base_ref=run.base_ref,
            head=run.head,
            provider=provider,
            cost_tracker=docs.cost_tracker,
            max_concurrency=docs.config.max_concurrency,
        )
        if evo is not None:
            _apply_evolution(opts, run, docs, evo)
    except Exception as exc:
        _skipped(opts, run, "Decision evolution", "Decision evolution skipped", exc)


def _apply_evolution(opts: UpdateOptions, run: UpdateRun, docs: DocsPass, evo: dict) -> None:
    docs.decisions_evolved = (
        evo.get("superseded", 0) + evo.get("amended", 0) + evo.get("reaffirmed", 0)
    )
    evo_regen = evo.get("regen_files") or set()
    if not evo_regen:
        return
    # A file page's id is its path.
    affected = run.affected
    affected.regenerate = list(dict.fromkeys([*affected.regenerate, *sorted(evo_regen)]))
    if opts.verbose:
        console.print(
            f"Decision evolution: [cyan]{evo.get('superseded', 0)} superseded[/cyan], "
            f"[cyan]{evo.get('amended', 0)} amended[/cyan], "
            f"[green]{evo.get('reaffirmed', 0)} reaffirmed[/green]; "
            f"+{len(evo_regen)} governed page(s) queued for regen."
        )


def _run_decision_evolution(
    repo_path: Path,
    file_diffs: list,
    git_meta_map: dict,
    *,
    base_ref: str,
    head: str | None,
    provider: Any,
    cost_tracker: Any,
    max_concurrency: int,
) -> dict | None:
    """Run decision evolution over ``base_ref..head``, or ``None`` with no changed file."""
    changed_set = {fd.path for fd in file_diffs if fd.status in ("added", "modified")}
    if not changed_set:
        return None

    from repowise.core.analysis.decision_evolution import (
        commits_in_range,
        run_update_evolution,
        update_evidence_by_file,
    )

    evidence_by_file = update_evidence_by_file(
        file_diffs, git_meta_map, commits_in_range(repo_path, base_ref, head)
    )

    async def _run() -> dict:
        from repowise.cli.helpers import get_db_url_for_repo
        from repowise.core.persistence import (
            create_engine,
            create_session_factory,
            get_session,
            init_db,
            upsert_repository,
        )

        engine = create_engine(get_db_url_for_repo(repo_path))
        await init_db(engine)
        sf = create_session_factory(engine)
        async with get_session(sf) as session:
            repo = await upsert_repository(session, name=repo_path.name, local_path=str(repo_path))
            res = await run_update_evolution(
                session,
                repo.id,
                changed_files=changed_set,
                evidence_by_file=evidence_by_file,
                provider=provider,
                max_concurrency=max_concurrency,
            )
        await engine.dispose()
        return res

    with cost_tracker.record_as("decision_extraction"):
        return run_async(_run())
