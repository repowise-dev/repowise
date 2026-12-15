"""Shared LLM page-generation core for ``repowise init``.

Both the single-repo flow (:mod:`.command`) and the per-repo workspace flow
(:mod:`.workspace`) need the same four steps — pick a coverage level, estimate
cost, gate on the estimate, then run generation + knowledge-graph enrichment and
flush the cost ledger. Those steps used to be copy-pasted across the two flows;
they now live here once, with the callers supplying only their distinct
rendering and control-flow (the single-repo flow prints a full plan table and
returns a "declined" flag; the workspace flow prints a compact line and raises
:class:`CostGateDeclined`).
"""

from __future__ import annotations

import contextlib
from collections import Counter
from pathlib import Path
from typing import Any

import structlog
from rich.markup import escape

# The cost-gate helpers moved to ``repowise.cli.cost_gate`` so ``init`` and
# ``generate`` share one gate. Re-exported here for the callers that still
# import them from this module (init's command + workspace flows).
from repowise.cli.cost_gate import (
    COST_GATE_USD,
    CostGateDeclined,
    confirm_cost_gate,
    cost_gate_blocks,
    cost_gate_declined,
    embedding_note,
    format_cost,
)
from repowise.cli.helpers import console, run_async
from repowise.cli.providers import (
    build_cost_tracker,
    build_embedder,
    build_vector_store,
    flush_cost_tracker,
)
from repowise.cli.ui import (
    OK,
    WARN,
    progress_steps,
)
from repowise.cli.ui.glyphs import glyph
from repowise.cli.ui.mascot import owl_status
from repowise.core.generation.models import (
    STUB_FALLBACK_ERROR,
    count_stub_fallbacks,
    is_stub_fallback,
)

logger = structlog.get_logger(__name__)

__all__ = [
    "COST_GATE_USD",
    "CostGateDeclined",
    "announce_file_page_cap",
    "concept_page_count",
    "confirm_cost_gate",
    "cost_gate_blocks",
    "cost_gate_declined",
    "embedding_note",
    "estimate_generation",
    "format_cost",
    "page_type_label",
    "run_repo_generation",
]


def estimate_generation(
    *,
    result: Any,
    gen_config: Any,
    provider: Any,
    repo_path: Any,
    skip_tests: bool,
    skip_infra: bool,
    embedder: str | None = None,
) -> tuple[list[Any], Any]:
    """Build the generation plan and price it, embedding included. One plan, one estimate.

    Every structural page type is free, and the concept tree is a total cover of
    the production files, so there is nothing to ration and no coverage level to
    pick. The spend is the concept tree plus the repo-wide synthesis pages, and
    it is a single number.

    Returns ``(plans, estimate)``.
    """
    from repowise.cli.cost_estimator import build_generation_plan, estimate_cost
    from repowise.cli.providers.embedders import resolve_embedding_model

    # Curated modules from the in-memory index result, so the plan/cost
    # estimate selects the same module set generation will (the artifact
    # file is not on disk yet during a fresh init).
    kg_modules = getattr(getattr(result, "knowledge_graph_result", None), "modules", None) or None

    plans = build_generation_plan(
        result.parsed_files,
        result.graph_builder,
        gen_config,
        skip_tests,
        skip_infra,
        kg_modules=kg_modules,
        git_meta_map=result.git_meta_map,
    )
    est = estimate_cost(
        plans,
        provider.provider_name,
        provider.model_name,
        repo_path=repo_path,
        embedder=embedder,
        embedding_model=resolve_embedding_model(embedder, repo_path=repo_path)
        if embedder
        else None,
    )
    return plans, est


def concept_page_count(plans: list[Any]) -> int:
    """The number of concept pages a model writes, for the cost question.

    ``module_page`` is the concept tree; it dominates the bill and is the count
    the question names. ``repo_overview``, ``architecture_diagram`` and
    ``onboarding`` also cost tokens but are few and fixed, so they ride inside
    the dollar estimate rather than the headline count.
    """
    return next((p.count for p in plans if p.page_type == "module_page"), 0)


# Every page type, in the order it reads best, with the two plain-English forms
# the init screen needs: a row label for the generation plan table, and a short
# noun for the one-line structural summary under it. One table so the plan, the
# summary and the cost question can never call the same page three things —
# ``module_page`` in the table, "concept pages" in the price, "subsystem pages"
# in the mode panel was the old state.
_PAGE_TYPE_LABELS: tuple[tuple[str, str, str], ...] = (
    ("module_page", "Subsystem pages", "subsystem"),
    ("flow_page", "Walkthrough pages", "walkthrough"),
    ("repo_overview", "Repo overview", "overview"),
    ("architecture_diagram", "Architecture diagram", "diagram"),
    ("onboarding", "Onboarding pages", "onboarding"),
    ("file_page", "File pages", "file"),
    ("api_contract", "API contract pages", "API"),
    ("symbol_spotlight", "Symbol spotlights", "symbol"),
    ("scc_page", "Dependency cycle pages", "cycle"),
    ("infra_page", "Infrastructure pages", "infra"),
)

