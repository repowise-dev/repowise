"""Level-by-level orchestration for ``PageGenerator.generate_all``.

``run_generate_all`` builds a :class:`_GenerationRun` that holds the shared
per-run state (graph metrics, selection allow-sets, job bookkeeping, the
concurrency semaphore) and drives the ordered generation levels. The
per-level coroutine builders live in ``levels.py`` and read this state object.

Behaviour is identical to the previous single-method implementation; this is
purely a structural split to satisfy the project's 400-line ceiling.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
from collections.abc import Awaitable, Callable
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from ...persistence.vector_store import embed_item
from ...pipeline.phase_timing import timed
from ..context_assembler import FilePageContext
from ..mermaid_safety import sanitize_pages
from ..models import (
    STRUCTURALLY_KEYED_PAGE_TYPES,
    STUB_FALLBACK_ERROR,
    GeneratedPage,
    compute_page_id,
    member_structural_key,
)
from . import levels as _levels
from .helpers import (
    build_dead_code_map,
    build_decision_maps,
    indexed_parsed_files,
    is_code_file,
    overview_summary,
)

if TYPE_CHECKING:
    from .core import PageGenerator

log = structlog.get_logger(__name__)


def _free_page_types() -> frozenset[str]:
    """Page types rendered from a template, with no provider call.

    Deferred import on purpose: ``cost_estimator`` reaches back into
    ``generation.selection``, so importing it at module scope from inside the
    generation package risks a partially-initialised cycle. Reused rather than
    restated because that set is already the repo's answer to "does this page
    cost tokens", and a second copy here is what would drift the first time a
    page type changes tier.
    """
    from repowise.core.cost_estimator import STRUCTURAL_PAGE_TYPES

    return frozenset(STRUCTURAL_PAGE_TYPES)


def _count_free_ids(page_ids: Any) -> int:
    """How many of *page_ids* are free-tier, read off the id's type prefix.

    Page ids are ``"<page_type>:<target>"``, so the prefix is the tier without
    needing the pages themselves — which matters here because these are
    completed ids recovered from a prior run, not objects in hand.
    """
    free = _free_page_types()
    return sum(1 for page_id in page_ids if str(page_id).split(":", 1)[0] in free)


def _announce_paid(on_subphase: Any, total: int) -> None:
    """Start the model-backed bar, or leave it off a run that has none.

    A deterministic run makes no model calls at all, and a bar sitting at 0/0
    for its whole duration is an unanswered question rather than an answer.
    """
    if total > 0 and on_subphase is not None:
        with contextlib.suppress(Exception):
            on_subphase("generation.llm", total)


class _GenerationRun:
    """Mutable per-call state for one ``generate_all`` invocation."""

    def __init__(
        self,
        gen: PageGenerator,
        *,
        parsed_files: list[Any],
        source_map: dict[str, bytes],
        graph_builder: Any,
        repo_structure: Any,
        repo_name: str,
        job_system: Any | None,
        on_page_done: Callable[[str], None] | None,
        on_total_known: Callable[[int], None] | None,
        on_subphase: Callable[[str, int | None], None] | None,
        git_meta_map: dict[str, dict] | None,
        resume: bool,
        repo_path: Path | str | None,
        dead_code_report: Any | None,
        decision_report: Any | None,
        external_systems: list[dict] | None,
        on_page_ready: Callable[[GeneratedPage], Awaitable[None] | None] | None = None,
        kg_modules: list[dict] | None = None,
        kg_data: dict | None = None,
        only_page_ids: set[str] | None = None,
        preserved_page_ids: set[str] | None = None,
        timings: Any | None = None,
        on_warning: Callable[[str], None] | None = None,
        persisted_page_ids: set[str] | None = None,
        on_embed: Callable[[int, bool], None] | None = None,
        render_budget: int | None = None,
        changed_paths: set[str] | None = None,
        render_stats: dict | None = None,
        on_render_plan: Callable[[set[str]], Any] | None = None,
        template_changed: bool = False,
    ) -> None:
        self.gen = gen
        self.config = gen._config
        self.vector_store = gen._vector_store
        # The page ids the store holds, read once on first need. See
        # ``_new_vectors_only``.
        self._stored_vector_ids: set[str] | None = None
        # Scoped generation: when set, a level emits a page only if its id is
        # in this set (and not already completed). None means "every page the
        # selection allows", the historical behaviour. The whole repo is still
        # parsed and its graph built, so a requested repo-wide page is rendered
        # from the complete view. See ``_emit`` for the single choke point.
        self.only_page_ids = only_page_ids
        # Resume: the ids this run skipped because a prior run already wrote
        # them. Written into the caller's set so persistence can tell "this
        # page was deliberately kept" from "this page is gone", which is the
        # difference between a correct sweep and deleting the half of the
        # wiki the resumed run was there to protect. None when the caller does
        # not care (every non-resume path).
        self.preserved_page_ids = preserved_page_ids
        # Resume: the ids that already have a stored page row, or None when the
        # caller cannot tell. See ``_seed_resume``.
        self.persisted_page_ids = persisted_page_ids
        self.parsed_files = parsed_files
        self.source_map = source_map
        self.graph_builder = graph_builder
        self.repo_structure = repo_structure
        self.repo_name = repo_name
        self.job_system = job_system
        self.on_page_done = on_page_done
        # Fired with the full GeneratedPage the instant it completes (in
        # addition to on_page_done, which only gets the page_type). Lets a
        # caller persist/stream pages incrementally — e.g. the hosted indexer
        # flushing pages.json per page so a budget cutoff yields partial docs
        # instead of nothing. Optional + best-effort; never blocks generation.
        self.on_page_ready = on_page_ready
        self.on_total_known = on_total_known
        self.on_subphase = on_subphase
        self.on_warning = on_warning
        self.on_embed = on_embed
        self.render_budget = render_budget
        self.changed_paths = changed_paths or set()
        self.render_stats = render_stats
        self.on_render_plan = on_render_plan
        # Whether the template's own inputs changed this run: a renderer
        # upgrade, a wiki rebuild or a configuration-driven generation.
        # A page with no revision record is current unless this is set.
        self.template_changed = template_changed
        self.render_revisions: dict = {}
        self.git_meta_map = git_meta_map
        self.resume = resume
        self.repo_path = repo_path
        self._given_systems = external_systems
        # Curated wiki modules from the IN-MEMORY pipeline result. The kg_ctx
        # file fallback below is one run stale on update and absent on a
        # fresh init (the artifact is written AFTER generation) — the live
        # repowise run shipped community-grouped module pages because of it.
        self.kg_modules = kg_modules or []

        # ---- Graph metrics ----
        self.graph = graph_builder.graph()
        self.pagerank = graph_builder.pagerank()
        self.betweenness = graph_builder.betweenness_centrality()
        self.community = graph_builder.community_detection()
        self.sccs = graph_builder.strongly_connected_components()

        # ---- Per-file signal maps ----
        self.dead_code_by_file = build_dead_code_map(dead_code_report)
        self.decisions_by_file, self.decisions_all = build_decision_maps(decision_report)

        # ---- KG context (per-file knowledge graph lookups) ----
        from repowise.core.generation.kg_context import KnowledgeGraphContext

        # Prefer the in-memory KG (the pipeline result's export dict): the
        # artifact file is only written during persistence — AFTER this
        # generation pass — so on a fresh init the file path below finds
        # nothing and every kg_ctx-derived page (layer pages, tour context,
        # file layers) silently vanished from first-run wikis.
        rp = None
        if repo_path:
            rp = Path(repo_path) if not isinstance(repo_path, Path) else repo_path
        if kg_data is not None:
            self.kg_ctx = KnowledgeGraphContext(None, rp, data=kg_data)
        else:
            kg_path = None
            if rp:
                for candidate in [
                    rp / ".repowise" / "knowledge-graph.json",
                    rp / ".understand-anything" / "knowledge-graph.json",
                ]:
                    if candidate.exists():
                        kg_path = candidate
                        break
            self.kg_ctx = KnowledgeGraphContext(kg_path)

        # ---- Run bookkeeping ----
        # Shared PhaseTimings table, or None outside a timed run. Generation is
        # one opaque phase without it, and its levels differ by orders of
        # magnitude in cost, so a regression in one hides inside the total.
        self.timings = timings
        self.semaphore = asyncio.Semaphore(self.config.max_concurrency)
        self.completed_page_summaries: dict[str, str] = {}
        # Module pages written this run, by target, for the map pages above them.
        self.module_page_content: dict[str, str] = {}
        self.completed_ids: set[str] = set()
        self.job_id: str | None = None
        self.file_page_contexts: dict[str, FilePageContext] = {}

        # Guided-tour ordering + the layer spine, both derived after selection
        # and reused by level-8 onboarding, the repo overview, and the agent
        # surface. Empty until _compute_ia() runs.
        self.tour_stops: list[dict] = []
        # Display names, in spine order. Rendered as prose and served over MCP.
        self.layer_order: list[str] = []
        # The same spine as stable layer ids. This is the join key.
        self.layer_order_ids: list[str] = []

        # Selection allow-sets (populated by _compute_selection).
        self.selection: Any = None
        self.code_files: list[Any] = []
        self.sel_file_paths: set[str] = set()
        self.sel_api_paths: set[str] = set()
        self.sel_infra_paths: set[str] = set()
        self.sel_module_groups: list[Any] = []
        self.sel_scc_groups: list[Any] = []
        self._flow_plans: list[Any] | None = None
        #: ``page id -> content`` of the walkthroughs this run wrote, read by
        #: the front page and How It Works.
        self.flow_page_contents: dict[str, str] = {}
        self.flow_page_titles: dict[str, str] = {}

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------

    @cached_property
    def external_systems(self) -> list[dict]:
        """The declared dependencies: the caller's rows, else read from the checkout.

        Read here, so the pages say the same whichever command writes them.
        """
        if self._given_systems is not None or not self.repo_path:
            return self._given_systems or []
        from ...ingestion.external_systems import external_system_rows

        try:
            return external_system_rows(Path(self.repo_path))
        except Exception as exc:
            log.warning("generation.external_systems_failed", error=str(exc))
            if self.on_warning is not None:
                self.on_warning(f"Declared dependencies: {exc}")
            return []

    def flow_plans(self) -> list[Any]:
        """The operations this run's flow pages walk, computed once.

        Read off the call graph only, so a keyed and a keyless run, and the
        update cascade, choose the same pages.
        """
        if self._flow_plans is None:
            from ..flow_pages import plans_for_index

            self._flow_plans = plans_for_index(self.graph_builder, self.parsed_files)
        return self._flow_plans

    def titled_flow_plans(self) -> list[Any]:
        """:meth:`flow_plans` as the pages are called once this run has written its own."""
        from ..flow_titles import titled
        from ..interlinking import stored_titles

        return titled(
            self.flow_plans(), {**stored_titles(self.gen._prior_pages), **self.flow_page_titles}
        )

    def kept_titles(self) -> list[str]:
        """Titles of the stored pages that are still there once this run is stored.

        A walkthrough or module page a full run no longer plans is removed after
        it, too late for a page that names it now. A run over some pages, or the
        update after it, removes only the walkthroughs no model wrote.
        """
        from repowise.core.providers.llm.template import TEMPLATE_PROVIDER_NAME

        from ..interlinking import stored_titles

        prior = self.gen._prior_pages
        planned = {plan.page_id for plan in self.flow_plans()}
        planned |= {compute_page_id("module_page", g.key) for g in self.sel_module_groups}

        def goes(page_id: str) -> bool:
            kind = page_id.partition(":")[0]
            if page_id in planned or kind not in ("flow_page", "module_page"):
                return False
            return self.only_page_ids is None or (
                kind == "flow_page" and prior[page_id].provider_name == TEMPLATE_PROVIDER_NAME
            )

        return [title for page_id, title in stored_titles(prior).items() if not goes(page_id)]

    def _flow_page_count(self) -> int:
        """Flow pages this run will emit; none on a file-pages-only update."""
        if getattr(self.config, "file_pages_only", False):
            return 0
        return sum(1 for plan in self.flow_plans() if self._emit(plan.page_id))

    def _setup_job(self) -> None:
        """Create the resume job and, on resume, seed completed page ids."""
        if self.job_system is None:
            return
        repo_path_str = (
            str(Path(self.repo_path).resolve())
            if self.repo_path
            else str(getattr(self.repo_structure, "root_path", "."))
        )
        # On resume, completed ids come from the vector store (narrowed to
        # pages with a stored row when the caller knows them).
        if self.resume and self.vector_store is not None:
            # Note: caller drives this synchronously enough; resume seeding is
            # awaited in execute() to keep __init__ side-effect free.
            pass
        self.job_id = self.job_system.create_job(
            repo_path_str,
            self.config,
            self.gen._provider.provider_name,
            self.gen._provider.model_name,
        )
        self.gen.last_job_id = self.job_id

    def _emit(self, page_id: str) -> bool:
        """Whether this run should generate ``page_id``.

        The single gate every level builder consults. A page is emitted unless
        it was already completed (resume) or a scoped run (``only_page_ids``)
        did not ask for it. Because the builders call this in the ``if`` clause
        that guards coroutine construction, a filtered-out page never even
        allocates its coroutine.
        """
        if page_id in self.completed_ids:
            # Recorded only here, never for an ``only_page_ids`` miss: a scoped
            # run legitimately says nothing about the pages it was not asked
            # for, while a resume skip is a positive statement that the page
            # already exists and must survive this run's sweep.
            if self.preserved_page_ids is not None:
                self.preserved_page_ids.add(page_id)
            return False
        return self.only_page_ids is None or page_id in self.only_page_ids

    async def _seed_resume(self) -> None:
        if self.job_system is not None and self.resume and self.vector_store is not None:
            self.completed_ids = await self.vector_store.list_page_ids()
            # The vector and the page row are written separately, so a run
            # killed between the two leaves a vector with no page. Counting it
            # as done would skip it forever, so a page is done only when both
            # landed.
            if self.persisted_page_ids is not None:
                self.completed_ids &= self.persisted_page_ids
            if self.completed_ids:
                log.info(
                    "Resuming generation from vector store",
                    already_completed=len(self.completed_ids),
                )

    async def _compute_selection(self) -> None:
        """Run the selection subsystem and derive the level allow-sets."""
        code_files = [p for p in self.parsed_files if is_code_file(p)]

        from ..selection.selector import near_clone_paths

        # Near-clone dedupe runs before scoring so clone losers never consume
        # scoring budget. Entry points are never dropped.
        parsed_files_for_selection = self.parsed_files
        with timed(self.timings, "generation.setup.near_clones"):
            drop_paths = near_clone_paths(
                code_files,
                self.pagerank,
                enabled=getattr(self.config, "dedupe_near_clones", True),
            )
        if drop_paths:
            log.info("page_selection.clone_dedupe", dropped=len(drop_paths))
            code_files = [p for p in code_files if p.file_info.path not in drop_paths]
            parsed_files_for_selection = [
                p for p in self.parsed_files if p.file_info.path not in drop_paths
            ]

        from ..selection import SelectionInputs, select_pages

        with timed(self.timings, "generation.setup.selection"):
            try:
                community_info_map = self.graph_builder.community_info() or {}
            except Exception:
                community_info_map = {}

            kg_scores = _compute_kg_file_scores(self.kg_ctx)

            selection = select_pages(
                SelectionInputs(
                    parsed_files=parsed_files_for_selection,
                    pagerank=self.pagerank,
                    betweenness=self.betweenness,
                    community=self.community,
                    community_info=community_info_map,
                    sccs=list(self.sccs),
                    git_meta_map=self.git_meta_map,
                    config=self.config,
                    kg_file_scores=kg_scores or None,
                    # Curated wiki modules: prefer the in-memory pipeline
                    # result (fresh); the artifact file is absent on first init
                    # and one run stale on update. Read only for the file ->
                    # layer map that steers concept grouping, so absence costs
                    # taste and never coverage.
                    kg_modules=self.kg_modules or self.kg_ctx.get_modules() or None,
                    symbol_uses=self.graph_builder.symbol_uses(),
                )
            )

        self.selection = selection
        self.gen.selection = selection
        self.sel_file_paths = set(selection.file_page_paths)
        self.sel_api_paths = set(selection.api_contract_paths)
        self.sel_infra_paths = set(selection.infra_paths)
        self.sel_module_groups = list(selection.module_groups)
        self.sel_scc_groups = list(selection.scc_groups)

        # One model call names every concept group. It runs here, after the
        # partition exists and before any page id is computed, because naming
        # is the one part of the concept tree that is judgement rather than
        # structure: the grouper decides what a page covers, the model decides
        # what to call it. Kept out of ``select_pages`` so the cost estimator
        # and scope resolution, which call it too, stay free of the model.
        with timed(self.timings, "generation.setup.naming"):
            await self._name_concept_groups()

        # Sort code_files for stable level-2 ordering: selected files first
        # (so dep summaries land in the store earliest), then by PageRank desc.
        self.code_files = sorted(
            code_files,
            key=lambda p: (
                p.file_info.path not in self.sel_file_paths,
                not p.file_info.is_entry_point,
                -self.pagerank.get(p.file_info.path, 0.0),
            ),
        )

    async def _name_concept_groups(self) -> None:
        """Give every concept group a title, a scope and a section, in one call.

        The model receives opaque group ids and returns a name per id. It never
        sees the membership question, so the two failures the probes measured
        have no entry point here: a group it skips keeps the deterministic
        title selection already gave it, and an id it invents is discarded.

        Both the keyless and the named path read the *same* partition, because
        selection computed it once and this only relabels it. D5's guarantee
        that adding a key changes the prose and never the shape is therefore
        structural rather than a property two code paths have to agree on.

        Every failure mode degrades to those deterministic titles rather than
        failing the run: no provider, deterministic mode, a provider that
        raises, a response that will not parse, or a group the model left out.
        """
        groups = list(getattr(self.selection, "concept_groups", None) or [])
        deterministic = bool(getattr(self.config, "deterministic", False))
        provider = getattr(self.gen, "_provider", None)
        if not groups or deterministic or provider is None:
            return

        # Naming is only worth a call if this run is going to write a concept
        # page with the result. Three runs reach here and do not: an
        # incremental update sets ``file_pages_only`` and returns before level
        # 4, a scoped run may have asked for pages of other types only, and a
        # resumed run may already hold every concept page. Each would otherwise
        # buy a whole-repository outline and discard it, which on a post-commit
        # update hook is a bill per commit for nothing.
        if getattr(self.config, "file_pages_only", False):
            return
        if not any(
            self._emit(compute_page_id("module_page", mg.key)) for mg in self.sel_module_groups
        ):
            return

        from ..concept_tree.planner import PlannerInputs, name_groups

        inputs = PlannerInputs(
            repo_name=self.repo_name or "",
            # The grouping is total, so the union of the members is exactly the
            # file set the grouper partitioned. Rebuilt from the groups rather
            # than re-filtered from ``parsed_files`` so the validator measures
            # coverage against the set that was actually grouped.
            production_files=[m for g in groups for m in g.members],
            repo_root=Path(self.repo_path) if self.repo_path else None,
            layer_labels=dict(getattr(self.selection, "layer_labels", None) or {}),
            entry_points={
                p.file_info.path
                for p in self.parsed_files
                if getattr(p.file_info, "is_entry_point", False)
            },
        )

        try:
            outline, report = await name_groups(
                groups,
                inputs,
                provider=provider,
                reasoning=getattr(self.config, "reasoning", None),
            )
        except Exception as exc:
            # ``name_groups`` guards the call and the decode itself, so reaching
            # here means a defect rather than a bad response. The titles from
            # selection are already correct, so the wiki is worse-named and not
            # broken, and that is the trade this whole step is allowed to make.
            log.warning("concept_naming.failed", error=str(exc))
            return

        title_of: dict[str, str] = {}
        section_of: dict[str, str] = {}
        order_of: dict[str, int] = {}
        scope_of: dict[str, str] = {}
        position = 0
        for section in outline.sections:
            for page in section.pages:
                title_of[page.structural_key] = page.title
                section_of[page.structural_key] = section.title
                order_of[page.structural_key] = position
                scope_of[page.structural_key] = page.scope
                position += 1

        from dataclasses import replace as _replace

        renamed = 0
        groups_out = []
        for mg in self.sel_module_groups:
            title = title_of.get(mg.structural_key)
            if title is None:
                # The outline covers every group it was given, so this is a
                # group that never reached the namer. It keeps what it had.
                groups_out.append(mg)
                continue
            if title != mg.display:
                renamed += 1
            groups_out.append(
                _replace(
                    mg,
                    display=title,
                    section=section_of.get(mg.structural_key, ""),
                    order=order_of.get(mg.structural_key, 0),
                    scope=scope_of.get(mg.structural_key, mg.scope),
                )
            )
        # A chapter is named from the leaves under it, and those leaves have
        # just been renamed, so the names it was given at selection are stale.
        # Same rule, same function; the model never names a chapter directly.
        from ..selection.selector import retitle_chapters

        groups_out = retitle_chapters(groups_out)
        # Generation order is left alone: it is summed PageRank, so the most
        # central subsystem is written first and lands in the store earliest.
        # Where the reader meets each page is ``order``, applied by the tree.
        self.sel_module_groups = groups_out

        log.info(
            "concept_naming.applied",
            groups=len(groups),
            renamed=renamed,
            sections=len(outline.sections),
            naming_mode=outline.naming_mode,
            duplicate_titles=len(report.duplicate_titles),
            invented=len(report.invented_paths),
        )

    def _announce_total(self) -> None:
        # A scoped run emits exactly the requested-and-not-yet-done ids, so the
        # selection-derived estimate below would badly over-count. The set is
        # still an upper bound (a page may gate-skip at build time), matching
        # the contract the caller reconciles against the real completed count.
        if self.only_page_ids is not None:
            remaining_ids = self.only_page_ids - self.completed_ids
            remaining = len(remaining_ids)
            free_remaining = _count_free_ids(remaining_ids)
            if self.on_total_known is not None:
                self.on_total_known(free_remaining)
            _announce_paid(self.on_subphase, remaining - free_remaining)
            if self.job_system is not None and self.job_id is not None:
                self.job_system.start_job(self.job_id, remaining)
            return

        counts = self.selection.counts()
        # Level-8 onboarding pages (the non-promoted slots) also emit, and
        # were previously omitted here, which made the progress total read
        # lower than the pages actually generated (issue #922: "43 of 41").
        # Counted in full like every other category above; the completed-id
        # subtraction below nets out any already-generated slot on resume.
        # This is still an upper bound: a slot may gate-skip at generation
        # time (build_context -> None), so the caller reconciles the bar to
        # the real completed count when generation finishes.
        onboarding_page_count = 0
        if getattr(self.config, "enable_onboarding", True):
            from .. import onboarding as _onboarding

            onboarding_page_count = len(_onboarding.iter_specs())
        estimated_total = (
            counts["api_contract"]
            + counts["symbol_spotlight"]
            + counts["file_page"]
            + counts["scc_page"]
            + counts["module_page"]
            + int(self.selection.emit_repo_overview)
            + counts["infra_page"]
            + onboarding_page_count
            + self._flow_page_count()
        )
        # Split the total across the two progress bars. One bar counting both
        # tiers reads as frozen: the free levels run first, so it reaches ~97%
        # in minutes and then crawls for the rest of the run while the ~95
        # model-backed pages finish. The paid count is the remainder rather
        # than a second sum, so the two always add back to the total this
        # already reported and the job system still books the whole run.
        free_total = sum(counts.get(page_type, 0) for page_type in _free_page_types())
        done_free = _count_free_ids(self.completed_ids)
        remaining_free = max(0, free_total - done_free)
        remaining_paid = max(
            0, (estimated_total - free_total) - (len(self.completed_ids) - done_free)
        )
        if self.on_total_known is not None:
            self.on_total_known(remaining_free)
        _announce_paid(self.on_subphase, remaining_paid)
        if self.job_system is not None and self.job_id is not None:
            self.job_system.start_job(self.job_id, estimated_total)

    def _file_import_edges(self) -> list[tuple[str, str]]:
        """``(src, dst)`` import edges between file nodes (src imports dst).

        Imports only, the same edges ``rebuild_page_tree`` reads back from the
        store, so the tree an update rebuilds orders chapters the way this run
        did.
        """
        from ...analysis.kg_inputs import import_edges_of

        return import_edges_of(self.graph)

    def _compute_ia(self) -> None:
        """Derive the guided-tour ordering and the layer spine after selection.

        Both reuse already-computed signals (selection allow-sets, PageRank,
        the import graph) and reference only pages that will exist, so neither
        spawns new LLM work.
        """
        from ..layers import compute_layer_order, infer_layer, is_adjacent_layer, layer_key
        from ..tour import build_tour

        import_edges = self._file_import_edges()

        # When the indexed KG carries the curated tour (project.graph_mode is
        # written only by the curation pass), adopt it wholesale instead of
        # re-deriving a second, divergent tour from the raw graph: the curated
        # tour knows the repo's honesty mode (flow/sparse/structural), walks
        # imports-type edges only, and excludes support paths — and the wiki's
        # file cards already cite its steps. One tour, every surface.
        if self.kg_ctx.available and self.kg_ctx.get_graph_mode():
            self.tour_stops = [dict(s) for s in self.kg_ctx.get_tour()]
        if not self.tour_stops:
            # Tour: ordered stops over the selected file/infra pages + overview.
            stops = build_tour(
                self.parsed_files,
                self.pagerank,
                import_edges,
                file_page_paths=self.sel_file_paths,
                infra_paths=self.sel_infra_paths,
                repo_name=self.repo_name,
            )
            self.tour_stops = [s.as_dict() for s in stops]

        # Layer spine: every documented file gets a layer (KG when present,
        # path-based inference otherwise), then layers are ordered top→bottom
        # by inter-layer dependency direction.
        lang_by_path = {
            p.file_info.path: (getattr(p.file_info, "language", "") or "").lower()
            for p in self.parsed_files
            if getattr(p, "file_info", None)
        }
        # Order on the curated layer *id*, never on ``layer_name``. The name is
        # a display string the layer-enrichment pass rewrites, so it drifts
        # between generations and cannot be a join key; the id is stable by
        # construction (kg_curation mints it as ``layer:`` + slug) and is what
        # ``_attach_file_provenance`` stamps on each page.
        #
        # The two are kept side by side rather than one replacing the other,
        # because they answer different questions. ``layer_order_ids`` is what
        # the tree and the file pages join on. ``layer_order`` stays a list of
        # human names, because it is also rendered as prose in the onboarding
        # pages and published over MCP, where a slug would be user-visible.
        file_layers: dict[str, str] = {}
        display_of: dict[str, str] = {}
        for path in self.sel_file_paths:
            kg_fc = self.kg_ctx.get_file_context(path) if self.kg_ctx.available else None
            if kg_fc and kg_fc.layer_id:
                layer_id = kg_fc.layer_id
                display = kg_fc.layer_name or layer_id
            else:
                display = infer_layer(path, lang_by_path.get(path))
                layer_id = f"layer:{layer_key(display)}"
            file_layers[path] = layer_id
            display_of.setdefault(layer_id, display)
        self.layer_order_ids = compute_layer_order(file_layers, import_edges)
        # Tests keep their place in the tree but are not a layer of the stack.
        self.layer_order = [
            display_of.get(lid, lid) for lid in self.layer_order_ids if not is_adjacent_layer(lid)
        ]

    # ------------------------------------------------------------------
    # Level runner
    # ------------------------------------------------------------------

    async def run_level(
        self, named_coros: list[tuple[str, Any]], level: int
    ) -> list[GeneratedPage]:
        """Run one level's coroutines under the shared semaphore + embed batch."""
        try:
            with timed(self.timings, f"generation.level{level}"):
                with timed(self.timings, "generation.checkpoint"):
                    if self.job_system is not None and self.job_id is not None:
                        self.job_system.update_level(self.job_id, level)

                # Pages finished during this level, collected for a single batched
                # embed at the end. Embedding the whole wave in one call amortises the
                # embedder round-trip and the level drains before the next level's RAG
                # search runs, so there is no freshness regression.
                embed_items: list[tuple[str, str, dict]] = []

                async def guarded_named(page_id: str, coro: Any) -> Any:
                    try:
                        async with self.semaphore:
                            result = await coro

                        if isinstance(result, GeneratedPage):
                            if self.render_budget is not None:
                                from .render_budget import RENDER_REVISION

                                if STUB_FALLBACK_ERROR in result.metadata:
                                    raise RuntimeError(result.metadata[STUB_FALLBACK_ERROR])
                                self._finalize([result], checkpoint=True)
                                result.metadata[RENDER_REVISION] = self.render_revisions[page_id]
                            # Sanitized before the streaming sink sees it, so the
                            # first stored version is the final text. Left to the
                            # post-generation pass alone, any page it changes was
                            # written twice and archived a spurious version.
                            try:
                                sanitize_pages([result])
                            except Exception as exc:
                                log.debug("mermaid_safety.failed", error=str(exc))
                            # A page whose provider call raised comes back as its
                            # structural stub rather than being dropped (issue #1089),
                            # so the row exists and `repowise generate` can refill it.
                            # It is still a failure: the job checkpoint has to say so,
                            # or a run that lost half its pages reports a clean sweep.
                            stub_error = result.metadata.get(STUB_FALLBACK_ERROR)
                            if (
                                stub_error is not None
                                and self.job_system is not None
                                and self.job_id is not None
                            ):
                                with timed(self.timings, "generation.checkpoint"):
                                    self.job_system.fail_page(self.job_id, page_id, stub_error)
                            # Summary capture is cheap (string ops) — keep inline so
                            # the next page's context assembly sees it immediately.
                            self.completed_page_summaries[result.target_path] = overview_summary(
                                result.content
                            )
                            # Progress tick fires the moment the page is ready.
                            if self.on_page_done is not None:
                                self.on_page_done(result.page_type)
                            # Hand the full page to a streaming sink (incremental
                            # persistence). Best-effort: a sink error must not drop the
                            # page or abort the level.
                            if self.on_page_ready is not None:
                                try:
                                    committed = self.on_page_ready(result)
                                    if inspect.isawaitable(committed):
                                        await committed
                                except Exception as exc:
                                    if self.render_budget is not None:
                                        raise
                                    log.debug("on_page_ready.failed", error=str(exc))
                            # A page reused verbatim from the prior run already has an
                            # identical vector in any store that survives across runs;
                            # re-embedding it re-bills the embedder for every unchanged
                            # page on every update. Ephemeral stores start empty each
                            # run and still need it.
                            #
                            # A stub standing in for a failed page is held back. Not to
                            # save the embedding call: ``_seed_resume`` reads the store
                            # back as the list of pages already done, so embedding the
                            # stub is what would tell the next ``--resume`` there is
                            # nothing left to write here. The page is still persisted
                            # and full-text indexed; only the resume ledger is spared.
                            if (
                                self.vector_store is not None
                                and stub_error is None
                                and not (
                                    result.metadata.get("reused_from_prior_run")
                                    and getattr(self.vector_store, "persists_across_runs", False)
                                )
                            ):
                                # None below the information floor: the page is kept and
                                # still resolves as a link target, it just gets no
                                # vector. ``embed_item`` tallies those itself, so the
                                # run can report how much it held back instead of
                                # leaving the index quietly smaller than the wiki.
                                item = _embed_item(result)
                                if item is not None:
                                    embed_items.append(item)
                        return result
                    except Exception as exc:
                        self.gen.failed_page_ids.append(page_id)
                        if self.job_system is not None and self.job_id is not None:
                            with timed(self.timings, "generation.checkpoint"):
                                self.job_system.fail_page(self.job_id, page_id, str(exc))
                        log.error(
                            "page_generation_failed",
                            page_id=page_id,
                            level=level,
                            error=str(exc),
                        )
                        if self.render_budget is not None and self.on_warning is not None:
                            self.on_warning(f"Template page {page_id} failed: {exc}")
                        return exc  # return as value so gather works
                    except BaseException:
                        # Cancellation (Ctrl+C teardown): CancelledError is a
                        # BaseException, so it skips the handler above. If the cancel
                        # landed while this page was still queued on the semaphore,
                        # ``coro`` was never started — close it so interpreter
                        # shutdown doesn't spray one "coroutine ... was never
                        # awaited" RuntimeWarning per pending page (issue #358).
                        # close() is a no-op on a coroutine that already ran.
                        coro.close()
                        raise

                tasks = [guarded_named(pid, c) for pid, c in named_coros]
                results = await asyncio.gather(*tasks)
                # Embed the whole level in one batch before declaring it done — the
                # next level's RAG search depends on these landing in the store.
                # Embedding is a RAG enhancement, not load-bearing, so a failure must
                # not abort generation — but it MUST be visible: a debug-level
                # swallow here hid a 300k-token request rejection that silently lost
                # every file-page embedding on init (`repowise reindex` repairs).
                if embed_items and self.vector_store is not None:
                    embed_items = await _new_vectors_only(self, embed_items, results)
                if embed_items and self.vector_store is not None:
                    if self.on_embed is not None:
                        self.on_embed(len(embed_items), False)
                    with timed(self.timings, "generation.embed"):
                        try:
                            await self.vector_store.embed_batch(embed_items)
                            if self.on_embed is not None:
                                self.on_embed(len(embed_items), True)
                        except Exception as e:
                            self.gen.embed_failed_pages += len(embed_items)
                            self.gen.embed_error_type = (
                                getattr(self.gen, "embed_error_type", None) or type(e).__name__
                            )
                            log.warning(
                                "rag.embed_batch_failed",
                                level=level,
                                count=len(embed_items),
                                error=str(e),
                                hint="semantic search will miss these pages; run `repowise reindex` to repair",
                            )
                            if self.on_warning is not None:
                                self.on_warning(
                                    f"Embedding failed for {len(embed_items)} page(s) "
                                    f"({type(e).__name__}: {e}) — semantic search will "
                                    "miss them; run `repowise reindex` to repair."
                                )
                pages = [r for r in results if isinstance(r, GeneratedPage)]
                with timed(self.timings, "generation.checkpoint"):
                    if self.job_system is not None and self.job_id is not None:
                        for r in pages:
                            # Already recorded as failed above. A page cannot be both,
                            # and "completed" is the half a reader would believe.
                            if r.metadata.get(STUB_FALLBACK_ERROR) is None:
                                self.job_system.complete_page(self.job_id, r.page_id)
                return pages
        finally:
            # Level completion is the durability boundary for page
            # completions, and a cancelled level flushes what it did finish
            # rather than discarding it.
            #
            # Swallowed because this runs in a finally: a raise here would
            # replace the level's result, or the CancelledError being
            # delivered, with a disk error. The checkpoint is a progress
            # record and nothing resumes from it, so losing one is worth
            # strictly less than the outcome it would mask.
            if self.job_system is not None and self.job_id is not None:
                try:
                    self.job_system.flush(self.job_id)
                except Exception as exc:
                    log.warning("job.checkpoint_flush_failed", level=level, error=str(exc))

    # ------------------------------------------------------------------
    # Orchestration
    # ------------------------------------------------------------------

    async def execute(self) -> list[GeneratedPage]:
        # Each step of setup is also timed on its own, as
        # ``generation.setup.<step>``, because setup is one figure that ranges
        # from under a second to minutes between repos of the same size.
        # The steps nest inside ``generation.setup``; never add them to it.
        with timed(self.timings, "generation.setup"):
            self._setup_job()
            with timed(self.timings, "generation.setup.resume"):
                await self._seed_resume()
            await self._compute_selection()
            # The flow plans are memoised; computed here, under their own
            # name, exactly when the total or the render batch below would
            # compute them anyway.
            if self.only_page_ids is None and not getattr(self.config, "file_pages_only", False):
                with timed(self.timings, "generation.setup.flow_plans"):
                    self.flow_plans()
            with timed(self.timings, "generation.setup.ia"):
                self._compute_ia()
            if self.render_budget is not None:
                if self.render_budget < 1 or not self.config.deterministic:
                    raise ValueError("render_budget requires a positive deterministic page budget")
                from .render_budget import select_render_batch

                await select_render_batch(
                    self,
                    self.render_budget,
                    self.changed_paths,
                    template_changed=self.template_changed,
                )
                if self.render_stats is not None:
                    self.render_stats["render_backlog"] = self.gen.render_backlog
                    self.render_stats["render_page_ids"] = self.gen.render_page_ids
                if self.on_render_plan is not None:
                    committed = self.on_render_plan(self.gen.render_stale_ids)
                    if inspect.isawaitable(committed):
                        await committed
            self._announce_total()

        all_pages: list[GeneratedPage] = []

        # A level's inputs (file contexts for level 2, the overview's material
        # for 6, the onboarding signals for 8) are built before its
        # ``generation.level<N>`` span opens, so each build is timed on its own
        # as ``generation.llm.build.level<N>``. The builds sit inside the
        # model-backed ``generation.llm`` phase, beside the level spans and
        # never overlapping them; never add them to either.
        # Levels 0 (api_contract) + 1 (symbol_spotlight) share no data
        # dependencies, so they run in one merged batch.
        with timed(self.timings, "generation.llm.build.level1"):
            level01 = _levels.build_level01_coros(self)
        all_pages.extend(await self.run_level(level01, 1))

        # Level 2 (file_page) needs context assembly + topo ordering.
        with timed(self.timings, "generation.llm.build.level2"):
            level2 = await _levels.build_level2_coros(self)
        all_pages.extend(await self.run_level(level2, 2))

        # Levels 3 and up describe the repository rather than a file, and an
        # incremental run holds only the changed files, so running them here
        # would rewrite a whole-repo page from a one-commit view. They stay as
        # the last full run left them.
        if getattr(self.config, "file_pages_only", False):
            self.file_page_contexts.clear()
            return self._finalize(all_pages)

        # Reads manifests over the checkout: not on the loop a server answers from.
        await asyncio.to_thread(getattr, self, "external_systems")

        # Level 3 (scc_page).
        with timed(self.timings, "generation.llm.build.level3"):
            level3 = _levels.build_level3_coros(self)
        all_pages.extend(await self.run_level(level3, 3))

        # Level 4 (module_page), in waves: a map page reads how the pages of
        # its parts open, so the parts are written first.
        for wave in _levels.module_waves(list(self.sel_module_groups)):
            with timed(self.timings, "generation.llm.build.level4"):
                level4 = _levels.build_level4_coros(self, wave)
            pages = await self.run_level(level4, 4)
            self.module_page_content.update(
                {p.target_path: p.content for p in pages if STUB_FALLBACK_ERROR not in p.metadata}
            )
            all_pages.extend(pages)

        # Level 4 is the last reader of the per-file contexts, and there is one
        # per code file. Dropping them here rather than at the end of the run
        # keeps them out of levels 6-8 and out of _finalize, whose interlinking
        # and related-pages passes are themselves the memory-heaviest part of a
        # large run (issue #1394). Every later level works off pages, the graph
        # and the selection groups, none of which live in this map.
        self.file_page_contexts.clear()

        # Level 5 was one page per KG layer. Those pages retired: the layer a
        # page belongs to is stamped on the page itself, so the docs tree can
        # group by it without a page to hang the group off.
        #
        # Levels 5 (flow_page) and 7 (infra_page) run first, merged: flow
        # pages need only the module groups' names, which naming settled above.
        # The front page and How It Works are written from the walkthroughs,
        # so levels 6 (repo_overview) and 8 (onboarding) wait for them.
        with timed(self.timings, "generation.llm.build.level5"):
            level5 = _levels.build_flow_coros(self)
        with timed(self.timings, "generation.llm.build.level7"):
            level7 = _levels.build_level7_coros(self)
        walkthroughs = await self.run_level(level5 + level7, 5)
        all_pages.extend(walkthroughs)
        # Model-written walkthroughs only: a template stub's step list is not
        # a journey a reader can be told about.
        self.flow_page_contents = {
            p.page_id: p.content
            for p in walkthroughs
            if p.page_type == "flow_page" and p.provider_name != "template"
        }
        self.flow_page_titles = {
            p.page_id: p.title for p in walkthroughs if p.page_type == "flow_page"
        }
        with timed(self.timings, "generation.llm.build.level6"):
            level6 = await _levels.build_level6_coros(self)
        with timed(self.timings, "generation.llm.build.level8"):
            level8 = await _levels.build_level8_coros(self)
        final_pages = await self.run_level(level6 + level8, 8)
        # Tag promoted onboarding slots (repo_overview / architecture_diagram).
        self.gen._tag_promoted_pages(final_pages)
        all_pages.extend(final_pages)

        # Attach the IA spine to the repo overview so the web reader and the
        # MCP get_overview both expose the topology tour order + ordered layers.
        if self.tour_stops or self.layer_order:
            for page in final_pages:
                if page.page_type == "repo_overview":
                    if self.tour_stops:
                        page.metadata["guided_tour"] = self.tour_stops
                    if self.layer_order:
                        page.metadata["layer_order"] = self.layer_order
                    if self.layer_order_ids:
                        page.metadata["layer_order_ids"] = self.layer_order_ids
                    break

        return self._finalize(all_pages)

    def _finalize(
        self, all_pages: list[GeneratedPage], *, checkpoint: bool = False
    ) -> list[GeneratedPage]:
        """Run the post-generation passes and close out the job.

        Shared with the ``file_pages_only`` early return, so an incremental
        deterministic run still gets mermaid repair, interlinking, related
        pages and tour links over the pages it did produce.
        """
        if self.render_budget is not None and not checkpoint:
            # Each page was finalized before its commit. A second pass over
            # the batch would make interrupted and uninterrupted text differ.
            if self.job_system is not None and self.job_id is not None:
                self.job_system.complete_job(self.job_id)
            return all_pages
        with timed(self.timings, "generation.finalize"):
            _stamp_structural_keys(all_pages)
            if checkpoint:
                self.gen._tag_promoted_pages(all_pages)
                for page in all_pages:
                    if page.page_type == "repo_overview":
                        page.metadata.update(
                            guided_tour=self.tour_stops,
                            layer_order=self.layer_order,
                            layer_order_ids=self.layer_order_ids,
                        )

            # Place every page in the tree that MCP, the web app and the editor
            # extension all read, instead of each deriving its own from paths.
            #
            # Skipped whenever this run holds only part of the wiki. Placement
            # depends on the pages that are NOT in hand (which module a file sits
            # under, who its siblings are), so a partial answer here would
            # overwrite a correct stored one. Both partial shapes have to be
            # named: a scoped run sets only_page_ids, and an incremental docs
            # update stops the ladder after level 2 with file_pages_only, which
            # leaves no overview, no modules and no layers to resolve against.
            # Those runs are placed by the post-persist rebuild instead.
            partial_run = bool(self.only_page_ids) or bool(
                getattr(self.config, "file_pages_only", False)
            )
            if not partial_run:
                try:
                    from ..page_tree import assign_page_tree

                    assign_page_tree(all_pages, self._file_import_edges())
                except Exception as exc:
                    log.debug("page_tree.failed", error=str(exc))

            # Post-generation: repair mermaid diagrams so illegal node IDs / unquoted
            # labels in LLM output don't break the whole diagram in the renderer.
            try:
                fixed = sanitize_pages(all_pages)
                if fixed:
                    log.info("mermaid_safety.applied", pages_changed=fixed)
            except Exception as exc:
                log.debug("mermaid_safety.failed", error=str(exc))

            # Post-generation: resolve refs and page names into wiki links + backlinks.
            try:
                from ..interlinking import attach_wiki_links_and_backlinks, stored_titles

                stored = stored_titles(self.gen._prior_pages)
                attach_wiki_links_and_backlinks(
                    all_pages,
                    indexed_parsed_files(self.graph_builder, self.parsed_files).values(),
                    # On incremental updates only the affected pages are in
                    # all_pages; the persisted ids keep resolution repo-wide.
                    prior_page_ids=stored,
                    prior_titles=stored,
                    index=getattr(self, "render_link_index", None),
                )
            except Exception as exc:
                log.debug("interlinking.failed", error=str(exc))

            # Post-generation: point every cited span at the commit it was read
            # at, and at the forge when the repository has a known remote.
            link_sources(all_pages, self.repo_path)

            # Post-generation: graph-derived related pages. Runs AFTER
            # interlinking so prose-derived wiki_links win dedup and related
            # entries only fill the gaps.
            try:
                from ..interlinking import stored_titles
                from ..related_pages import attach_related_pages

                if checkpoint:
                    for page in all_pages:
                        prose_targets = {
                            link["target_page_id"] for link in page.metadata.get("wiki_links", [])
                        }
                        page.metadata["related_pages"] = [
                            link
                            for link in self.render_related_pages.get(page.page_id, [])
                            if link["target_page_id"] not in prose_targets
                        ]
                else:
                    attach_related_pages(
                        all_pages,
                        import_edges=self._file_import_edges(),
                        git_meta_map=self.git_meta_map,
                        module_groups=self.sel_module_groups,
                        pagerank=self.pagerank,
                        # On incremental updates only the affected pages are in
                        # all_pages; the persisted ids keep resolution repo-wide.
                        prior_page_ids=stored_titles(self.gen._prior_pages),
                    )
            except Exception as exc:
                log.debug("related_pages.failed", error=str(exc))

            # Post-generation: link KG tour steps to wiki page IDs.
            if self.kg_ctx.available and self.repo_path:
                try:
                    from ..kg_enrichment import enrich_tour_with_wiki_links

                    rp = (
                        Path(self.repo_path)
                        if not isinstance(self.repo_path, Path)
                        else self.repo_path
                    )
                    kg_path = rp / ".repowise" / "knowledge-graph.json"
                    if kg_path.exists():
                        enrich_tour_with_wiki_links(
                            kg_path, all_pages, preserve_existing=checkpoint
                        )
                except Exception as exc:
                    log.debug("kg_enrichment.failed", error=str(exc))

            if self.job_system is not None and self.job_id is not None and not checkpoint:
                self.job_system.complete_job(self.job_id)

            if not checkpoint:
                log.info(
                    "Generation complete",
                    total_pages=len(all_pages),
                    provider=self.gen._provider.provider_name,
                    model=self.gen._provider.model_name,
                )
            return all_pages


