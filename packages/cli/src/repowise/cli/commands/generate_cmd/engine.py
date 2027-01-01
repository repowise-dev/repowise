"""The ``repowise generate`` engine (CLI wrapper).

Composes the portable core service
(:mod:`repowise.core.pipeline.scoped_generation`) with the CLI's environment:
its own DB engine, the interactive chooser / ranked-coverage seed, the cost gate,
and the terminal reporting. The rehydrate + generate + persist + heal half lives
in core so the OSS server and hosted share it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from repowise.cli.helpers import console, load_state
from repowise.core.generation.cascade import CascadeMode
from repowise.core.generation.models import (
    MODEL_FREE_PAGE_TYPES,
    MODEL_WRITTEN_PAGE_TYPES,
    is_model_free,
)
from repowise.core.generation.page_selection import PageSelectionIntent
from repowise.core.generation.scope import (
    ScopePlan,
    has_model_written_page,
    narrow_to_model_written,
    resolve_scope,
    unwritten_model_page_count,
)
from repowise.core.redaction import redact_secrets

NO_DOCUMENTATION_MESSAGE = (
    "[yellow]This repo has no documentation yet.[/yellow] "
    "Run `repowise init --no-prose` or `repowise update --full` first."
)

#: Why a run wrote nothing without failing, as ``generate`` reports it.
REFUSAL_REASONS = frozenset({"no_documentation", "nothing_selected", "declined"})


def record_refusal(reason: str) -> None:
    """Report a run that stopped before writing, and the fixed reason why."""
    from repowise.cli.platform import telemetry

    if reason in REFUSAL_REASONS:
        telemetry.add_command_outcome(outcome="refused", refusal_reason=reason)


async def has_documentation(repo_path: Path) -> bool:
    """Whether the index holds any page, checked before a provider is resolved.

    A repo with nothing to write against should hear that, not a missing-key
    error. Unreadable stores answer True so the full run reports the real error.
    """
    from sqlalchemy import func, select
    from sqlalchemy.exc import SQLAlchemyError

    from repowise.cli.helpers import db_configured, get_db_url_for_repo
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import get_repository_by_path
    from repowise.core.persistence.models import Page

    if not (repo_path / ".repowise" / "wiki.db").exists() and not db_configured():
        return False
    engine = create_engine(get_db_url_for_repo(repo_path))
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            if repo is None:
                return False
            count = await session.execute(
                select(func.count()).select_from(Page).where(Page.repository_id == repo.id)
            )
            return bool(count.scalar_one())
    except (OSError, SQLAlchemyError):
        return True
    finally:
        await engine.dispose()


@dataclass
class GenerateOutcome:
    """What a generate run produced, for the command's state write + report."""

    generated_pages: list[Any]
    total_pages: int
    marked_stale: int
    remaining_template_pages: int
    plan: ScopePlan
    #: Whether a model wrote any page of the wiki, in this run or an earlier one.
    has_model_page: bool
    swept_page_ids: list[str] = field(default_factory=list)
    cost_usd: float = 0.0
    tokens: int = 0
    has_unknown_pricing: bool = False
    #: Model-written pages still stale after the run.
    stale_page_ids: set[str] = field(default_factory=set)
    #: The skipped decision lanes this run filled, when any were pending.
    decision_lanes: Any | None = None


