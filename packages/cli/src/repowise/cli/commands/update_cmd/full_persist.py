"""The two writes of a docs-mode update: the index first, then the documentation.

:func:`save_index` runs before any model call and commits on its own, so readers
get the new index while the pages are written. It is the index-only writer with
its page steps left out
(:data:`~repowise.core.pipeline.incremental.persist_index.INDEX_STEPS`).
:func:`save_docs` runs :data:`DOCS_STEPS` in one transaction once the pages
exist, then :data:`DOCS_CLEANUP` after it closes.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog

from repowise.core.pipeline.incremental.persist_index import (
    DOCUMENT_SECTIONS_STEP,
    INDEX_STEPS,
    PLUGIN_RECORDS_STEP,
    REFACTORING_QUEUE_STEP,
    IncrementalPersist,
    index_doc_sections_fts,
    persist_knowledge_graph,
    rebuild_tree,
    reconcile_generation_scope,
    start_background_work,
    sweep_retired,
    write_index,
)
from repowise.core.pipeline.phase_timing import timed
from repowise.core.pipeline.step_runner import Step, run_steps

# The writer's degraded steps keep logging under the module that calls it.
log = structlog.get_logger("repowise.cli.commands.update_cmd.persistence")


#: Index steps a config-driven rebuild cannot go without.
_REBUILD_STEPS = frozenset({"Config scope reconciliation", "Git persist"})


@dataclass(kw_only=True)
class DocsUpdateWrite(IncrementalPersist):
    """What both writes of a docs-mode update share: how a failed step is reported."""

    require_config_rebuild_success: bool = False
    degraded_before_persist: int = 0

    def skip(self, step: str, exc: Exception, *, range_scoped: bool = False) -> None:
        log.warning("update_persist_step_degraded", step=step, error=str(exc))
        self.degraded.append(f"{step}: {exc}")
        if range_scoped and self.failed_steps is not None:
            self.failed_steps.append(step)


@dataclass(kw_only=True)
class IndexSave(DocsUpdateWrite):
    """Inputs of the index write, plus what the docs write takes over from it."""

    #: Files whose pages this run is about to rewrite: stale until it has.
    rewritten_paths: list[str] = field(default_factory=list)
    #: Files whose pages this change makes stale and the run does not rewrite.
    decayed_paths: list[str] = field(default_factory=list)
    pending_page_ids: list[str] = field(default_factory=list)

    def skip(self, step: str, exc: Exception, *, range_scoped: bool = False) -> None:
        super().skip(step, exc, range_scoped=range_scoped)
        if self._fails_the_update(step):
            raise exc

    def _fails_the_update(self, step: str) -> bool:
        # A full walk stamps the history version once persisted, so losing its
        # rows must fail the run, not stamp it.
        if step == "Git persist" and self.full_git_summary is not None:
            return True
        return self.require_config_rebuild_success and step in _REBUILD_STEPS


@dataclass(kw_only=True)
class DocsSave(DocsUpdateWrite):
    """Inputs of the documentation write."""

    repo_name: str = ""
    generated_pages: list = field(default_factory=list)
    new_decision_markers: list = field(default_factory=list)
    # The shared page/decision vector store, despite the name.
    decision_vector_store: Any | None = None
    provider: Any = None
    decay_paths: list[str] | None = None
    reconcile_full_generation: bool = False
    require_decision_persist_success: bool = False
    #: :attr:`IndexSave.pending_page_ids` of this run.
    pending_page_ids: list[str] = field(default_factory=list)
    total_pages: int = 0


def _requires_rebuild(ctx: DocsUpdateWrite) -> bool:
    return ctx.require_config_rebuild_success


async def _drop_vectors(ctx: DocsSave, page_ids: list[str]) -> None:
    if page_ids and ctx.decision_vector_store is not None:
        await ctx.decision_vector_store.delete_many(page_ids)


# --- Steps inside the session -------------------------------------------------


async def upsert_pages(ctx: DocsSave) -> None:
    # Batched (one SELECT + one flush); the checkpointer sink already streamed
    # each page per-commit for durability.
    from repowise.core.persistence import upsert_pages_from_generated

    with timed(ctx.timings, "persist.pages"):
        await upsert_pages_from_generated(ctx.session, ctx.generated_pages, ctx.repo_id)


async def restore_unwritten_pages(ctx: DocsSave) -> None:
    # Planned but not written: such a page is as current as before the run.
    from repowise.core.pipeline.persist.tombstones import restore_pending_pages

    written = {page.page_id for page in ctx.generated_pages}
    await restore_pending_pages(ctx.session, ctx.repo_id, set(ctx.pending_page_ids) - written)


async def reconcile_generation_step(ctx: DocsSave) -> None:
    await reconcile_generation_scope(ctx)
    await _drop_vectors(ctx, ctx.tombstoned_page_ids)


async def sweep_retired_step(ctx: DocsSave) -> None:
    await sweep_retired(ctx)
    # Before the SQL session commits, as ``init`` does: a separate engine and
    # an idempotent delete, so an interrupted run self-heals forwards.
    await _drop_vectors(ctx, ctx.swept_page_ids)


async def backfill_related(ctx: DocsSave) -> None:
    # The generation pass only touched this run's pages, before the sections
    # existed; this LLM-free backfill links every page in the same transaction.
    from repowise.core.generation.related_pages import file_import_edges
    from repowise.core.persistence.crud import backfill_related_pages

    with timed(ctx.timings, "persist.related_pages"):
        await backfill_related_pages(
            ctx.session,
            ctx.repo_id,
            import_edges=file_import_edges(ctx.graph_builder),
            pagerank=ctx.graph_builder.pagerank(),
        )


async def _decayed_page_ids(ctx: DocsUpdateWrite, paths: list[str]) -> set[str]:
    """The pages of *paths* and every page that summarises one."""
    from repowise.core.generation import GenerationConfig
    from repowise.core.generation.cascade import expand_cascade
    from repowise.core.generation.models import compute_page_id
    from repowise.core.generation.scope import build_dependencies, load_page_records
    from repowise.core.pipeline.scoped_generation import _load_page_rows, load_kg_context
    from repowise.core.repo_config import load_repo_config

    records = load_page_records(await _load_page_rows(ctx.session, ctx.repo_id))
    deps = build_dependencies(
        parsed_files=ctx.parsed_files or [],
        graph_builder=ctx.graph_builder,
        config=GenerationConfig.from_repo_config(load_repo_config(ctx.repo_path)),
        kg_ctx=load_kg_context(Path(ctx.repo_path)),
        records=records,
        repo_name=Path(ctx.repo_path).name,
    )
    seed_ids = {compute_page_id("file_page", path) for path in paths}
    # mode="none": mark dependents stale, never regenerate them; that spend
    # is opt-in through `generate --stale`.
    return expand_cascade(seed_ids, "none", deps).stale_ids | seed_ids


async def decay_stale_pages(ctx: DocsSave) -> None:
    # Weakly-affected pages decay to 'stale' so coverage and get_stale_pages see them.
    from repowise.core.pipeline.persist import mark_page_ids_stale

    with timed(ctx.timings, "persist.stale_pages"):
        if not ctx.decay_paths:
            return
        # A page this run refreshed is fresh; never decay it again afterwards.
        generated_ids = {page.page_id for page in ctx.generated_pages}
        ids = await _decayed_page_ids(ctx, ctx.decay_paths)
        await mark_page_ids_stale(ctx.session, ctx.repo_id, ids - generated_ids)


async def repair_decisions(ctx: DocsSave) -> None:
    # The store repairs the full-index path runs, each failure its own
    # degraded step; a required persist fails the update on the first one.
    from repowise.core.pipeline.persist import repair_decision_store

    def skip(step: str, exc: Exception) -> None:
        ctx.skip(step, exc)
        if ctx.require_decision_persist_success:
            raise exc

    await repair_decision_store(
        ctx.session, ctx.repo_id, vector_store=ctx.decision_vector_store, skip=skip
    )


async def upsert_decisions(ctx: DocsSave) -> None:
    from repowise.core.persistence.crud import (
        bulk_upsert_decisions,
        purge_proposed_decisions_by_source,
        recompute_decision_staleness,
    )

    session, repo_id = ctx.session, ctx.repo_id
    if ctx.require_decision_persist_success:
        await purge_proposed_decisions_by_source(session, repo_id, "git_archaeology")
    decision_dicts = [dataclasses.asdict(d) for d in ctx.new_decision_markers or []]
    if decision_dicts:
        touched_ids = await bulk_upsert_decisions(
            session, repo_id, decision_dicts, vector_store=ctx.decision_vector_store
        )
        if ctx.decision_vector_store is None:
            from repowise.core.analysis.decision_semantic_match import DECISION_VECTOR_PREFIX

            from .owed_vectors import owe_ids

            owe_ids(Path(ctx.repo_path), [f"{DECISION_VECTOR_PREFIX}{key}" for key in touched_ids])
        elif touched_ids:
            from repowise.core.analysis.decision_evolution import (
                detect_supersessions_and_conflicts,
            )

            await detect_supersessions_and_conflicts(
                session,
                repo_id,
                touched_ids=touched_ids,
                vector_store=ctx.decision_vector_store,
                provider=ctx.provider,
            )
    if ctx.git_meta_map:
        await recompute_decision_staleness(session, repo_id, ctx.git_meta_map, ctx.repo_path)


DECISION_STEPS: tuple[Step, ...] = (
    # Reports its own failures, one repair at a time.
    Step("Decision store repairs", repair_decisions, guarded=False),
    Step(
        "Decision persist",
        upsert_decisions,
        reraise=lambda ctx: ctx.require_decision_persist_success,
    ),
)


async def persist_decisions(ctx: DocsSave) -> None:
    with timed(ctx.timings, "persist.decisions"):
        await run_steps(ctx, DECISION_STEPS)


async def apply_lifecycle(ctx: DocsSave) -> None:
    # Every run, not only when this one added records: the revert usually
    # lands after the decision it retires was stored.
    from repowise.core.pipeline.persist import apply_decision_lifecycle

    await apply_decision_lifecycle(ctx.session, ctx.repo_id, ctx.repo_path, skip=ctx.skip)


async def refresh_governance(ctx: DocsSave) -> None:
    from repowise.core.pipeline.persist import refresh_governance_findings

    with timed(ctx.timings, "persist.governance"):
        await refresh_governance_findings(ctx.session, ctx.repo_id)


async def record_generation_job(ctx: DocsSave) -> None:
    # Updates the web UI "last synced" timestamp.
    from datetime import UTC, datetime

    from repowise.core.generation.models import count_stub_fallbacks
    from repowise.core.persistence.crud import upsert_generation_job

    now = datetime.now(UTC)
    page_count = len(ctx.generated_pages)
    # A stub the provider failure put up has a row but no prose, so it is
    # not a completed page.
    stub_fallbacks = count_stub_fallbacks(ctx.generated_pages)
    job = await upsert_generation_job(
        ctx.session,
        repository_id=ctx.repo_id,
        status="completed",
        total_pages=page_count,
        config={"mode": "incremental", "source": "cli_update"},
    )
    job.completed_pages = page_count - stub_fallbacks
    job.failed_pages = stub_fallbacks
    job.started_at = now
    job.finished_at = now


async def count_pages(ctx: DocsSave) -> None:
    # The real total for state.json; the upsert count stays if this degrades.
    from sqlalchemy import func, select

    from repowise.core.persistence.models import Page

    result = await ctx.session.execute(
        select(func.count()).select_from(Page).where(Page.repository_id == ctx.repo_id)
    )
    ctx.total_pages = int(result.scalar_one())


async def check_config_rebuild(ctx: DocsUpdateWrite) -> None:
    if ctx.require_config_rebuild_success and len(ctx.degraded) > ctx.degraded_before_persist:
        raise RuntimeError(
            "Configuration rebuild did not update every dependent store; "
            "the previous fingerprint was retained so the next update retries."
        )


async def mark_rewritten_pages(ctx: IndexSave) -> None:
    # A run stopped before its docs write leaves these saying they lag the code.
    from repowise.core.pipeline.persist import mark_pages_pending

    paths = (*ctx.rewritten_paths, *ctx.decayed_paths)
    # With other files in the index, the pages above the files are rewritten too.
    ids = None if ctx.reconcile_full_scope else [f"file_page:{path}" for path in paths]
    with timed(ctx.timings, "persist.stale_pages"):
        ctx.pending_page_ids = await mark_pages_pending(ctx.session, ctx.repo_id, ids)


async def mark_dependent_pages(ctx: IndexSave) -> None:
    # Pending, not stale: the docs write decides again with the pages it has then.
    from repowise.core.pipeline.persist import mark_pages_pending

    with timed(ctx.timings, "persist.stale_pages"):
        ids = await _decayed_page_ids(ctx, ctx.decayed_paths)
        ctx.pending_page_ids += await mark_pages_pending(ctx.session, ctx.repo_id, sorted(ids))


# Before each commit, so a config edit that did not reach every store is not half applied.
CONFIG_REBUILD_CHECK = Step("Config rebuild check", check_config_rebuild, guarded=False)

INDEX_SAVE_STEPS: tuple[Step, ...] = (
    *INDEX_STEPS,
    # Committed before the pages are written, so it cannot wait for the docs write's
    # governance pass, which composes again when it moves a finding.
    REFACTORING_QUEUE_STEP,
    Step("Pages being rewritten", mark_rewritten_pages, guarded=False),
    Step(
        "Dependent page decay",
        mark_dependent_pages,
        when=lambda ctx: bool(ctx.decayed_paths),
    ),
    CONFIG_REBUILD_CHECK,
    PLUGIN_RECORDS_STEP,
)

# Pages first and without a net: everything else is derived metadata, but a
# docs-mode update that cannot write pages failed.
DOCS_STEPS: tuple[Step, ...] = (
    Step("Page upsert", upsert_pages, guarded=False),
    Step(
        "Unwritten page restore",
        restore_unwritten_pages,
        when=lambda ctx: bool(ctx.pending_page_ids),
    ),
    Step(
        "Generation scope reconciliation",
        reconcile_generation_step,
        when=lambda ctx: ctx.reconcile_full_generation,
        reraise=_requires_rebuild,
    ),
    Step("Retired page sweep", sweep_retired_step),
    Step("Stale-page decay", decay_stale_pages),
    DOCUMENT_SECTIONS_STEP,
    Step(
        "Knowledge-graph persist",
        persist_knowledge_graph,
        when=lambda ctx: ctx.knowledge_graph_result is not None,
    ),
    # After the sections, which are related pages too, and the layers, which place new files.
    Step("Related-pages backfill", backfill_related),
    Step("Page tree rebuild", rebuild_tree),
    Step("Decisions", persist_decisions, guarded=False),
    Step("Decision lifecycle", apply_lifecycle, guarded=False),
    # The index write's health step replaced every open finding of an edited file.
    Step("Governance findings", refresh_governance),
    Step("Generation job record", record_generation_job),
    Step("Page count", count_pages),
    CONFIG_REBUILD_CHECK,
)


# --- Steps after the session closes -------------------------------------------


async def index_full_text(ctx: DocsSave) -> None:
    # Outside the transaction: rebuildable, and its writer manages its own
    # connection state.
    from repowise.core.persistence import FullTextSearch
    from repowise.core.pipeline.cleanup_debt import clear_cleanup_debt

    with timed(ctx.timings, "persist.fts"):
        fts = FullTextSearch(ctx.engine, repository_id=ctx.repo_id)
        await fts.ensure_index()
        await fts.index_pages(ctx.generated_pages)
        if ctx.fts_cleanup_ids:
            await fts.delete_many(sorted(ctx.fts_cleanup_ids))
        clear_cleanup_debt(Path(ctx.repo_path), "fts", ctx.fts_cleanup_ids)


async def delete_vectors(ctx: DocsSave) -> None:
    from repowise.core.pipeline.cleanup_debt import clear_cleanup_debt

    await _drop_vectors(ctx, sorted(ctx.vector_cleanup_ids))
    clear_cleanup_debt(Path(ctx.repo_path), "vectors", ctx.vector_cleanup_ids)


async def embed_doc_sections(ctx: DocsSave) -> None:
    from repowise.core.ingestion.document_sections import embed_section_pages

    if ctx.decision_vector_store is None:
        from .owed_vectors import owe_ids

        owe_ids(Path(ctx.repo_path), [page.id for page in ctx.new_doc_pages])
        return
    with timed(ctx.timings, "persist.vectors"):
        await embed_section_pages(ctx.decision_vector_store, ctx.new_doc_pages)


def _record_fts_debt(ctx: DocsSave) -> None:
    from repowise.core.pipeline.cleanup_debt import record_cleanup_debt

    record_cleanup_debt(Path(ctx.repo_path), "fts", ctx.fts_cleanup_ids)


def _record_vector_debt(ctx: DocsSave) -> None:
    from repowise.core.pipeline.cleanup_debt import record_cleanup_debt

    record_cleanup_debt(Path(ctx.repo_path), "vectors", ctx.vector_cleanup_ids)


DOCS_CLEANUP: tuple[Step, ...] = (
    Step(
        "Full-text search indexing",
        index_full_text,
        range_scoped=True,
        on_error=_record_fts_debt,
        reraise=_requires_rebuild,
    ),
    # After the deletes above: a rewritten section keeps its id.
    Step(
        "Document sections full-text index",
        index_doc_sections_fts,
        when=lambda ctx: bool(ctx.new_doc_pages),
    ),
    Step(
        "Deferred vector cleanup",
        delete_vectors,
        when=lambda ctx: bool(ctx.vector_cleanup_ids) and ctx.decision_vector_store is not None,
        on_error=_record_vector_debt,
        reraise=_requires_rebuild,
    ),
    Step(
        "Document sections vector embedding",
        embed_doc_sections,
        when=lambda ctx: bool(ctx.new_doc_pages),
    ),
)


async def save_index(ctx: IndexSave) -> None:
    """Write everything but the documentation, in its own transaction."""
    ctx.degraded_before_persist = len(ctx.degraded)
    await write_index(ctx, INDEX_SAVE_STEPS, background_work=False)


async def save_docs(ctx: DocsSave) -> int:
    """Write the pages, decisions and knowledge graph; returns the store's page count."""
    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
        refresh_planner_stats,
        upsert_repository,
    )
    from repowise.core.persistence.crud import take_deleted_decision_vector_ids
    from repowise.core.pipeline.cleanup_debt import load_cleanup_debt

    timings = ctx.timings
    ctx.engine = create_engine(get_db_url_for_repo(ctx.repo_path))
    ctx.degraded_before_persist = len(ctx.degraded)
    ctx.total_pages = len(ctx.generated_pages)
    try:
        with timed(timings, "persist.open"):
            await init_db(ctx.engine)
            sf = create_session_factory(ctx.engine)

        async with get_session(sf) as session:
            # HEAD is not stamped here: it may have moved while the pages were
            # written, and the index covers what its own write stamped.
            repo = await upsert_repository(
                session, name=ctx.repo_name, local_path=str(ctx.repo_path)
            )
            ctx.session, ctx.repo_id = session, repo.id
            await run_steps(ctx, DOCS_STEPS)
            deleted_decisions = await take_deleted_decision_vector_ids(session)
            # The transaction commits as the block exits.
            if timings is not None:
                timings.start("persist.commit")
        if timings is not None:
            timings.stop("persist.commit")

        debt = load_cleanup_debt(Path(ctx.repo_path))
        ctx.fts_cleanup_ids |= set(ctx.tombstoned_page_ids) | set(ctx.swept_page_ids) | debt["fts"]
        # Decision records the purges and folds deleted leave the store with them.
        ctx.vector_cleanup_ids |= set(ctx.tombstoned_page_ids) | debt["vectors"] | deleted_decisions
        await run_steps(ctx, DOCS_CLEANUP)
        await start_background_work(ctx, sf)
        with timed(timings, "persist.planner_stats"):
            await refresh_planner_stats(ctx.engine)
    finally:
        await ctx.engine.dispose()
    return ctx.total_pages


__all__ = [
    "DECISION_STEPS",
    "DOCS_CLEANUP",
    "DOCS_STEPS",
    "INDEX_SAVE_STEPS",
    "DocsSave",
    "IndexSave",
    "save_docs",
    "save_index",
]