# How each structurally-keyed type derives its identity. Member-keyed types
# hash the files they cover; a layer is identified by its curated id, which is
# minted once and does not move.
_MEMBER_KEYED_PREFIX = {"module_page": "module", "scc_page": "scc"}


def _stamp_structural_keys(pages: list[GeneratedPage]) -> None:
    """Record the structural identity of every page that has one.

    Identity has to be the thing that actually says which page this is, and
    for a page that groups files that is the member list. It cannot be the
    target_path: a module's target_path is a directory only when a curated
    knowledge graph named one, and otherwise it is a clustering ordinal that
    shifts as soon as the clustering changes. Keying on the members means the
    page survives being renumbered, renamed, or moved to a readable target.

    A page keyed on a real file path has no identity separate from that path,
    so it is left unset rather than given a copy of the path.

    A key already set by whatever produced the page is kept. The concept-tree
    planner computes its groups' identities as part of deciding what the
    groups *are*, and hashes exactly the same member list this would; letting
    the stamp recompute it would give two places that must agree about page
    identity, which is the arrangement D2 exists to avoid. It also lets the
    key say which algorithm produced the page, so a wiki holding both the old
    per-directory modules and the new concept groups can tell them apart.
    """
    for page in pages:
        if page.page_type not in STRUCTURALLY_KEYED_PAGE_TYPES:
            continue
        if page.structural_key:
            continue
        prefix = _MEMBER_KEYED_PREFIX.get(page.page_type)
        members = page.metadata.get("file_paths") or []
        members = [m for m in members if isinstance(m, str)]
        if prefix and members:
            page.structural_key = member_structural_key(members, prefix=prefix)
        else:
            # A layer, or a member-keyed page whose members are unknown. The
            # curated id is the best identity available and is stable for a
            # layer; for the others this is a fallback, not the design.
            page.structural_key = page.target_path
        if not page.structural_key:
            # The fallback above is a target_path, and a page whose members are
            # unknown *and* whose target_path is empty comes out of it with no
            # identity at all. That page is not merely unkeyed: the stale-page
            # sweep matches these three types by structural key, so an empty one
            # is a page the sweep can neither find nor retire, and it strands as
            # a duplicate on every later run. Nothing downstream can tell that
            # from a type that is not keyed on purpose, which is why this raises
            # here rather than being logged and carried.
            raise ValueError(
                f"structural key missing for {page.page_id!r} (type "
                f"{page.page_type!r}): it has no member list and no target "
                f"path, so there is nothing to identify it by."
            )


