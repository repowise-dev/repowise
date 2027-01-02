"""Partial health persistence and the history refresh of unchanged files."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

from repowise.core.pipeline.phase_timing import PhaseTimings, timed

from ._common import logger


async def refresh_unchanged_history(
    session: Any, repo_id: str, repo_path: Any, *, skip_paths: set[str]
) -> int:
    """Re-score the git-derived markers on files this run did not walk.

    The update refreshes git metadata for the whole repository, so a file the
    change set never touched can still have moved in every way history
    measures — new co-change partners, a fix that landed elsewhere in the same
    commit, an owner who left. Only those markers are re-evaluated; each file
    keeps the structural findings its last parse produced, so nothing here
    needs the source.

    Returns the number of files rewritten. Best-effort: the update is not worth
    failing over a refresh.
    """
    from repowise.core.analysis.health.config import HealthConfig
    from repowise.core.analysis.health.history_refresh import (
        active_contributors,
        git_meta_rows_to_map,
        refresh_history,
        refreshed_markers,
    )
    from repowise.core.persistence.crud import (
        get_all_git_metadata,
        get_detected_findings,
        get_file_language_map,
        get_health_metrics,
        upsert_health_findings,
        upsert_health_metrics,
    )
    from repowise.core.pipeline.persist import _analyzed_commit

    stored = {
        m.file_path: m
        for m in await get_health_metrics(session, repo_id)
        if m.file_path not in skip_paths and m.code_origin != "generated"
    }
    if not stored:
        return 0
    git_meta = git_meta_rows_to_map((await get_all_git_metadata(session, repo_id)).values())
    if not git_meta:
        return 0

    # A file without a git row left the index.
    function_churn, function_mod_p80 = await _follow_function_churn(
        session, repo_id, {}, gone=lambda path: path not in git_meta
    )
    markers = refreshed_markers(function_churn)

    findings_by_path: dict[str, list[Any]] = {}
    for finding in await get_detected_findings(session, repo_id):
        findings_by_path.setdefault(finding.file_path, []).append(finding)

    refreshed = refresh_history(
        metrics=list(stored.values()),
        findings_by_path=findings_by_path,
        git_meta_by_path=git_meta,
        languages=await get_file_language_map(session, repo_id),
        repo_active_contributors_90d=active_contributors(git_meta),
        config=HealthConfig.analyzer_config(repo_path, list(stored)),
        function_churn=function_churn,
        repo_function_mod_p80=function_mod_p80,
    )
    if not refreshed:
        return 0

    # The two writes are scoped separately on purpose. A metric row is cheap to
    # rewrite and carries no identity, but rewriting findings deletes and
    # re-inserts them, which means new ids and a reset ``created_at`` — so that
    # only happens for a file whose history findings actually changed, not for
    # every file whose stored split was merely never recorded.
    commit = await _analyzed_commit(session, repo_id)
    metric_writes = [
        _refreshed_metric(r, stored[r.file_path], commit)
        for r in refreshed
        if _numbers_moved(r, stored[r.file_path])
    ]
    finding_writes = []
    says: list[tuple[Any, Any]] = []
    for r in refreshed:
        held = findings_by_path.get(r.file_path, [])
        moved = None if _history_findings_moved(r, held, markers) else _moved_says(r, held, markers)
        if moved is None:
            finding_writes.append(r)
        else:
            says += moved
    if not metric_writes and not finding_writes and not says:
        return 0

    # One savepoint over both: a file whose findings were rewritten but whose
    # score was not would report a deduction its own findings cannot account
    # for, and the caller logs this step and carries on to commit the rest.
    async with session.begin_nested():
        if finding_writes:
            await upsert_health_findings(
                session,
                repo_id,
                [f for r in finding_writes for f in r.findings],
                file_paths=[r.file_path for r in finding_writes],
                # History moves no performance finding, and the queue finalizer
                # has stamped its verdict on those rows.
                keep_dimension="performance",
            )
        if metric_writes:
            await upsert_health_metrics(session, repo_id, metric_writes)
        for row, now in says:
            row.reason, row.details_json = now.reason, json.dumps(now.details)
    logger.debug(
        "health_history_refreshed",
        repo_id=repo_id,
        metric_rows=len(metric_writes),
        finding_rows=len(finding_writes),
        text_rows=len(says),
        markers=len(markers),
    )
    return len(finding_writes)


async def _follow_function_churn(
    session: Any,
    repo_id: str,
    measured: Mapping[str, list[Any]],
    *,
    gone: Callable[[str], bool],
) -> tuple[dict[str, list[Any]] | None, int | None]:
    """The stored function changes and their bar, once this run's are in.

    *measured* replaces the counts of its files, those of a *gone* file are
    dropped, and the bar moves with them. An index from before the counts were
    kept has ``None`` and keeps its bar until a full index counts every function:
    one taken from the changed files alone would be of a few busy files.
    """
    from repowise.core.analysis.health.function_churn import function_mod_p80
    from repowise.core.persistence.crud import get_repo_function_churn, set_repo_function_churn

    stored, bar = await get_repo_function_churn(session, repo_id)
    if stored is None:
        return None, bar
    churn = {path: rows for path, rows in stored.items() if not gone(path)} | measured
    if churn != stored:
        bar = function_mod_p80(churn)
        await set_repo_function_churn(session, repo_id, churn, bar)
    return churn, bar


async def _put_in_function_churn(
    session: Any, repo_id: str, report: Any, changed_paths: list[str]
) -> None:
    """Follow the changed, renamed and deleted files of a partial *report*."""
    churn = getattr(report, "function_churn", None) or {}
    gone = {
        *changed_paths,
        *(getattr(report, "renamed_paths", None) or ()),
        *(getattr(report, "deleted_paths", None) or ()),
    }
    measured = {path: churn[path] for path in changed_paths if path in churn}
    await _follow_function_churn(session, repo_id, measured, gone=gone.__contains__)


def _numbers_moved(refreshed: Any, stored: Any) -> bool:
    """Whether the stored row's numbers differ from the re-scored ones.

    Each score on its own: a performance finding of a file this run did not change moves
    only that one. Includes a row whose split was never recorded, so the first update after
    the split ships backfills it without touching any finding.
    """
    return (
        any(
            _differs(getattr(refreshed, column), getattr(stored, column), 2)
            for column in ("score", "defect_score", "maintainability_score", "performance_score")
        )
        or _differs(refreshed.structure_deduction, stored.structure_deduction, 3)
        or _differs(refreshed.history_deduction, stored.history_deduction, 3)
    )


def _differs(new: float | None, old: float | None, places: int) -> bool:
    """``None`` is a value here: a file that is no longer scored has moved."""
    if new is None or old is None:
        return (new is None) != (old is None)
    return round(new, places) != round(float(old), places)


def _history_findings_moved(
    refreshed: Any, stored_findings: list[Any], markers: frozenset[str] | None = None
) -> bool:
    """Whether the git-derived findings themselves changed.

    Compared on what a reader sees — which markers fired, where, and how
    severely — so a file keeps its finding ids and their ages across an update
    that re-derived the same history. A function hotspot also tells the bar it
    was judged by. Performance findings are left out: the rewrite skips them, so
    a difference in one would never settle. *markers* defaults to the ones that
    read git metadata alone.
    """
    if markers is None:
        # Here, not at the top: every command that asks what is indexed imports this
        # package, and the marker code would come with it.
        from repowise.core.analysis.health.history_refresh import REFRESHABLE_MARKERS

        markers = REFRESHABLE_MARKERS
    if _any_resolved(stored_findings, markers):
        return True
    # By type too: a row from before the column names no dimension.
    performance = {
        f.biomarker_type
        for f in (*refreshed.findings, *stored_findings)
        if getattr(f, "dimension", None) == "performance"
    }

    def key(findings: Any) -> set:
        return {
            (
                getattr(f, "biomarker_type", ""),
                str(getattr(f, "severity", "")),
                getattr(f, "function_name", None),
                round(float(getattr(f, "health_impact", 0.0) or 0.0), 3),
                f.reason if f.biomarker_type == "function_hotspot" else None,
            )
            for f in findings
            if getattr(f, "biomarker_type", "") not in performance
        }

    return key(refreshed.findings) != key(stored_findings)


def _moved_says(
    refreshed: Any, stored_findings: list[Any], markers: frozenset[str]
) -> list[tuple[Any, Any]] | None:
    """The stored findings that stand but quote an old rank, each with the finding of now.

    Another file's commit moves the ranks, and a rewrite would give a new id to a finding
    nobody touched. ``None`` when one came, went or weighs another amount: that is a rewrite.
    """
    from repowise.core.analysis.health.finding_identity import finding_public_id
    from repowise.core.analysis.health.rows import detail_map

    def weighs(finding: Any) -> tuple[str, float]:
        return str(finding.severity), round(float(finding.health_impact or 0.0), 3)

    def says(finding: Any) -> tuple:
        kind = finding.biomarker_type, finding.function_name
        return *kind, *weighs(finding), finding.reason, detail_map(finding)

    # One for one, so two equal findings do not stand for a single one.
    new = [(says(f), f) for f in refreshed.findings if f.biomarker_type in markers]
    old = []
    for held in (f for f in stored_findings if f.biomarker_type in markers):
        said = says(held)
        same = next((i for i, (now, _) in enumerate(new) if now == said), None)
        if same is None:
            old.append(held)
        else:
            del new[same]

    def by_identity(findings: list[Any]) -> list[tuple]:
        keyed = [((finding_public_id(f), *weighs(f)), f) for f in findings]
        return sorted(keyed, key=lambda pair: pair[0])

    was, now = by_identity(old), by_identity([f for _, f in new])
    if [key for key, _ in was] != [key for key, _ in now]:
        return None
    return [(held, f) for (_, held), (_, f) in zip(was, now, strict=True)]


def _any_resolved(findings: list[Any], markers: frozenset[str]) -> bool:
    """Whether one of the *markers* this run looked at again was marked resolved: the
    rewrite opens the finding when it is still there, else notes that it is gone."""
    return any(
        getattr(f, "status", None) == "resolved" and f.biomarker_type in markers for f in findings
    )


async def _persist_neighbours(
    session: Any, repo_id: str, neighbours: list[Any], commit: str | None
) -> None:
    """Replace the markers of unchanged files whose test or clones moved.

    The rest of each file stays as stored, and its score follows from both.
    """
    from repowise.core.analysis.health.history_refresh import as_biomarker_result, replace_markers
    from repowise.core.persistence.crud import (
        get_detected_findings,
        get_health_metrics,
        upsert_health_findings,
        upsert_health_metrics,
    )

    if not neighbours:
        return
    paths = [n.file_path for n in neighbours]
    stored = {m.file_path: m for m in await get_health_metrics(session, repo_id, file_paths=paths)}
    findings: dict[str, list[Any]] = {}
    for finding in await get_detected_findings(session, repo_id, file_paths=paths):
        findings.setdefault(finding.file_path, []).append(finding)

    metrics, rewritten = [], []
    for n in neighbours:
        if (row := stored.get(n.file_path)) is None:
            continue
        held = findings.get(n.file_path, [])
        fresh = [as_biomarker_result(f) for f in n.findings]
        moved = replace_markers(row, held, n.markers, fresh, n.language)
        metrics.append(_refreshed_metric(moved, row, commit) | n.columns)
        # A rewrite gives a finding a new id, so only where one moved.
        was = [as_biomarker_result(f) for f in held if f.biomarker_type in n.markers]
        if _any_resolved(held, n.markers) or (
            sorted(map(repr, was)) != sorted(map(repr, fresh))
        ):
            rewritten.append(moved)
    await upsert_health_metrics(session, repo_id, metrics)
    if rewritten:
        await upsert_health_findings(
            session,
            repo_id,
            [f for r in rewritten for f in r.findings],
            file_paths=[r.file_path for r in rewritten],
            keep_dimension="performance",
        )


def _dependents(report: Any) -> Any:
    """How many use each file. ``None`` when the pass that counts them is incomplete: the
    stored counts then stay."""
    usage = None if getattr(report, "incomplete", None) else getattr(report, "usage", None)
    return None if usage is None else usage.dependents


def _payoff_context(report: Any, repo_path: Any, commit: str | None) -> Any:
    from repowise.core.persistence.crud import PayoffContext
    from repowise.core.pipeline.persist import path_liveness

    return PayoffContext(
        fact_rows=getattr(report, "function_facts", None),
        is_live=path_liveness(repo_path),
        commit=commit,
    )


async def _persist_neighbour_plans(
    session: Any, repo_id: str, report: Any, commit: str | None, repo_path: Any
) -> int:
    """Store the plans other files moved, and who uses the files of every plan.

    Returns how much moved: the finalizers then have to run.
    """
    from repowise.core.persistence.crud import recount_plan_callers, upsert_moved_plans

    dependents = _dependents(report)
    moved = 0
    for kind in getattr(report, "neighbour_plans", None) or []:
        moved += await upsert_moved_plans(
            session,
            repo_id,
            kind.plans,
            file_paths=kind.file_paths,
            refactoring_type=kind.refactoring_type,
            payoff=_payoff_context(report, repo_path, commit),
            users_known=dependents is not None,
        )
    if dependents is not None:
        moved += await recount_plan_callers(session, repo_id, dependents)
    return moved


def _refreshed_metric(refreshed: Any, stored: Any, commit: str | None) -> dict:
    """The stored metric row with the rescored numbers written over it.

    A dict rather than a dataclass so the fields this pass cannot know — the
    complexity and coverage columns, which need a parse — keep their stored
    values instead of being reset to a default.

    ``commit`` is the one the row was rescored against: its history is read at
    it, and the file is unchanged since its last parse. Keeping the old stamp
    made the newest row name a commit 100 behind, which the health basis
    reads. Set here, not as the writer's default, so an unreadable HEAD
    clears the stamp: "not recorded" is honest and the old commit is not.
    """
    # A file health never walked carries no complexity figures either, which
    # also clears the ones a store written before that rule kept.
    walked = refreshed.score is not None
    return {
        "file_path": refreshed.file_path,
        "analyzed_commit": commit,
        "score": refreshed.score,
        "max_ccn": stored.max_ccn if walked else None,
        "max_nesting": stored.max_nesting if walked else None,
        "nloc": stored.nloc,
        "duplication_pct": stored.duplication_pct,
        "has_test_file": stored.has_test_file,
        "line_coverage_pct": stored.line_coverage_pct,
        "branch_coverage_pct": stored.branch_coverage_pct,
        "module": stored.module,
        "defect_score": refreshed.defect_score,
        "maintainability_score": refreshed.maintainability_score,
        "performance_score": refreshed.performance_score,
        "structure_deduction": refreshed.structure_deduction,
        "history_deduction": refreshed.history_deduction,
        "is_test": stored.is_test,
        "code_origin": getattr(stored, "code_origin", None),
    }


async def _settle_history(
    session: Any,
    repo_id: str,
    report: Any,
    changed_paths: list[str],
    repo_path: Any,
    timings: PhaseTimings | None,
) -> None:
    """Bring every file's history findings and score to the metadata of this run."""
    from repowise.core.pipeline.persist import leave_out_false_positives

    # Per-function blame rollup for the changed files (keeps git_function_blame
    # current between full indexes; FULL git tier only — empty otherwise).
    fn_blame_rows = getattr(report, "function_blame_rows", None)
    blamed = getattr(report, "function_blame_files", None) or set()
    if fn_blame_rows or blamed:
        from repowise.core.persistence.crud import replace_git_function_blame_for_files

        await replace_git_function_blame_for_files(
            session, repo_id, fn_blame_rows or [], file_paths=blamed
        )
    # The refresh below judges every file by the bar these counts give.
    await _put_in_function_churn(session, repo_id, report, changed_paths)
    # Only a full index rewrites the whole population, so rows an older version
    # scored for prose or configuration go here rather than lingering in the
    # average, and rows written before ``is_test`` existed get it from their
    # path. Both before the refresh, which should not re-score a row that is
    # about to be deleted.
    from repowise.core.persistence.crud import (
        backfill_is_test,
        clear_unanalysed_scores,
        prune_unscored_health_rows,
    )

    with timed(timings, "persist.health.repairs"):
        await prune_unscored_health_rows(session, repo_id)
        await clear_unanalysed_scores(session, repo_id)
        await backfill_is_test(session, repo_id)
    # Then every file's git-derived markers, against the metadata the git step
    # just stored. The files this run walked too: the analysis scored them
    # before the git step re-ranked the table, so a percentile-gated marker
    # (prior defects, change entropy) could miss a file this range moved past
    # its gate. Before the snapshot, or the trend would describe the store as it
    # stood one update ago.
    if repo_path is not None:
        with timed(timings, "persist.health.history"):
            try:
                # Its reads too: on Postgres a failed one would fail the whole health write.
                async with session.begin_nested():
                    await refresh_unchanged_history(session, repo_id, repo_path, skip_paths=set())
            except Exception as exc:
                # Never fails the run: the next update re-derives the whole thing
                # from the stored git metadata, so nothing is stranded behind.
                logger.debug("health_history_refresh_skipped", repo_id=repo_id, error=str(exc))
    # For the files the refresh passes over, such as generated ones.
    await leave_out_false_positives(session, repo_id)


