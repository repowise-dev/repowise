"""Resolve a scoped-generation request into a concrete page-id set.

Pure, side-effect-free helpers: given the persisted pages and a rehydrated
graph, turn a user's intent (all / unwritten / stale / paths / ids) plus a
cascade mode into the ``only_page_ids`` set the engine generates, the dependents
to mark stale, and the cost plan (which includes the cascade fallout, so the
estimate does not under-quote).

This module has no CLI or server dependencies: it imports only from
``repowise.core``, so the OSS CLI, the OSS server, and hosted all resolve a
generation scope the same way.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from typing import Any

import structlog

from repowise.core.cost_estimator.types import PageTypePlan
from repowise.core.generation.cascade import (
    CascadeMode,
    CascadeResult,
    PageDependencies,
    build_page_dependencies,
    expand_cascade,
)
from repowise.core.generation.models import (
    GENERATION_LEVELS,
    MODEL_WRITTEN_PAGE_TYPES,
    compute_page_id,
)
from repowise.core.generation.page_selection import (
    PageRecord,
    PageSelectionIntent,
    resolve_page_selection,
)
from repowise.core.generation.selection import Selection, SelectionInputs, select_pages

log = structlog.get_logger(__name__)

# Page types that describe the whole repository (as opposed to one file/module).
_REPO_WIDE_TYPES = frozenset({"repo_overview", "onboarding"})

# Structural pages the coverage budget does not rank: onboarding is curated, so
# init emits every one of them at every coverage. A ranked run includes the
# unwritten ones rather than leaving holes in the navigation. (repo_overview
# comes from the Selection itself.)
#
# Layer pages used to sit here too. They are retired — nothing emits one — so
# seeding an unwritten one would ask generation for a page it will not produce,
# and the run would report it missing every time.
_STRUCTURAL_PAGE_TYPES = frozenset({"onboarding"})


@dataclass(frozen=True)
class ScopePlan:
    """Everything the engine needs to run and report one scoped generation."""

    generate_ids: set[str]
    stale_ids: set[str]
    cost_plans: list[PageTypePlan]
    unknown_page_ids: tuple[str, ...]
    seed_count: int


def load_page_records(pages: list[Any]) -> list[PageRecord]:
    """Build :class:`PageRecord` views from persisted ``Page`` rows.

    A page is "template" (unwritten) when a model never touched it: the
    template provider stamps ``provider_name='template'`` and
    ``metadata.deterministic=True``. Either signal is enough.

    ``metadata.model_free`` overrides both. Those pages carry the same two
    signals and mean the opposite by them: their subkind is registered
    ``deterministic``, so no model is ever going to write one. Counting them as
    unwritten would offer them to ``generate --unwritten`` on every run, bill a
    cost estimate for prose that will not be written, and leave the reader UI's
    "bulk generate" affordance up on a wiki that is complete.
    """
    records: list[PageRecord] = []
    for p in pages:
        try:
            meta = json.loads(getattr(p, "metadata_json", None) or "{}")
        except ValueError:
            meta = {}
        model_free = bool(meta.get("model_free"))
        is_template = not model_free and (
            getattr(p, "provider_name", "") == "template" or bool(meta.get("deterministic"))
        )
        records.append(
            PageRecord(
                page_id=p.id,
                page_type=p.page_type,
                target_path=p.target_path,
                is_template=is_template,
                freshness_status=getattr(p, "freshness_status", "fresh"),
                pinned=bool(getattr(p, "pinned", False)),
                model_free=model_free,
            )
        )
    return records


async def _model_page_records(session: Any, repo_id: str) -> list[PageRecord]:
    """The stored pages of the types a model writes, as the planner reads them.

    Tombstones are left out because generation never schedules a retired page
    (the same filter as ``_load_page_rows``).
    """
    from sqlalchemy import select

    from repowise.core.persistence.models import Page

    rows = (
        await session.execute(
            select(Page).where(
                Page.repository_id == repo_id,
                Page.page_type.in_(list(MODEL_WRITTEN_PAGE_TYPES)),
                Page.freshness_status != "tombstone",
            )
        )
    ).scalars()
    return load_page_records(list(rows))


async def unwritten_model_page_count(session: Any, repo_id: str) -> int:
    """Pages a model writes that are still on their stub: what ``generate`` writes by default.

    Uses :func:`load_page_records`'s predicate, so a ``model_free`` page (written
    by a deterministic subkind) is not counted when ``generate --unwritten``
    would never select it.
    """
    return sum(1 for record in await _model_page_records(session, repo_id) if record.is_template)


async def has_model_written_page(session: Any, repo_id: str) -> bool:
    """Whether a model wrote any live page, of any type, in this wiki."""
    from sqlalchemy import select

    from repowise.core.persistence.models import Page
    from repowise.core.providers.llm.template import TEMPLATE_PROVIDER_NAME

    row = await session.execute(
        select(Page.id)
        .where(
            Page.repository_id == repo_id,
            Page.provider_name != TEMPLATE_PROVIDER_NAME,
            Page.freshness_status != "tombstone",
        )
        .limit(1)
    )
    return row.first() is not None


async def generate_model_calls(session: Any, repo_id: str, repo_path: Any) -> int:
    """Model calls a default ``generate`` makes: its pages plus the pending decision lanes.

    The pages are the unwritten ones and the pinned ones, which ``generate``
    always rewrites. The count any "about N minutes" for that run is sized
    by, so an estimate made before the run matches the one ``generate`` prints.
    """
    from pathlib import Path

    from repowise.core.decision_lanes import planned_lane_calls

    records = await _model_page_records(session, repo_id)
    pages = sum(1 for record in records if record.is_template or record.pinned)
    return pages + await planned_lane_calls(session, repo_id, Path(repo_path))


def _selection_inputs(
    *,
    parsed_files: list[Any],
    graph_builder: Any,
    config: Any,
    kg_ctx: Any,
    select_all: bool,
) -> SelectionInputs:
    """Bundle the inputs :func:`select_pages` needs from the rehydrated graph.

    Shared by the cascade-dependency selection (``select_all=True``) and the
    ranked coverage selection (``select_all=False`` + a coverage-scoped config),
    so both derive their page ids from the same graph metrics and KG modules.
    """
    try:
        community_info_map = graph_builder.community_info() or {}
    except Exception:
        community_info_map = {}

    kg_modules = None
    if kg_ctx and getattr(kg_ctx, "available", False):
        kg_modules = kg_ctx.get_modules() or None

    return SelectionInputs(
        parsed_files=parsed_files,
        pagerank=graph_builder.pagerank(),
        betweenness=graph_builder.betweenness_centrality(),
        community=graph_builder.community_detection(),
        community_info=community_info_map,
        git_meta_map=None,
        config=config,
        kg_modules=kg_modules,
        symbol_uses=graph_builder.symbol_uses(),
    )


def build_dependencies(
    *,
    parsed_files: list[Any],
    graph_builder: Any,
    config: Any,
    kg_ctx: Any,
    records: list[PageRecord],
    repo_name: str,
) -> PageDependencies:
    """Compute the structural file -> container-page map for cascade.

    Uses the same full-coverage selection the engine will use
    (``select_all=True``), so the module page ids it derives match the ones
    generation emits. Repo-wide ids are the overview + architecture pages
    (keyed by repo name) plus every persisted onboarding page.
    """
    # Full selection, not the ranked/budgeted path: cascade needs every
    # module group's real page id, not a coverage-limited subset.
    # This runs on every `update` (post-commit hook, watcher, polling), so its
    # cost was benchmarked rather than assumed cheap: median 15.33ms select /
    # 23.48ms build_dependencies on a ~1,250-file repo, 137.86ms / 204.91ms on
    # an ~11,187-file repo (see scripts/benchmark_scope_selection.py). Both
    # scale roughly linearly with file count, so this is safe to run inline on
    # a hook-driven update rather than needing a separate async pass.
    selection = select_pages(
        _selection_inputs(
            parsed_files=parsed_files,
            graph_builder=graph_builder,
            config=config,
            kg_ctx=kg_ctx,
            select_all=True,
        )
    )

    repo_wide_ids = [compute_page_id("repo_overview", repo_name)]
    repo_wide_ids += [r.page_id for r in records if r.page_type == "onboarding"]

    return build_page_dependencies(
        module_groups=selection.module_groups,
        repo_wide_ids=repo_wide_ids,
        flow_pages_of=_flow_dependencies(parsed_files, graph_builder),
    )


def _flow_dependencies(parsed_files: list[Any], graph_builder: Any) -> dict[str, tuple[str, ...]]:
    """``file -> flow page ids`` from the same selection generation runs.

    A graph that cannot be walked costs the flow pages their staleness signal,
    not the update, and says so: a silent empty map would leave every flow page
    looking current.
    """
    from repowise.core.generation.flow_pages import flow_pages_of_files, plans_for_index

    try:
        plans = plans_for_index(graph_builder, parsed_files)
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        log.warning("cascade.flow_dependencies_failed", error=str(exc))
        return {}
    return flow_pages_of_files(plans)


def selection_page_ids(sel: Selection, repo_name: str) -> set[str]:
    """Turn a budgeted :class:`Selection` into the page ids generation emits.

    Mirrors the id assignment in the page generator's level builders exactly
    (``levels.py``), so a ranked coverage pick names the same pages a full run
    at that coverage would write. The repo-wide overview page is
    keyed by the repo name; onboarding is not budgeted here (the caller adds it).
    """
    ids: set[str] = set()
    ids.update(compute_page_id("file_page", p) for p in sel.file_page_paths)
    ids.update(compute_page_id("module_page", mg.key) for mg in sel.module_groups)
    ids.update(compute_page_id("api_contract", p) for p in sel.api_contract_paths)
    ids.update(compute_page_id("infra_page", p) for p in sel.infra_paths)
    ids.update(
        compute_page_id("symbol_spotlight", f"{path}::{name}")
        for path, name in sel.symbol_spotlights
    )
    if sel.emit_repo_overview:
        ids.add(compute_page_id("repo_overview", repo_name))
    return ids


def build_ranked_seed(
    *,
    parsed_files: list[Any],
    graph_builder: Any,
    config: Any,
    kg_ctx: Any,
    records: list[PageRecord],
    repo_name: str,
    coverage_pct: float,
) -> set[str]:
    """The unwritten pages inside the top ``coverage_pct`` by importance.

    Runs the *budgeted* selection at ``coverage_pct`` (the same importance model
    ``repowise init`` uses at that coverage) and maps it to page ids. The
    file / module / symbol content pages are what coverage rations;
    the repo-wide and structural pages (overview, architecture, layers,
    onboarding) are always included when unwritten, as init emits them at every
    coverage. Only ids that exist as template pages survive: a written page is
    not re-billed, and a selected id with no page yet (a file added since
    indexing) is dropped, since ``generate`` only rewrites existing pages.

    ``coverage_pct`` no longer narrows anything: selection stopped rationing
    when the pages it rationed stopped costing tokens, so this returns every
    unwritten page rather than a top slice. The parameter and the flags behind
    it are retired with the rest of the coverage chooser.
    """
    coverage_cfg = replace(
        config, coverage_pct=coverage_pct, max_pages_pct=coverage_pct, deterministic=False
    )
    selection = select_pages(
        _selection_inputs(
            parsed_files=parsed_files,
            graph_builder=graph_builder,
            config=coverage_cfg,
            kg_ctx=kg_ctx,
            select_all=False,
        )
    )
    return _ranked_ids_to_seed(selection_page_ids(selection, repo_name), records)


def _ranked_ids_to_seed(ranked_ids: set[str], records: list[PageRecord]) -> set[str]:
    """Restrict ranked ids to the unwritten pages, adding structural pages.

    Layer + onboarding pages are structural: the budgeted selection does not
    rank them (layers come from KG membership, onboarding is curated), and init
    writes every one of them regardless of coverage. Add the unwritten ones so a
    coverage upgrade produces the same navigable wiki init would, then keep only
    ids that exist as template pages today.
    """
    structural_ids = {
        r.page_id for r in records if r.page_type in _STRUCTURAL_PAGE_TYPES and r.is_template
    }
    template_ids = {r.page_id for r in records if r.is_template}
    return (ranked_ids | structural_ids) & template_ids


def build_cost_plans(generate_ids: set[str]) -> list[PageTypePlan]:
    """Group the id set by page type into cost-estimator plans.

    Because ``generate_ids`` already carries the cascade fallout, the resulting
    estimate covers it too — the under-quote the plan warned about.
    """
    counts: dict[str, int] = {}
    for pid in generate_ids:
        ptype = pid.split(":", 1)[0]
        counts[ptype] = counts.get(ptype, 0) + 1
    return [
        PageTypePlan(page_type=ptype, count=n, level=GENERATION_LEVELS.get(ptype, 2))
        for ptype, n in sorted(counts.items(), key=lambda kv: GENERATION_LEVELS.get(kv[0], 2))
    ]


def narrow_to_model_written(plan: ScopePlan, records: list[PageRecord]) -> ScopePlan:
    """Keep the pages a model writes, in the generate set and the fallout, and re-price.

    A structural page has no model to write it, and neither has a ``model_free``
    one: ``repowise update`` refreshes the first from code, ``repowise update
    --full`` the second. Kept, they would be counted and priced as model pages.
    An id with no record yet is judged by its type alone.
    """
    model_free = {r.page_id for r in records if r.model_free}

    def written(ids: set[str]) -> set[str]:
        return {
            pid
            for pid in ids
            if pid.split(":", 1)[0] in MODEL_WRITTEN_PAGE_TYPES and pid not in model_free
        }

    gen = written(plan.generate_ids)
    return replace(
        plan,
        generate_ids=gen,
        stale_ids=written(plan.stale_ids),
        cost_plans=build_cost_plans(gen),
    )


def resolve_scope(
    *,
    records: list[PageRecord],
    intent: PageSelectionIntent,
    cascade_mode: CascadeMode,
    deps: PageDependencies,
    ranked_seed: set[str] | None = None,
) -> ScopePlan:
    """Resolve seeds -> cascade -> the full scope plan.

    ``ranked_seed`` short-circuits the intent selectors: a ``--coverage`` /
    ``--top`` run has already picked the exact page-id set by importance (see
    :func:`build_ranked_seed`), so it is used verbatim as the seed. Otherwise
    the intent (all / unwritten / stale / paths / ids) is resolved against the
    existing records.
    """
    if ranked_seed is not None:
        seed_ids = set(ranked_seed)
        unknown: tuple[str, ...] = ()
        seed_count = len(seed_ids)
    else:
        seeds = resolve_page_selection(records, intent)
        seed_ids = set(seeds.page_ids)
        unknown = seeds.unknown_page_ids
        seed_count = len(seeds)

    cascade: CascadeResult = expand_cascade(seed_ids, cascade_mode, deps)
    return ScopePlan(
        generate_ids=cascade.generate_ids,
        stale_ids=cascade.stale_ids,
        cost_plans=build_cost_plans(cascade.generate_ids),
        unknown_page_ids=unknown,
        seed_count=seed_count,
    )