def link_sources(pages: list[GeneratedPage], repo_path: Any) -> None:
    """Pin the run's citations to their commit; a failure is said out loud.

    Links are stamped page by page, so a failure partway leaves some pages
    pinned and others not. That is worth a warning naming how many pages were
    in hand, not a debug line nobody reads.
    """
    from ..page_sources import attach_source_links

    try:
        attach_source_links(pages, repo_path)
    except Exception as exc:
        log.warning("source_links.failed", pages=len(pages), error=str(exc))


def _compute_kg_file_scores(kg_ctx: Any) -> dict[str, float]:
    """Derive per-file KG bonus scores from tour membership and role."""
    if not kg_ctx.available:
        return {}
    scores: dict[str, float] = {}
    for layer in kg_ctx.get_layers():
        for node_id in layer.get("nodeIds", []):
            if node_id.startswith("file:"):
                fp = node_id[5:]
                fc = kg_ctx.get_file_context(fp)
                if fc:
                    bonus = 0.0
                    if fc.tour_step:
                        bonus += 0.30
                    if fc.role == "edge_connector":
                        bonus += 0.15
                    if bonus > scores.get(fp, 0.0):
                        scores[fp] = bonus
    return scores


async def _new_vectors_only(run: Any, items: list, pages: list) -> list:
    """*items* minus pages whose stored vector already embeds the same page.

    An update re-renders a changed file's neighbours, which mostly come out
    byte-identical to their stored rows. Only a page the store already holds,
    at the running embedder's width, is skipped, so a fresh store or one the
    embedder change is about to rebuild still gets every vector.
    """
    if not getattr(run.vector_store, "persists_across_runs", False):
        return items
    same = {
        page.page_id
        for page in pages
        if isinstance(page, GeneratedPage) and _same_as_prior(page, run.gen)
    }
    if not same:
        return items
    if run._stored_vector_ids is None:
        current_width = await run.vector_store.holds_current_vectors()
        run._stored_vector_ids = await run.vector_store.list_page_ids() if current_width else set()
    current = same & run._stored_vector_ids
    return [item for item in items if item[0] not in current]