async def compose_refactoring_queue(session: Any, repo_id: str) -> None:
    """Fold the stored plans into the refactoring queue, whole or not at all.

    For a caller of :func:`persist_partial_health` that told it to leave the queue: the
    queue reads the decisions and governance findings an update settles last.
    """
    from repowise.core.analysis.test_collection import one_test_lookup
    from repowise.core.persistence.crud import finalize_refactoring_opportunities
    from repowise.core.pipeline.persist import _analyzed_commit

    async with session.begin_nested():
        commit = await _analyzed_commit(session, repo_id)
        with one_test_lookup(session):
            await finalize_refactoring_opportunities(session, repo_id, analyzed_commit=commit)


async def persist_partial_health(
    session: Any,
    repo_id: str,
    report: Any,
    repo_path: Any = None,
    *,
    timings: PhaseTimings | None = None,
    compose_queue: bool = True,
) -> bool:
    """Upsert health findings + metrics for the changed-files subset.

    Unlike ``persist_pipeline_result`` (which delete-then-inserts the
    whole repo), this writer only touches rows whose ``file_path`` is in
    the partial report — so unchanged files keep their existing findings
    and metrics across an incremental ``repowise update``.

    ``timings`` records each step under ``persist.health.*``. The steps after
    the scoped writes are repository-wide, so ``persist.health`` alone cannot
    say which of them an update pays for.

    Without *compose_queue* the refactoring queue still describes the plans from before.
    Returns whether it does: the caller owes :func:`compose_refactoring_queue` in the
    same transaction.
    """
    from repowise.core.analysis.lineage import similar_by_source
    from repowise.core.analysis.test_collection import one_test_lookup
    from repowise.core.evidence.hotness import refresh_symbol_hotness
    from repowise.core.persistence.crud import (
        finalize_performance_opportunities,
        finalize_refactoring_opportunities,
        refresh_health_classifications,
        upsert_health_findings,
        upsert_health_metrics,
        upsert_refactoring_suggestions,
        write_function_facts,
    )
    from repowise.core.persistence.crud.analysis.health import save_model_reads
    from repowise.core.pipeline.persist import (
        _analyzed_commit,
        persist_skipped_generated_placeholders,
    )

    await persist_skipped_generated_placeholders(
        session,
        repo_id,
        repo_path=repo_path,
        analyzed_commit=await _analyzed_commit(session, repo_id),
    )

    # Graph classification can change even when no source file was analysed.
    await refresh_health_classifications(session, repo_id, repo_root=repo_path)

    changed_paths = sorted(
        set(getattr(report, "authoritative_paths", None) or ())
        or {m.file_path for m in report.metrics or []}
    )
    performance_paths = sorted(
        set(getattr(report, "performance_authoritative_paths", None) or ()) - set(changed_paths)
    )
    renames = getattr(report, "renamed_paths", None) or {}
    departed = {*renames, *(getattr(report, "deleted_paths", None) or ())}
    gone = departed.difference(changed_paths)
    # Nothing scored and no finding moved in another file.
    if not changed_paths and not performance_paths and not getattr(report, "neighbours", None):
        # A deleted test or caller still leaves the rows of the functions it reached.
        if getattr(report, "function_facts", None) is not None:
            with timed(timings, "persist.health.facts"):
                await write_function_facts(
                    session,
                    repo_id,
                    (),
                    file_paths=(),
                    roles=getattr(report, "execution_roles", None),
                    tests=getattr(report, "function_tests", None),
                )
        # Measured functions still follow the new commit and any deleted ones.
        with timed(timings, "persist.health.hotness"):
            await refresh_symbol_hotness(
                session,
                repo_id,
                head_commit=await _analyzed_commit(session, repo_id),
                repo_path=repo_path,
                gone=gone,
            )
        # A deleted file still moves the plans that named it or that it used.
        async with session.begin_nested():
            commit = await _analyzed_commit(session, repo_id)
            moved = await _persist_neighbour_plans(session, repo_id, report, commit, repo_path)
            if moved and compose_queue:
                await finalize_refactoring_opportunities(session, repo_id, analyzed_commit=commit)
        return bool(moved) and not compose_queue
    analyzed_commit = await _analyzed_commit(session, repo_id)
    # One savepoint over the findings and everything derived from them. This
    # writer's caller logs a failed step and carries on to commit the rest of
    # the run, so without the savepoint a rebuild that failed halfway would
    # leave the queue describing findings that were never stored.
    async with session.begin_nested():
        if changed_paths:
            await upsert_health_metrics(
                session,
                repo_id,
                report.metrics or [],
                analyzed_commit=analyzed_commit,
            )
            await upsert_health_findings(
                session, repo_id, list(report.findings or []), file_paths=changed_paths
            )
        if performance_paths:
            await upsert_health_findings(
                session,
                repo_id,
                list(report.findings or []),
                file_paths=performance_paths,
                dimension="performance",
            )
        await save_model_reads(session, repo_id, report)
        await _persist_neighbours(
            session, repo_id, getattr(report, "neighbours", None) or [], analyzed_commit
        )
        # Refactoring suggestions for the changed files only (unchanged files
        # keep theirs). Scoped reconciliation across the full changed-file set,
        # so a file that became clean has its plans resolved rather than left
        # standing, and a plan that survived the edit keeps its id.
        if changed_paths:
            await upsert_refactoring_suggestions(
                session,
                repo_id,
                [
                    suggestion
                    for suggestion in (getattr(report, "refactoring_suggestions", None) or [])
                    if suggestion.refactoring_type != "performance_fix"
                ],
                file_paths=changed_paths,
                users_known=_dependents(report) is not None,
                # Before the facts below replace the stored ones: those are the
                # measures a resolved plan was detected against.
                payoff=_payoff_context(report, repo_path, analyzed_commit),
            )
        await _persist_neighbour_plans(session, repo_id, report, analyzed_commit, repo_path)
        # Facts for the files this run walked; roles and nearest tests for every
        # stored row, written only where they moved. No rows means no graph to
        # key them on: the stored ones stay. Before the finalizers, which read
        # each plan's nearest tests off these rows.
        fact_rows = getattr(report, "function_facts", None)
        if fact_rows is not None:
            with timed(timings, "persist.health.facts"):
                await write_function_facts(
                    session,
                    repo_id,
                    fact_rows,
                    file_paths={*changed_paths, *performance_paths},
                    roles=getattr(report, "execution_roles", None),
                    tests=getattr(report, "function_tests", None),
                    # Where a moved function came from: its file was deleted or renamed away.
                    departed=departed,
                    renames=renames,
                    commit=analyzed_commit,
                    similar=similar_by_source(repo_path, getattr(report, "base_commit", None)),
                )
        # The measured functions follow the facts just written: ids, lineage
        # and bodies. Nothing is read past one lookup without stored evidence.
        with timed(timings, "persist.health.hotness"):
            await refresh_symbol_hotness(
                session, repo_id, head_commit=analyzed_commit, repo_path=repo_path, gone=gone
            )
        # Before the finalizers: both read the findings and scores this settles, and a
        # finding it rewrites gets a new id, which the plans name.
        await _settle_history(session, repo_id, report, changed_paths, repo_path, timings)
        # A partial run sees a subset of the findings, so the plans and the
        # queue it would derive are a subset too. Both are rebuilt here instead,
        # from the merged stored rows, by the same writer the full path uses.
        # That is what makes the two paths agree, and it retires the file-scoped
        # plan bookkeeping that used to try to reach a shared intervention from
        # its callers.
        with one_test_lookup(session):
            with timed(timings, "persist.health.finalize_performance"):
                await finalize_performance_opportunities(
                    session,
                    repo_id,
                    analyzed_commit=analyzed_commit,
                    plan_policy=getattr(report, "performance_plan_policy", None),
                    execution_roles=getattr(report, "execution_roles", None),
                )
            # Repository-wide, like the queue above and for the same reason: an
            # opportunity folds a file's plans, and a file this run did not touch
            # can still lose one when a cross-file plan elsewhere resolves.
            if compose_queue:
                with timed(timings, "persist.health.finalize_refactoring"):
                    await finalize_refactoring_opportunities(
                        session, repo_id, analyzed_commit=analyzed_commit
                    )
    return not compose_queue