_ROW_LABELS: dict[str, str] = {pt: row for pt, row, _ in _PAGE_TYPE_LABELS}


def page_type_label(page_type: str) -> str:
    """Plain-English row label for a page type id.

    Falls back to a readable form of the id itself, so a page type added to the
    generator but not to the table above degrades to ``"Scc page"`` rather than
    to a silent hole.
    """
    return _ROW_LABELS.get(page_type) or page_type.replace("_", " ").capitalize()


def folder_coverage_override(rules: tuple[str, ...]) -> dict[str, Any]:
    """``--folder-coverage`` as a GenerationConfig override; absent, config.yaml decides."""
    if not rules:
        return {}
    from repowise.core.generation.folder_coverage import parse_folder_coverage

    return {"folder_coverage": parse_folder_coverage(rules)}


def folder_coverage_lines(plans: list[Any]) -> list[str]:
    """One ``src/core: 12 of 12 files get a page`` line per folder floor (#633)."""
    return [
        f"{glob}: {documented:,} of {eligible:,} files get a page"
        for plan in plans
        for glob, documented, eligible in getattr(plan, "folder_coverage", None) or []
    ]


def structural_page_summary(plans: list[Any]) -> str:
    """Return e.g. ``"3622 pages rendered from structure, free: 2947 file, ..."``.

    The headline cost question names only the pages a model writes, which leaves
    the much larger total looking unexplained — and hides that repowise renders
    file, API and symbol pages from the code itself with no provider call. This
    is the one line that says so. Empty string when there are none.
    """
    counts = {p.page_type: p.count - p.model_count for p in plans if p.count > p.model_count}
    total = sum(counts.values())
    if not total:
        return ""
    parts = [f"{counts[pt]} {short}" for pt, _, short in _PAGE_TYPE_LABELS if counts.get(pt)]
    return f"{total} more pages built from code, no model, no cost: " + ", ".join(parts)


def announce_file_page_cap(
    parsed_files: list[Any],
    gen_config: Any,
    *,
    git_meta_map: dict[str, dict[str, Any]] | None = None,
) -> None:
    """Say so when the file bucket is being bounded, and how to undo it.

    A cap the user chose needs no explanation, but the one the size policy applies
    on its own would otherwise show up only as a page count nobody asked for. Both
    are printed, since a run that emits fewer pages than there are files should say
    which files it kept and how to ask for all of them.
    """
    from repowise.core.generation.selection import auto_file_page_cap, count_eligible_file_pages

    requested = getattr(gen_config, "max_file_pages", None)
    if requested == 0:
        return  # explicitly uncapped: nothing is being held back
    documentable = count_eligible_file_pages(parsed_files, git_meta_map)
    cap = requested if requested else auto_file_page_cap(documentable)
    if not cap or cap >= documentable:
        return

    reason = "this repo's size" if requested is None else "your setting"
    console.print(
        f"  [dim]File pages: keeping the top [bold]{cap:,}[/bold] of about "
        f"{documentable:,} by importance ({reason}). File pages cost no model "
        "tokens, so this bounds documentation size and search noise, not spend. Pass "
        "[bold]--max-file-pages 0[/bold] for one page per file.[/dim]"
    )