def _same_as_prior(page: GeneratedPage, gen: Any) -> bool:
    """Whether *page* rendered byte-identical to its stored row."""
    prior = gen._prior_pages.get(page.page_id)
    return (
        prior is not None
        and prior.content == page.content
        and (prior.digest or "") == (page.digest or "")
    )


def _embed_item(page: GeneratedPage) -> tuple[str, str, dict] | None:
    """Build the ``(page_id, text, metadata)`` tuple for embedding.

    ``None`` when the page falls below the information floor and should get no
    vector; the caller counts those rather than embedding them.

    ``title`` is load-bearing, not decoration: it feeds the coverage rerank
    haystack and the grounding corpus on the serving side. Omitting it here
    (as this did until 2026-07) left every page embedded at generation time
    with a blank title, while ``reindex`` and ``doctor --repair`` set it, so
    the store disagreed with itself depending on how a page got there.

    The recipe itself is shared with those two commands rather than repeated
    here, which is what stops that class of disagreement recurring.

    ``page.summary`` and not a summary derived here: it is the same field the
    full-text index is given, so both arms describe a page the same way. The
    two used to differ, and a page's summary then depended on which arm you
    asked.
    """
    return embed_item(
        page.page_id,
        title=page.title,
        page_type=page.page_type,
        target_path=page.target_path,
        summary=page.summary,
        content=page.content,
        page_metadata=page.metadata,
        digest=page.digest,
    )


async def run_generate_all(gen: PageGenerator, **kwargs: Any) -> list[GeneratedPage]:
    """Entry point used by ``PageGenerator.generate_all``."""
    run = _GenerationRun(gen, **kwargs)
    return await run.execute()
