"""Thin CLI delegators to :mod:`repowise.core.pipeline.incremental`.

These wrap the core incremental rebuild/analysis helpers so the update flow
(and the config-triggered re-score path) share one traverse/parse/build step,
routing core log output through the CLI ``console``.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from repowise.cli.helpers import console, run_async
from repowise.core.pipeline import PhaseTimings, timed


def _build_update_vector_store(
    repo_path: Any,
    cfg: dict,
    degraded: list[str] | None = None,
    *,
    required: bool = False,
    summaries: bool = False,
) -> Any | None:
    """Build the shared page/decision vector store for the update path.

    Phase-2 follow-up + Phase-3 requirement: ``repowise update`` historically
    upserted decisions *without* a vector store, so semantic dedup, decision
    search visibility, and supersession detection were all off on incremental
    runs. We mirror ``init``'s store construction (``.repowise/vectors``, so
    previously-embedded decisions are matchable; an unreadable store fails on
    first use, not here).
    Returns ``None`` on any failure; the decision upsert still works without
    it. A failure is recorded in *degraded* (when given) so the run's degraded
    panel says why semantic dedup is off instead of silently skipping it
    (issue #1370).

    *summaries*: page generation reads earlier summaries from this store, so a
    keyless embedder still gets one (see ``build_vector_store``).
    """
    try:
        from repowise.cli.providers import build_embedder, build_vector_store, resolve_embedder
        from repowise.cli.providers.vector_store import _mock_would_clobber, store_holds_vectors
        from repowise.core.persistence.vector_store.numpy_store import vectors_dir
        from repowise.core.providers.embedding import is_semantic_embedder

        embedder = build_embedder(resolve_embedder(cfg.get("embedder"), repo_path=repo_path), repo_path)
        store = build_vector_store(repo_path, embedder, summaries=summaries)
        # A keyless run gets no store by design, and a keyless-width store it
        # leaves alone needs no refresh; a refused write into a real one does.
        store_dir = vectors_dir(repo_path)
        if (
            required
            and store is None
            and store_holds_vectors(store_dir)
            and (is_semantic_embedder(embedder) or _mock_would_clobber(store_dir, embedder))
        ):
            raise RuntimeError(_REFRESH_REFUSED)
        return store
    except Exception as exc:
        if degraded is not None:
            degraded.append(f"Decision vector store: {type(exc).__name__}: {exc}")
        if required:
            raise
        return None


_REFRESH_REFUSED = "the configured embedder cannot safely refresh the existing vector index"


def _vector_refresh_required(run: Any) -> bool:
    """Whether this run fails when the vector index cannot take its writes.

    The docs path refreshes vectors on any traversal or generation change; an
    index-only run only when it re-renders a template wiki for a config
    rebuild. Both vector-store builds take ``required`` from here, and so does
    the up-front check, so the three cannot disagree.
    """
    from repowise.core.docs_mode import resolve_docs_mode

    config = run.config
    if not (config.traversal_changed or config.generation_changed):
        return False
    if not run.index_only:
        return True
    return (
        config.rebuild_required
        and not run.defer_docs
        and resolve_docs_mode(run.state) == "deterministic"
    )


def _replace_changed_model(run: Any, store: Any) -> None:
    """Let a run that embeds every page again drop the vectors of an earlier model.

    Vectors of two models cannot be ranked together, and a store of the same
    width takes both. Decisions and document sections share the store, and an
    update embeds only the changed ones, so the run says how to get them back.
    """
    from repowise.cli.helpers import run_async, warn
    from repowise.core.persistence.vector_store import NumpyVectorStore

    if not (
        isinstance(store, NumpyVectorStore)
        and run.config.generation_changed
        and _vector_refresh_required(run)
        and run_async(store.holds_other_model())
    ):
        return
    store.enable_reindex_replacement()
    if any(i.startswith(("decision:", "document_section:")) for i in run_async(store.list_page_ids())):
        warn(
            "The embedding model changed: semantic search misses decisions and document "
            "sections until you run `repowise reindex`."
        )


def _embedder_pinned_to_mock(cfg: dict) -> bool:
    """Whether the run's embedder is mock by choice (env or config), which no key changes."""
    import os

    pinned = os.environ.get("REPOWISE_EMBEDDER", "").strip() or cfg.get("embedder") or ""
    return str(pinned).strip().lower() == "mock"


def _refuse_unsafe_vector_refresh(run: Any, *, can_prompt: bool) -> None:
    """Stop before the index rebuild when the vector write later in this run would be refused.

    The refusal in :func:`_build_update_vector_store` is right, but it fires in
    the decision pass, after the index rebuild and analysis, so a run could
    work for many minutes to fail on a fact it had at the start.

    *can_prompt*: the docs pass may still ask for a provider key, and a key
    typed there can give the embedder the key it lacks now. Such a run is left
    to the late check unless the embedder is pinned to mock, which no key
    changes.
    """
    from repowise.cli.errors import reasoned_error
    from repowise.cli.providers import build_embedder, resolve_embedder
    from repowise.cli.providers.vector_store import (
        _mock_would_clobber,
        existing_vector_dim,
        store_holds_vectors,
    )
    from repowise.core.persistence.vector_store.numpy_store import vectors_dir
    from repowise.core.providers.embedding.base import MockEmbedder

    if not _vector_refresh_required(run):
        return
    pinned_mock = _embedder_pinned_to_mock(run.cfg)
    if can_prompt and not pinned_mock:
        return
    store_dir = vectors_dir(run.repo_path)
    # Only a real-width store can be clobbered: skip building the embedder
    # (and repeating its fallback warning) for anything else.
    if not store_holds_vectors(store_dir) or existing_vector_dim(store_dir) in (
        None,
        MockEmbedder.dimensions,
    ):
        return
    embedder = build_embedder(
        resolve_embedder(run.cfg.get("embedder"), repo_path=run.repo_path), run.repo_path
    )
    if not _mock_would_clobber(store_dir, embedder):
        return
    fix = (
        "Name the embedder that built it (repowise config set embedder <name>)"
        if pinned_mock
        else "Set the API key for the embedder that built it"
    )
    message = (
        f"Update stopped before rebuilding the index: {_REFRESH_REFUSED}. "
        f"{store_dir} holds {existing_vector_dim(store_dir)}-wide vectors from a real "
        f"embedder, and this run has none. {fix}, then run repowise update again."
    )
    if run.emitter is not None:
        run.emitter.error(message)
    raise reasoned_error(message, reason="embedder_cannot_refresh")


def _build_filtered_changed_paths(file_diffs: list, exclude_patterns: list[str]) -> list[str]:
    """Extract paths from file_diffs, filtering out excluded patterns."""
    from repowise.core.pipeline.incremental import build_filtered_changed_paths

    return build_filtered_changed_paths(file_diffs, exclude_patterns)


def _build_repo_graph(
    repo_path: Any,
    exclude_patterns: list[str],
    *,
    collect_sources: bool = False,
    include_submodules: bool = False,
    include_nested_repos: bool = False,
) -> tuple[list, dict[str, bytes], Any, Any, int]:
    """Traverse + parse the repo and build the graph (+ framework-aware edges).

    Delegates to :mod:`repowise.core.pipeline.incremental` — the logic moved
    to core so workspace updates can reuse the incremental path. Shared by
    the incremental rebuild path (:func:`_rebuild_graph_and_git`) and the
    config-triggered re-score path (:func:`_run_full_health_rescore`).
    """
    from repowise.core.pipeline.incremental import build_repo_graph

    return build_repo_graph(
        repo_path,
        exclude_patterns,
        collect_sources=collect_sources,
        include_submodules=include_submodules,
        include_nested_repos=include_nested_repos,
        log=console.print,
    )


def _rebuild_graph_and_git(
    repo_path: Any,
    file_diffs: list,
    cfg: dict,
    exclude_patterns: list[str],
    git_tier: str | None = None,
    include_submodules: bool = False,
    include_nested_repos: bool = False,
    idle_decay_sink: dict[str, dict] | None = None,
    force_full_git: bool = False,
    retry_prune: bool = False,
    git_summary_sink: list[Any] | None = None,
    timings: PhaseTimings | None = None,
    fresh_communities: bool = False,
) -> tuple[list, dict[str, bytes], Any, Any, int, dict[str, dict]]:
    """Re-traverse + parse the repo, rebuild the graph (+ framework edges), and
    re-index git metadata for the changed files.

    ``idle_decay_sink``, when provided, is filled with decay-only partial rows
    for idle files whose time-decayed history the anchor advance recovered
    (issue #728); the caller feeds them straight to the git persist step.

    ``git_tier`` is the persisted ``state.json:git_tier`` value: a fast-mode
    (ESSENTIAL) repo must not pay per-file blame on every update for signals
    its index never had. Unknown/missing values fall back to FULL, matching
    the historical behavior for legacy state files.

    ``include_submodules`` / ``include_nested_repos`` are likewise read from
    state.json: a repo indexed with ``init --include-submodules`` must not
    silently drop its submodule files on every incremental update. Missing
    keys fall back to False (legacy behavior).

    Delegates to :mod:`repowise.core.pipeline.incremental` — the logic moved
    to core so workspace updates can reuse the incremental path.

    Returns ``(parsed_files, source_map, graph_builder, repo_structure,
    file_count, git_meta_map)``.
    """
    from repowise.core.pipeline.incremental import rebuild_graph_and_git
    from repowise.core.pipeline.incremental.feature import incremental_graph_enabled

    return run_async(
        rebuild_graph_and_git(
            repo_path,
            file_diffs,
            cfg,
            exclude_patterns,
            git_tier=git_tier,
            include_submodules=include_submodules,
            include_nested_repos=include_nested_repos,
            idle_decay_sink=idle_decay_sink,
            force_full_git=force_full_git,
            retry_prune=retry_prune,
            git_summary_sink=git_summary_sink,
            log=console.print,
            timings=timings,
            # Re-resolve only the changed files when that is
            # provably equivalent to a rebuild (see pipeline.incremental.surface).
            patch_graph=incremental_graph_enabled(),
            fresh_communities=fresh_communities,
        )
    )


def _refresh_knowledge_graph(
    repo_path: Any,
    parsed_files: list,
    graph_builder: Any,
    repo_structure: Any,
    git_meta_map: dict,
    dead_code_report: Any,
    prior_fingerprint: str | None,
    changed_paths: list[str],
    git_decay_map: dict[str, dict],
    exclude_patterns: list[str] | None,
    failures: list[str],
) -> Any | None:
    """Rebuild the KG skeleton + curation when the graph shape changed.

    Delegates to :mod:`repowise.core.pipeline.incremental`. Returns ``None``
    when the graph fingerprint is unchanged (artifact already current) or the
    rebuild failed (keep the prior artifact; the reason goes to *failures*).
    """
    from repowise.core.pipeline.incremental import refresh_knowledge_graph

    return run_async(
        refresh_knowledge_graph(
            repo_path,
            parsed_files,
            graph_builder,
            repo_structure,
            git_meta_map,
            dead_code_report,
            prior_fingerprint=prior_fingerprint,
            changed_paths=changed_paths,
            git_decay_map=git_decay_map,
            exclude_patterns=exclude_patterns,
            log=console.print,
            failures=failures,
        )
    )


def _load_stored_git_meta(repo_path: Any) -> dict[str, dict]:
    """Persisted per-file git fields for the dead-code analyzer.

    Delegates to :mod:`repowise.core.pipeline.incremental`. Best-effort: an
    unreadable store yields ``{}``.
    """
    from repowise.core.pipeline.incremental import load_stored_git_meta

    return run_async(load_stored_git_meta(repo_path, log=console.print))


def _load_stored_function_mod_p80(repo_path: Any) -> int | None:
    """Repo-wide p80 of per-function modification counts from the blame rollup.

    Delegates to :mod:`repowise.core.pipeline.incremental`. The incremental
    health pass uses this so the Function Hotspot gate is scored against the
    full repo, not the changed-files subset (issue #1484). Best-effort:
    ``None`` when the rollup has not been persisted (or the store is
    unreadable).
    """
    from repowise.core.pipeline.incremental import load_stored_function_mod_p80

    return run_async(load_stored_function_mod_p80(repo_path, log=console.print))


def _load_stored_file_signals(repo_path: Any) -> dict[str, Any] | None:
    """What the index says of each file that a change elsewhere can move."""
    from repowise.core.pipeline.incremental import load_stored_file_signals

    return run_async(load_stored_file_signals(repo_path, log=console.print))


def _load_stored_performance_callers(repo_path: Any, file_diffs: list[Any]) -> set[str] | None:
    """Old-side caller evidence for changed/deleted performance sinks."""
    from repowise.core.pipeline.incremental import load_stored_performance_callers

    changed_paths = {diff.path for diff in file_diffs}
    changed_paths.update(diff.old_path for diff in file_diffs if getattr(diff, "old_path", None))
    return run_async(load_stored_performance_callers(repo_path, changed_paths, log=console.print))


def _run_partial_analysis(
    repo_path: Any,
    graph_builder: Any,
    git_meta_map: dict,
    parsed_files: list,
    file_diffs: list,
    source_map: dict[str, bytes] | None = None,
    stored_git_meta: dict[str, dict] | None = None,
    git_decay_map: dict[str, dict] | None = None,
    stored_performance_callers: set[str] | None = None,
    repo_function_mod_p80: int | None = None,
    stored_file_signals: dict[str, Any] | None = None,
    timings: PhaseTimings | None = None,
    dead_code: bool = True,
    base_ref: str | None = None,
) -> tuple[Any, Any]:
    """Run partial code-health + repo-wide dead-code analysis.

    Delegates to :mod:`repowise.core.pipeline.incremental` — the logic moved
    to core so workspace updates can reuse the incremental path.

    Returns ``(partial_health_report, dead_code_report)`` — either may be
    ``None`` if its analysis failed (both are best-effort).
    """
    from repowise.core.pipeline.incremental import (
        load_stored_coverage_map,
        run_partial_analysis,
    )

    # Same row as the caller's stored reads: the table accumulates repeats.
    with timed(timings, "analysis.stored_reads"):
        coverage_map = run_async(load_stored_coverage_map(repo_path, log=console.print))
    return run_partial_analysis(
        repo_path,
        graph_builder,
        git_meta_map,
        parsed_files,
        file_diffs,
        source_map=source_map,
        stored_git_meta=stored_git_meta,
        git_decay_map=git_decay_map,
        stored_performance_callers=stored_performance_callers,
        repo_function_mod_p80=repo_function_mod_p80,
        stored_file_signals=stored_file_signals,
        coverage_map=coverage_map,
        log=console.print,
        timings=timings,
        dead_code=dead_code,
        base_ref=base_ref,
    )


def _run_doc_drift_partial(
    graph_builder: Any,
    source_map: dict[str, bytes] | None,
    *,
    repo_path: Any | None = None,
    timings: PhaseTimings | None = None,
    base_ref: str | None = None,
    file_diffs: Sequence[Any] = (),
) -> Any | None:
    """Re-check the repo's markdown against the tree. Delegates to core."""
    from repowise.core.pipeline.incremental import DocDriftUpdate, run_doc_drift_partial

    return run_doc_drift_partial(
        graph_builder,
        source_map,
        repo_path=repo_path,
        log=console.print,
        timings=timings,
        update=DocDriftUpdate.from_file_diffs(base_ref, file_diffs),
    )