def _enrich_knowledge_graph(
    *,
    result: Any,
    provider: Any,
    gen_config: Any,
    generated_pages: list[Any],
    verbose: bool,
) -> None:
    """Best-effort KG enrichment (layers + tour) in place on ``result``.

    ``verbose`` renders a status spinner + outcome line (single-repo flow); the
    quiet path (workspace flow) swallows failures silently so one repo's KG
    error never aborts the workspace loop.
    """
    kg = getattr(result, "knowledge_graph_result", None)
    if kg is None or provider is None:
        return

    from repowise.core.generation.knowledge_graph import enrich_knowledge_graph

    def _run() -> Any:
        return run_async(
            enrich_knowledge_graph(
                kg_skeleton=kg,
                llm_client=provider,
                graph_builder=result.graph_builder,
                repo_structure=result.repo_structure,
                tech_stack=result.tech_stack,
                generated_pages=generated_pages,
                reasoning=gen_config.reasoning,
            )
        )

    if not verbose:
        with contextlib.suppress(Exception):
            result.knowledge_graph_result = _run()
        return

    with owl_status(console, f"  Enriching knowledge graph (layers + tour){glyph('ellipsis')}"):
        try:
            result.knowledge_graph_result = _run()
            enriched = result.knowledge_graph_result
            console.print(
                f"  [{OK}]{glyph('ok')}[/] KG enriched: "
                f"{len(enriched.layers)} layers, {len(enriched.tour)} tour steps"
            )
        except Exception as exc:
            # Optional enrichment: the reason goes to the log (shown with -v).
            logger.warning("kg_enrichment_skipped", error=f"{type(exc).__name__}: {exc}")
            console.print(
                "  [dim]Knowledge graph layers and tour were skipped; run with -v to see why.[/dim]"
            )


def _checkpoint_failed_page_ids(repo_path: Path | str, result: Any) -> list[str]:
    """Failed page ids read back from the jobs directory, for a run that did not report."""
    jobs_dir = Path(repo_path) / ".repowise" / "jobs"
    if not jobs_dir.exists():
        return []
    with contextlib.suppress(Exception):
        from repowise.core.generation import JobSystem

        js = JobSystem(jobs_dir)
        job_id = getattr(result, "job_id", None)
        if job_id:
            return js.get_checkpoint(job_id).failed_page_ids
        jobs = js.list_jobs()
        if jobs:
            return jobs[0].failed_page_ids
    return []


def _generation_cost_tracker(
    deterministic: bool, cost_tracker: Any | None, repo_path: Any, result: Any
) -> Any | None:
    """The run's tracker, a fresh one when indexing built none, ``None`` without a model."""
    if deterministic:
        return None
    if cost_tracker is not None:
        return cost_tracker
    return build_cost_tracker(repo_path, result.repo_name)


def _run_vector_store(repo_path: Path, embedder_impl: Any, *, summaries: bool, verbose: bool) -> Any:
    """The store this run embeds into.

    A model run reads earlier pages' summaries back from it (*summaries*); a
    template run does not, so a keyless one builds no vector store at all and
    gets a throwaway in-memory one. Holding that on ``result`` lets the run's
    search scope read the embedder off it, so a named embedder that fell back
    to keyless is not reported as semantic search being available. ``None``
    stays ``None`` over a real index (the clobber refusal), which persistence
    must still clean.
    """
    from repowise.cli.providers.vector_store import _mock_would_clobber
    from repowise.core.persistence.vector_store.numpy_store import vectors_dir
    from repowise.core.providers.embedding import is_semantic_embedder

    if verbose:
        # Opening the store can take seconds on a large index; say so.
        with progress_steps(console) as steps, steps.step("vector_store"):
            store = build_vector_store(repo_path, embedder_impl, summaries=summaries)
    else:
        store = build_vector_store(repo_path, embedder_impl, summaries=summaries)
    if (
        store is None
        and not is_semantic_embedder(embedder_impl)
        and not _mock_would_clobber(vectors_dir(repo_path), embedder_impl)
    ):
        from repowise.core.persistence.vector_store import InMemoryVectorStore

        store = InMemoryVectorStore(embedder_impl)
    return store


def _resume_fix(deterministic: bool) -> str:
    """The command that writes a run's failed pages, said the way the run was made.

    A run built from code resumes from code; ``--no-prose`` keeps it that way
    on a machine where a model is also configured.
    """
    if deterministic:
        return "[bold]repowise init --resume --no-prose[/bold] to build the pages that failed"
    return (
        "[bold]repowise init --resume[/bold] to generate the pages that "
        "failed, without re-spending on the ones that succeeded"
    )