async def run_scoped_generation(
    repo_path: Path,
    provider: Any,
    config: Any,
    *,
    intent: PageSelectionIntent,
    cascade_mode: CascadeMode,
    exclude_patterns: list[str],
    embedder_name: str | None,
    yes: bool,
    dry_run: bool,
    gate_cost: Any,
    check_provider: Callable[[], None],
    interactive: bool = False,
) -> GenerateOutcome | None:
    """Resolve the scope, gate on cost, generate, persist, and heal.

    Returns ``None`` when there was nothing to do (empty scope) or the run was a
    ``--dry-run``. ``gate_cost`` is injected (the upgrade flow's estimator +
    confirm) so this module stays free of the cost-gate UI. ``check_provider``
    raises when the provider refuses a call; it runs once there is work to do.
    """
    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.cli.providers import (
        build_embedder,
        build_vector_store,
        cost_tracking_disabled,
        resolve_embedder,
    )
    from repowise.cli.providers.vector_store import recover_pending_decision_vectors

    # Deferred like every other CLI call site: ``repowise.core.pipeline.__init__``
    # eagerly pulls in the orchestrator and the persist layer. At module scope
    # that cost every ``repowise`` invocation 31 extra modules (20 of them the
    # pipeline package) — ``--help`` and the post-commit hook included, neither
    # of which generates.
    from repowise.core.decision_lanes import plan_decision_lanes
    from repowise.core.generation.cost_tracker import CostTracker
    from repowise.core.persistence import (
        FullTextSearch,
        create_engine,
        create_session_factory,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence import get_session as _get_session
    from repowise.core.persistence.decision_id_migration import DecisionVectorRecoveryError
    from repowise.core.pipeline.scoped_generation import (
        ScopedGenerationResult,
        execute_scoped_generation,
        rehydrate_repo,
    )

    from ..decision_lanes import run_and_report_lanes

    url = get_db_url_for_repo(repo_path)
    engine = create_engine(url)
    await init_db(engine)
    sf = create_session_factory(engine)

    try:
        async with _get_session(sf) as session:
            # Not a sync: the graph is reused, so the row keeps its indexed commit.
            repo = await upsert_repository(session, name=repo_path.name, local_path=str(repo_path))
            repo_id = repo.id

        # Honor the persisted submodule/nested-repo semantics of the original
        # index so the docs re-parse covers the same file set init did.
        state = load_state(repo_path)
        rehydrated = await rehydrate_repo(
            sf,
            repo_id,
            repo_path,
            generation_config=config,
            exclude_patterns=exclude_patterns,
            include_submodules=bool(state.get("include_submodules", False)),
            include_nested_repos=bool(state.get("include_nested_repos", False)),
        )
        if rehydrated is None:
            console.print(NO_DOCUMENTATION_MESSAGE)
            record_refusal("no_documentation")
            return None

        console.print(
            f"Re-parsed [cyan]{len(rehydrated.parsed_files)}[/cyan] files "
            "(graph + git reused from index)."
        )

        # A bare interactive run shows the wiki state and writes the unwritten
        # pages (the caller's default intent); it only decides the cascade here.
        if interactive:
            from .chooser import run_interactive_chooser

            choice = run_interactive_chooser(
                console,
                records=rehydrated.records,
                deps=rehydrated.deps,
            )
            if choice is None:
                record_refusal("declined")
                return None
            cascade_mode = choice.cascade_mode

        plan = resolve_scope(
            records=rehydrated.records,
            intent=intent,
            cascade_mode=cascade_mode,
            deps=rehydrated.deps,
            ranked_seed=None,
        )
        # generate writes the concept layer only; structural pages refresh on `repowise
        # update`, model-free ones on `update --full`: drop both from what the intent resolved to.
        plan = narrow_to_model_written(plan, rehydrated.records)

        if plan.unknown_page_ids:
            console.print(
                "[yellow]No such page(s), skipped:[/yellow] " + ", ".join(plan.unknown_page_ids)
            )
        # The decision lanes a keyless index skipped run with this model too.
        lane_plan = plan_decision_lanes(state, repo_path, rehydrated)
        if not plan.generate_ids:
            console.print("[yellow]Nothing to generate for that selection.[/yellow]")
            if lane_plan is None:
                record_refusal("nothing_selected")
                return None
        else:
            _report_plan(plan, cascade_mode)

        # Cost gate (and the dry-run stop) share the same estimate.
        proceed = gate_cost(
            plan.cost_plans, provider, repo_path, yes=yes, dry_run=dry_run, decisions=lane_plan
        )
        if not proceed:
            return None
        # In a thread, because the check runs its own event loop.
        await asyncio.to_thread(check_provider)

        # Construct the tracker directly (we are already in the event loop, so
        # the run_async-based build_cost_tracker helper would fail here).
        # buffered=True defers cost INSERTs to a single post-generation flush.
        if cost_tracking_disabled():
            cost_tracker = CostTracker()
        else:
            cost_tracker = CostTracker(session_factory=sf, repo_id=repo_id, buffered=True)

        embedder = None
        vector_store = None
        try:
            embedder = build_embedder(resolve_embedder(embedder_name, repo_path=repo_path), repo_path)
            vector_store = build_vector_store(repo_path, embedder, summaries=True)
            await recover_pending_decision_vectors(repo_path, vector_store)
        except DecisionVectorRecoveryError:
            if vector_store is not None:
                await vector_store.close()
            raise
        except Exception as exc:
            # Null BOTH on any failure. If the embedder built but the store did
            # not, a non-None embedder would make generation embed into a
            # throwaway in-memory store — pages silently absent from semantic
            # search while we claimed embedding was skipped.
            embedder = None
            vector_store = None
            console.print(f"[yellow]Embedding skipped: {redact_secrets(str(exc))}[/yellow]")

        # Best-effort: a failure to open the FTS index must not abort a run whose
        # pages are already generated. Nulling fts skips indexing (as the old
        # blanket-guarded _index_fts did) rather than raising.
        fts: Any | None = FullTextSearch(engine)
        try:
            await fts.ensure_index()
        except Exception as exc:
            console.print(f"[dim]Full-text index unavailable: {exc}[/dim]")
            fts = None

        result = ScopedGenerationResult(generated_pages=[], marked_stale=0)
        if plan.generate_ids:
            result = await execute_scoped_generation(
                session_factory=sf,
                repo_id=repo_id,
                repo_path=repo_path,
                rehydrated=rehydrated,
                plan=plan,
                provider=provider,
                generation_config=config,
                embedder=embedder,
                vector_store=vector_store,
                fts=fts,
                progress=None,
                cost_tracker=cost_tracker,
                concurrency=config.max_concurrency,
            )

        lanes = await run_and_report_lanes(
            sf,
            repo_id,
            repo_path,
            lane_plan,
            provider=provider,
            inputs=rehydrated,
            vector_store=vector_store,
            cost_tracker=cost_tracker,
        )

        total_pages, remaining_templates, stale_ids = await _page_stats(sf, repo_id)
        async with _get_session(sf) as session:
            has_model_page = await has_model_written_page(session, repo_id)
        return GenerateOutcome(
            generated_pages=result.generated_pages,
            total_pages=total_pages,
            marked_stale=result.marked_stale,
            remaining_template_pages=remaining_templates,
            plan=plan,
            has_model_page=has_model_page,
            swept_page_ids=result.swept_page_ids,
            cost_usd=cost_tracker.session_cost,
            tokens=cost_tracker.session_tokens,
            has_unknown_pricing=cost_tracker.has_unknown_pricing,
            stale_page_ids=stale_ids,
            decision_lanes=lanes,
        )
    finally:
        await engine.dispose()


async def _page_stats(sf: Any, repo_id: str) -> tuple[int, int, set[str]]:
    """Return ``(total_pages, remaining_stub_pages, stale_model_page_ids)``.

    A "stub" is a page a model was meant to write but has not yet: a
    model-written page type still stamped ``provider_name='template'``.
    Structural pages are permanently ``template`` by design, so counting them
    would mean ``docs_mode`` could never flip to ``llm`` no matter how much
    prose was written. The remaining-stub count is scoped to the concept layer
    for exactly that reason. A ``model_free`` page is not a stub either: no
    model is ever going to write it. Nor is a tombstone: generation never
    schedules a retired page.
    """
    from sqlalchemy import case
    from sqlalchemy import func as sa_func
    from sqlalchemy import select as sa_select

    from repowise.core.persistence import get_session
    from repowise.core.persistence.models import Page

    async with get_session(sf) as session:
        total = int(
            (
                await session.execute(
                    sa_select(sa_func.count())
                    .select_from(Page)
                    .where(Page.repository_id == repo_id)
                )
            ).scalar_one()
        )
        stubs = await unwritten_model_page_count(session, repo_id)
        # Metadata only where it decides: a module page's is the bulk of the row.
        free_meta = case((Page.page_type.in_(MODEL_FREE_PAGE_TYPES), Page.metadata_json))
        rows = await session.execute(
            sa_select(Page.id, free_meta).where(
                Page.repository_id == repo_id,
                Page.freshness_status == "stale",
                Page.page_type.in_(list(MODEL_WRITTEN_PAGE_TYPES)),
            )
        )
        # A model-free page is left out of every plan: `generate --stale` cannot refresh it.
        stale_ids = {page_id for page_id, meta in rows if not is_model_free(meta)}
    return total, stubs, stale_ids


def _report_plan(plan: ScopePlan, cascade_mode: CascadeMode) -> None:
    """Print the resolved plan (counts by type + cascade summary)."""
    by_type: dict[str, int] = {}
    for p in plan.cost_plans:
        by_type[p.page_type] = p.count
    breakdown = ", ".join(f"{n} {t}" for t, n in by_type.items())
    console.print(
        f"Plan: [bold]{sum(by_type.values())}[/bold] pages "
        f"({breakdown or 'none'})  ·  cascade: [cyan]{cascade_mode}[/cyan]"
    )
    if plan.stale_ids:
        console.print(f"  {len(plan.stale_ids)} dependent page(s) will be marked stale.")