def run_repo_generation(
    *,
    repo_path: Any,
    result: Any,
    provider: Any,
    gen_config: Any,
    concurrency: int,
    embedder_name_resolved: str,
    resume: bool,
    verbose: bool,
    test_run: bool = False,
    timings: Any | None = None,
    warnings: list[str] | None = None,
    total_phases: int | None = None,
    cost_tracker: Any | None = None,
) -> list[Any]:
    """Generate wiki pages for one repo and enrich its knowledge graph.

    Builds the embedder + vector store + cost tracker (or reuses *cost_tracker*,
    the one indexing billed), runs the resume-friendly
    generation wrapper, enriches the KG, and flushes buffered cost rows in one
    transaction (kept out of the contended generation window, issue #326).

    ``gen_config.reuse_prior_pages=False`` (``repowise init --force``) disables the
    cross-run reuse gate so every page is regenerated, as the flag's help
    text has always promised (issue #1089).

    Mutates ``result`` in place with ``generated_pages``, ``preserved_page_ids``
    (the pages a resumed run skipped, which persistence must not sweep) and
    ``vector_store``
    (the latter is shared so the Phase-2C decision dedup matches + embeds
    decisions into the same store the pages land in), plus
    ``embed_failed_pages`` (pages whose vectors failed to land). Returns the
    pages.

    ``verbose`` controls only console output: the single-repo flow prints the
    page count + KG status; the workspace flow stays quiet and prints its own
    per-repo summary.

    ``timings`` is the run's :class:`PhaseTimings` table. Generation owns its
    own progress bar, so without it the phases here land nowhere.
    """
    from repowise.core.pipeline import PhaseTimingRecorder, timed

    from ._generation_persist import run_generation_with_persistence

    if verbose:
        announce_file_page_cap(
            result.parsed_files,
            gen_config,
            git_meta_map=getattr(result, "git_meta_map", None),
        )

    embedder_impl: Any = build_embedder(embedder_name_resolved, repo_path)
    deterministic = bool(getattr(gen_config, "deterministic", False))
    # One run, one store: ``init`` builds it before the pipeline and it arrives
    # on ``result``. Only a caller whose embedder matches
    # ``embedder_name_resolved`` may pre-set it.
    vector_store: Any = getattr(result, "vector_store", None)
    if vector_store is None:
        vector_store = _run_vector_store(
            repo_path, embedder_impl, summaries=not deterministic, verbose=verbose
        )
    result.vector_store = vector_store

    # Cost tracker backed by the real DB so every LLM call is persisted to the
    # llm_costs table. Attached to the provider unconditionally (all providers
    # accept ``_cost_tracker`` as an attribute). A deterministic run makes no
    # calls, so it gets none: an empty ledger, not a ledger of zeroes.
    # *cost_tracker* is the one indexing already billed for decision mining;
    # reusing it keeps one ledger and one "Cost" total for the run.
    cost_tracker = _generation_cost_tracker(deterministic, cost_tracker, repo_path, result)
    provider._cost_tracker = cost_tracker

    if verbose and not deterministic:
        console.print(
            "  [dim](each generated page is saved as it completes: safe to Ctrl-C, "
            "then run 'repowise init --resume' to pick up where it stopped)[/dim]"
        )

    # Filled by a resumed run with the pages it skipped because they already
    # exist. Persistence needs them: they are absent from ``generated_pages``,
    # and the stale sweep reads absence as "delete me" (issue #1089).
    #
    # Attached to the result BEFORE generation runs, not after. The workspace
    # flow catches a generation failure and persists anyway, so an assignment
    # that trails the run would hand the sweep an empty set on exactly the
    # broken runs this exists to protect. Same object, so what the run fills in
    # is what persistence reads however the block exits.
    preserved_page_ids: set[str] = set()
    result.preserved_page_ids = preserved_page_ids
    generation_scope: dict[str, int | None] = {}
    result.generation_scope = generation_scope
    generation_stats: dict[str, int] = {}
    failed_page_ids: list[str] = []
    generation_reported = False

    def _record_generation_failures(page_ids: list[str]) -> None:
        nonlocal generation_reported
        generation_reported = True
        failed_page_ids[:] = page_ids

    # No cost column on a deterministic run: it would sit at $0.000 for the
    # whole run, which reads as an unanswered question rather than an answer.
    # ``total_phases`` comes only from single-repo init, whose resume this is.
    from ._ingest import RESUME_COMMAND

    with progress_steps(
        console,
        cost=not deterministic,
        resume_command=RESUME_COMMAND if total_phases is not None else None,
        total_phases=total_phases,
        stage="generation",
    ) as gen_callback:
        if timings is not None:
            gen_callback = PhaseTimingRecorder(gen_callback, timings)
        generated_pages = run_async(
            run_generation_with_persistence(
                repo_path=repo_path,
                repo_name=result.repo_name,
                parsed_files=result.parsed_files,
                source_map=result.source_map,
                graph_builder=result.graph_builder,
                repo_structure=result.repo_structure,
                git_meta_map=result.git_meta_map,
                llm_client=provider,
                embedder=embedder_impl,
                vector_store=vector_store,
                concurrency=concurrency,
                progress=gen_callback,
                resume=resume,
                preserved_page_ids=preserved_page_ids,
                reuse_prior_pages=getattr(gen_config, "reuse_prior_pages", True),
                cost_tracker=cost_tracker,
                generation_config=gen_config,
                # In-memory curated modules: on a fresh init the
                # knowledge-graph.json artifact is only written during
                # persistence, AFTER this generation pass — without this the
                # kg_ctx file fallback is empty and module selection silently
                # degrades to community grouping.
                kg_modules=(
                    getattr(getattr(result, "knowledge_graph_result", None), "modules", None)
                    or None
                ),
                kg_data=(
                    result.knowledge_graph_result.to_dict()
                    if getattr(result, "knowledge_graph_result", None) is not None
                    else None
                ),
                test_run=test_run,
                selection_out=generation_scope,
                stats_out=generation_stats,
                on_generation_complete=_record_generation_failures,
            )
        )
        if warnings is not None:
            warnings.extend(gen_callback.warnings)

    # Tests and integrations can replace the async generation boundary, so the
    # completion callback is not guaranteed to run. Preserve the checkpoint
    # lookup as a fallback, but never let stale job data override a callback
    # that explicitly reported zero failures for the current run.
    if not generation_reported:
        failed_page_ids[:] = _checkpoint_failed_page_ids(repo_path, result)

    result.generated_pages = generated_pages
    result.failed_page_ids = failed_page_ids
    result.embed_failed_pages = generation_stats.get("embed_failed_pages", 0)

    # A page whose provider call failed is still handed back, as a stub rendered
    # from structure alone, so that the row exists and a later run can find it
    # and refill it. That makes it a member of ``generated_pages`` like any
    # other page, and counting the list is what let the summary report the same
    # page as generated and as failed at once.
    stub_count = count_stub_fallbacks(generated_pages)
    written_count = len(generated_pages) - stub_count

    if failed_page_ids:
        type_counts = Counter(pid.split(":")[0] for pid in failed_page_ids)
        console.print(
            f"  [{WARN}]{glyph('warn')}[/] Generated [bold]{written_count}[/bold] pages "
            f"([bold][{WARN}]{len(failed_page_ids)} failed[/][/bold])\n"
        )
        console.print(f"  [bold][{WARN}]Failed pages by type:[/][/bold]")
        for page_type, count in sorted(type_counts.items(), key=lambda x: -x[1]):
            console.print(f"    {glyph('bullet')} {escape(page_type)}: {count}")
        # Saying only "missing" sends the user looking for absent pages and
        # finding present ones, which reads as the report being wrong. Most
        # failures leave a placeholder behind; --resume replaces those too,
        # because a placeholder is deliberately kept out of the record of what
        # is already done.
        placeholder_note = (
            f"  [dim]{stub_count} of them left a placeholder page built from "
            "code alone, so the documentation has a page there but not a written "
            "one. The rest produced no page at all.[/dim]\n"
            if stub_count
            else ""
        )
        # Not necessarily the provider's fault: the commonest cause is this
        # run's own artifact check rejecting the text the model returned. The
        # old wording named the provider unconditionally, which sent people to
        # check their key and their status page over a quality gate firing.
        # The per-page reason is on the stub, so quote it instead of guessing.
        reasons = sorted(
            {
                str(p.metadata.get(STUB_FALLBACK_ERROR, "")).strip()
                for p in generated_pages
                if is_stub_fallback(p)
            }
            - {""}
        )
        reason_note = "".join(f"  [dim]· {r[:160]}[/dim]\n" for r in reasons[:3])
        console.print(
            f"\n  [{WARN}]The documentation is incomplete: some pages were not written.[/]\n"
            f"{placeholder_note}"
            f"{reason_note}"
            f"  [dim]Run {_resume_fix(deterministic)}.[/dim]\n"
        )

    # KG enrichment is layer naming and the guided tour, both pure prompting.
    # A deterministic run has no model to ask, and the skeleton's structural
    # layers stand on their own.
    if not deterministic:
        with timed(timings, "generation.kg_enrich"):
            _enrich_knowledge_graph(
                result=result,
                provider=provider,
                gen_config=gen_config,
                generated_pages=generated_pages,
                verbose=verbose,
            )
        flush_cost_tracker(cost_tracker)

    # What the run actually spent, for the completion panel. The user was shown
    # an estimate before the run and a live cost column during it; reporting
    # only tokens at the end left the one number they were promised unanswered.
    #
    # Read AFTER enrichment, not before: layer naming and the guided tour are
    # real model calls billed through this same tracker, so capturing it any
    # earlier would print a figure the llm_costs table disagrees with.
    result.llm_cost_usd = cost_tracker.session_cost if cost_tracker is not None else 0.0
    return generated_pages
