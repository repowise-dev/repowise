"""Refresh a template wiki on an index-only update.

``repowise init --index-only`` renders a complete wiki from the repo's
structure. Without this module that wiki would be frozen at the commit it was
built from: an index-only update refreshes the graph, git history, health and
dead code, but never touched a page, because before templates existed there
were no pages on that path to touch.

Re-rendering costs nothing (no provider, no tokens), so the changed files'
pages are re-rendered on every update, the same set the LLM path would
regenerate. The work is deliberately narrow compared with
``full_persist.save_docs``: no decision extraction, no decision evolution, no KG
enrichment. All three are prompting, and this path has no model.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from repowise.cli.helpers import console, resolve_max_file_pages, run_async
from repowise.core.persistence import (
    load_stale_structural_file_paths as load_stale_structural_file_paths,
)
from repowise.core.redaction import redact_secrets
from repowise.core.settings.model import flag


def deterministic_embedder_name(cfg: dict, repo_path: Path | str | None = None) -> str:
    """Resolve the embedder for a no-spend run, honouring only an explicit one.

    Same rule as ``init --index-only``: a hosted embedder is a real bill, and
    ``resolve_embedder`` will infer one from any LLM key that happens to be in
    the environment. On a run sold as costing nothing, only a name the user
    actually chose counts, and index-only init persists that choice to
    ``.repowise/config.yaml``. Everything else falls back to the mock, which
    leaves full-text search working.
    """
    from repowise.cli.providers import resolve_embedder
    from repowise.cli.providers.embedders import is_free_embedder
    from repowise.core.providers.llm.resolve import repo_getenv

    env_lookup = repo_getenv(repo_path)
    # The variable beats the pin, as it does on every other path.
    chosen = (env_lookup("REPOWISE_EMBEDDER") or "").strip() or cfg.get("embedder")
    if chosen:
        return str(chosen)
    # Nothing was chosen, so whatever resolve_embedder returns was inferred
    # from a key. Only the ones that cannot bill survive that.
    resolved = resolve_embedder(None, repo_path=repo_path)
    return resolved if is_free_embedder(resolved) else "mock"


def load_prior_page_ids(
    repo_path: Path,
    page_types: Iterable[str] | None = None,
    *,
    content_paths: Iterable[str] = (),
    load_revisions: bool = False,
) -> dict:
    """Every page already in the wiki (of *page_types*, when given), without its body.

    Interlinking and related-pages resolve references against this, so a
    re-rendered page can still link to the pages this run did not touch.
    Bodies are read only for the pages of *content_paths*, the files this run
    re-renders: a page that comes out byte-identical keeps its stored vector.
    *load_revisions* reads all revision metadata without page bodies. Bounded
    rendering loads its selected bodies after planning.
    """
    return run_async(
        _load_prior_page_ids(repo_path, page_types, set(content_paths), load_revisions)
    )


async def _load_prior_page_ids(
    repo_path: Path,
    page_types: Iterable[str] | None,
    content_paths: set[str],
    load_revisions: bool = False,
) -> dict:
    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.persistence import create_engine, create_session_factory, get_session

    engine = create_engine(get_db_url_for_repo(repo_path))
    try:
        from sqlalchemy import select as sa_select

        from repowise.core.generation.onboarding.slots import SLOT_HOW_IT_WORKS, target_path
        from repowise.core.generation.page_generator import PriorPage
        from repowise.core.persistence.crud import get_repository_by_path
        from repowise.core.persistence.models import Page

        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            if repo is None:
                return {}
            query = sa_select(Page.id, Page.target_path, Page.title, Page.freshness_status).where(
                Page.repository_id == repo.id
            )
            if page_types is not None:
                query = query.where(Page.page_type.in_(tuple(page_types)))
            rows = (await session.execute(query)).all()
            prior: dict = {
                pid: PriorPage("", "", "", title=title or "", freshness_status=status or "")
                for pid, _tp, title, status in rows
            }
            if load_revisions:
                prior.update(
                    await _prior_bodies(session, repo.id, list(prior), include_content=False)
                )
            # How It Works keeps what starts the code for a run that cannot list it.
            content_paths = content_paths | {target_path(SLOT_HOW_IT_WORKS)}
            wanted = [
                pid
                for pid, tp, *_ in rows
                if (tp or "").split("::", 1)[0] in content_paths
                # Their metadata says which routes they list.
                or pid.startswith("api_contract:")
            ]
            prior.update(await _prior_bodies(session, repo.id, wanted))
            return prior
    except Exception:
        return {}
    finally:
        await engine.dispose()


async def _prior_bodies(
    session: Any, repository_id: str, page_ids: list[str], *, include_content: bool = True
) -> dict:
    """Stored bodies of *page_ids*. Best effort: without them every page re-embeds."""
    if not page_ids:
        return {}
    from repowise.core.persistence.crud import load_prior_pages

    try:
        return await load_prior_pages(
            session, repository_id, page_ids=page_ids, include_content=include_content
        )
    except Exception:
        return {}


def regenerate_deterministic_pages(
    *,
    repo_path: Path,
    parsed_files: list,
    source_map: dict,
    graph_builder: Any,
    repo_structure: Any,
    git_meta_map: dict,
    regenerate_paths: list[str],
    cfg: dict,
    concurrency: int,
    degraded: list[str],
    dead_code_report: Any = None,
    prior_page_ids: dict | None = None,
    kg_data: dict | None = None,
    full_scope: bool = False,
    stats_out: dict[str, Any] | None = None,
    embed_during_generation: bool = True,
    render_budget: int | None = None,
    changed_paths: set[str] | None = None,
    only_page_ids: set[str] | None = None,
    template_changed: bool = False,
) -> list:
    """Re-render the template pages for *regenerate_paths*. Never raises.

    Only the changed files' own pages. The repo-wide pages (cycles, modules,
    layers, overview, architecture diagram, onboarding) describe the whole
    repository and would be rendered here from a view containing only the
    changed files, so they are left as the last full run wrote them.

    A failure here degrades the run rather than failing it: the index half of
    an index-only update is the half the post-commit hook depends on, and it
    has already been computed by the time this runs.
    """
    return _render_pages(
        repo_path=repo_path,
        parsed_files=parsed_files,
        source_map=source_map,
        graph_builder=graph_builder,
        repo_structure=repo_structure,
        git_meta_map=git_meta_map,
        regenerate_paths=regenerate_paths,
        cfg=cfg,
        concurrency=concurrency,
        degraded=degraded,
        dead_code_report=dead_code_report,
        prior_page_ids=prior_page_ids,
        kg_data=kg_data,
        degrade_label="Template page refresh",
        full_scope=full_scope,
        stats_out=stats_out,
        embed_during_generation=embed_during_generation,
        render_budget=render_budget,
        changed_paths=changed_paths,
        only_page_ids=only_page_ids,
        template_changed=template_changed,
    )


def regenerate_deterministic_page_ids(
    *,
    repo_path: Path,
    parsed_files: list,
    source_map: dict,
    graph_builder: Any,
    repo_structure: Any,
    git_meta_map: dict,
    page_ids: set[str],
    git_decay_map: dict[str, dict] | None = None,
    cfg: dict,
    concurrency: int,
    degraded: list[str],
    dead_code_report: Any = None,
    prior_page_ids: dict | None = None,
    kg_data: dict | None = None,
    vector_store: Any = None,
    stats_out: dict[str, Any] | None = None,
    embed_during_generation: bool = True,
) -> list:
    """Render exact deterministic page ids from the complete repository view.

    Used for whole-repository structural pages such as SCCs that cannot be
    rebuilt from the changed-file slice.  The TemplateProvider guarantees this
    recovery path makes no LLM calls; ``only_page_ids`` keeps it from rendering
    unrelated module/overview/onboarding pages while the level ladder reaches
    the requested structural level.
    """
    if counting := page_ids & _history_page_ids():
        git_meta_map, page_ids = _with_repo_wide_git(
            repo_path,
            git_meta_map,
            git_decay_map or {},
            page_ids,
            counting,
            degraded,
            exclude_patterns=cfg.get("exclude_patterns"),
        )
    if not page_ids:
        return []
    degraded_before = len(degraded)
    pages = _render_pages(
        repo_path=repo_path,
        parsed_files=parsed_files,
        source_map=source_map,
        graph_builder=graph_builder,
        repo_structure=repo_structure,
        git_meta_map=git_meta_map,
        regenerate_paths=[],
        cfg=cfg,
        concurrency=concurrency,
        degraded=degraded,
        dead_code_report=dead_code_report,
        prior_page_ids=prior_page_ids,
        kg_data=kg_data,
        degrade_label="Structural page refresh",
        only_page_ids=page_ids,
        vector_store=vector_store,
        stats_out=stats_out,
        embed_during_generation=embed_during_generation,
    )
    onboarding = {pid for pid in page_ids if pid.startswith("onboarding:")}
    if onboarding and len(degraded) == degraded_before:
        from .catch_up import retire_unproduced

        # An onboarding page whose gate fails is not yielded; no later run would yield it.
        # shortcut: a page whose own render raises is dropped without a degraded
        # entry, so it reads as not yielded too (as in the catch-up's generate path);
        # upgrade when the generator reports the ids that failed.
        retire_unproduced(repo_path, onboarding, pages)
    return pages


def _history_page_ids() -> set[str]:
    """The onboarding pages that count every file's history."""
    from repowise.core.generation.models import compute_page_id
    from repowise.core.generation.onboarding import iter_specs, target_path

    return {
        compute_page_id("onboarding", target_path(spec.slot))
        for spec in iter_specs()
        if spec.needs_git_history
    }


def repo_wide_git_meta(
    repo_path: Path,
    git_meta_map: dict,
    git_decay_map: dict[str, dict],
    exclude_patterns: list[str] | None,
) -> dict | None:
    """Every file's git row as a full index has it; ``None`` when the store is unreadable."""
    from repowise.core.pipeline.incremental import as_full_index_git_rows

    full = with_stored_git_meta(repo_path, git_meta_map, None)
    if full is None:
        return None
    return as_full_index_git_rows(repo_path, full, git_meta_map, git_decay_map, exclude_patterns)


def pages_with_moved_hotspots(run: Any) -> list[str]:
    """Files outside the page plan whose page has a hotspot line this run makes wrong."""
    from repowise.core.generation.selection.selector import file_page_eligible

    from .persistence import _load_page_paths_and_hotspots

    planned = set(run.affected.regenerate)
    # An idle row carries a flag only when it moved; a full history read ranks every file.
    flags = {
        path: row["is_hotspot"]
        for path, row in {**run.git_meta_map, **run.git_decay_map}.items()
        if "is_hotspot" in row and path not in planned
    }
    if not flags:
        return []
    stored = run_async(_load_page_paths_and_hotspots(run.repo_path))
    # Unknown pages: a page too many beats an old line no later update looks at.
    paged, hot = stored or (flags.keys(), None)
    return sorted(
        path
        for path, parsed in ((pf.file_info.path, pf) for pf in run.parsed_files)
        if path in flags
        and path in paged
        and (hot is None or flags[path] != (path in hot))
        # Without its flag a file with no symbols has no page: the persist retires it.
        and file_page_eligible(parsed, is_hotspot=flags[path])
    )


def _with_repo_wide_git(
    repo_path: Path,
    git_meta_map: dict,
    git_decay_map: dict[str, dict],
    page_ids: set[str],
    counting: set[str],
    degraded: list[str],
    *,
    exclude_patterns: list[str] | None,
) -> tuple[dict, set[str]]:
    """Every file's git row, for the pages of *counting*, which count history repo-wide.

    Unreadable: those pages stay stale for the next run.
    """
    rows = repo_wide_git_meta(repo_path, git_meta_map, git_decay_map, exclude_patterns)
    if rows is not None:
        return rows, page_ids
    degraded.append("Onboarding page refresh: stored git history unreadable")
    return git_meta_map, page_ids - counting


def _render_pages(
    *,
    repo_path: Path,
    parsed_files: list,
    source_map: dict,
    graph_builder: Any,
    repo_structure: Any,
    git_meta_map: dict,
    regenerate_paths: list[str],
    cfg: dict,
    concurrency: int,
    degraded: list[str],
    dead_code_report: Any,
    prior_page_ids: dict | None,
    kg_data: dict | None,
    degrade_label: str,
    full_scope: bool = False,
    only_page_ids: set[str] | None = None,
    vector_store: Any = None,
    stats_out: dict[str, Any] | None = None,
    embed_during_generation: bool = True,
    render_budget: int | None = None,
    changed_paths: set[str] | None = None,
    template_changed: bool = False,
) -> list:
    """Render the changed files' pages from structure (free, no LLM).

    Every file page is structural now, so there is one render mode: the template
    renderer, driven by ``deterministic=True``. There is no model path to choose.

    ``stats_out["embed_failed_pages"]`` accumulates the pages whose vectors
    failed to land, so the caller can fail the run instead of reporting a
    healthy semantic index. ``stats_out["unembedded"]`` says the run had no
    store to embed them into.

    A configuration-driven rebuild embeds the finalized pages at persistence.
    It disables generation-time embedding to avoid embedding the same pages
    twice while retaining the post-generation links in the final vectors.
    """
    from repowise.core.generation import ContextAssembler, GenerationConfig, PageGenerator
    from repowise.core.providers.llm.template import TemplateProvider

    regen_set = set(regenerate_paths)
    complete_context = full_scope or only_page_ids is not None
    affected_parsed = (
        list(parsed_files)
        if complete_context
        else [pf for pf in parsed_files if pf.file_info.path in regen_set]
    )
    affected_source = (
        dict(source_map)
        if complete_context
        else {p: s for p, s in source_map.items() if p in regen_set}
    )
    if not affected_parsed:
        # Nothing to parse is an empty plan, not a failed one: a budget run must
        # still record completion for a repository with no source left.
        if render_budget is not None and stats_out is not None:
            stats_out.setdefault("render_stale_ids", set())
        return []

    try:
        config = GenerationConfig.from_repo_config(
            cfg,
            deterministic=True,
            file_pages_only=not complete_context,
            max_concurrency=concurrency,
            language=cfg.get("language", "en"),
            enable_onboarding=flag(cfg.get("enable_onboarding"), True),
            wiki_style=cfg.get("wiki_style", "comprehensive"),
            max_file_pages=resolve_max_file_pages(config=cfg),
        )

        # Only build a store when there is a real embedder to build it with.
        # The mock is the index-only default, and writing its 8-wide vectors
        # into a store some earlier run filled at 1536 would rebuild the store
        # at the new width, taking every page and decision embedding with it.
        # Skipping leaves that store untouched; full-text search is unaffected
        # either way. It also keeps the store's load off the post-commit hook's
        # path, which is the one place in this command that avoids it.
        resolved_vector_store = vector_store
        try:
            embedder_name = deterministic_embedder_name(cfg, repo_path=repo_path)
        except TypeError:
            embedder_name = deterministic_embedder_name(cfg)
        if not embed_during_generation:
            resolved_vector_store = None
        elif resolved_vector_store is None and embedder_name != "mock":
            from repowise.cli.providers import build_embedder, build_vector_store

            from .owed_vectors import left_to_other_model

            try:
                resolved_vector_store = build_vector_store(
                    repo_path, build_embedder(embedder_name, repo_path)
                )
                if left_to_other_model(repo_path, resolved_vector_store):
                    resolved_vector_store = None
            except Exception as exc:  # embedding is optional; FTS still indexes
                degraded.append(f"Page embedding: {redact_secrets(str(exc))}")

        generator = PageGenerator(
            TemplateProvider(),
            ContextAssembler(config, repo_path=repo_path),
            config,
            vector_store=resolved_vector_store,
            language=config.language,
            # Every persisted page id, so interlinking and related-pages can
            # resolve references to pages outside this run's slice. Not a reuse
            # gate: template pages persist an empty content_hash precisely so a
            # later model run cannot inherit their content.
            prior_pages=prior_page_ids or {},
            repo_path=repo_path,
        )

        # Selection still owns file caps and complete repository context.
        async def generate() -> list:
            from .persistence import PageCheckpointer

            checkpoint = PageCheckpointer(repo_path, repo_path.name)
            if render_budget is not None:
                await checkpoint.start()

            async def prepare_render(stale_ids: set[str]) -> None:
                await checkpoint.mark_stale(stale_ids)
                # Embedding reuse needs selected bodies; map pages also read
                # their parts' openings. Other page bodies stay out of memory.
                wanted = generator.render_selected_ids | {
                    pid for pid in generator._prior_pages if pid.startswith("module_page:")
                }
                generator._prior_pages.update(await checkpoint.load_prior_pages(wanted))

            try:
                return await generator.generate_all(
                    affected_parsed,
                    affected_source,
                    graph_builder,
                    repo_structure,
                    repo_path.name,
                    git_meta_map=git_meta_map,
                    repo_path=repo_path,
                    dead_code_report=dead_code_report,
                    kg_data=kg_data,
                    only_page_ids=only_page_ids,
                    # Without it a failed embed was logged and nothing else.
                    on_warning=degraded.append,
                    render_budget=render_budget,
                    changed_paths=changed_paths,
                    template_changed=template_changed,
                    render_stats=stats_out,
                    on_page_ready=checkpoint.commit_page if render_budget is not None else None,
                    on_render_plan=prepare_render if render_budget is not None else None,
                )
            finally:
                if render_budget is not None:
                    await checkpoint.close()
                    if checkpoint.failure:
                        degraded.append(f"Per-page crash checkpointing: {checkpoint.failure}")

        with console.status("  Rebuilding documentation pages from code…"):
            pages = run_async(generate())
        if stats_out is not None:
            if embed_during_generation and resolved_vector_store is None:
                stats_out["unembedded"] = True
            stats_out["embed_failed_pages"] = (
                stats_out.get("embed_failed_pages", 0) + generator.embed_failed_pages
            )
            refused = getattr(generator, "embed_refused_pages", 0)
            if refused:
                stats_out["embed_refused_pages"] = stats_out.get("embed_refused_pages", 0) + refused
            error_type = getattr(generator, "embed_error_type", None)
            if error_type and not stats_out.get("embed_error_type"):
                stats_out["embed_error_type"] = error_type
        return pages
    except Exception as exc:
        degraded.append(f"{degrade_label}: {exc}")
        return []


def mark_render_backlog(repo_path: Path, page_ids: set[str]) -> None:
    """Report untouched stale pages through the existing freshness owner."""
    if not page_ids:
        return

    async def mark() -> None:
        from repowise.cli.helpers import get_db_url_for_repo
        from repowise.core.persistence import (
            create_engine,
            create_session_factory,
            get_repository_by_path,
            get_session,
        )
        from repowise.core.pipeline.persist.tombstones import mark_page_ids_stale

        engine = create_engine(get_db_url_for_repo(repo_path))
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo = await get_repository_by_path(session, str(repo_path))
                if repo is not None:
                    await mark_page_ids_stale(session, repo.id, page_ids)
        finally:
            await engine.dispose()

    run_async(mark())


def persist_deterministic_pages(
    *,
    repo_path: Path,
    generated_pages: list,
    decay_paths: list[str],
    degraded: list[str],
) -> int:
    """Write the re-rendered pages, decay the rest, and index them for search.

    Returns the repository's total page count, so the caller can stamp
    ``state["total_pages"]`` with the real DB number rather than accumulating.
    Runs before ``persist_incremental_index`` and in its own session: the pages
    must land before that call tombstones the ones whose files are gone, and
    page upserts are idempotent, so an interrupted run re-runs rather than
    tearing the index.
    """
    return run_async(
        _persist_async(
            repo_path=repo_path,
            generated_pages=generated_pages,
            decay_paths=decay_paths,
            degraded=degraded,
        )
    )


async def _persist_async(
    *,
    repo_path: Path,
    generated_pages: list,
    decay_paths: list[str],
    degraded: list[str],
) -> int:
    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.persistence import (
        FullTextSearch,
        create_engine,
        create_session_factory,
        get_session,
        init_db,
        upsert_pages_from_generated,
        upsert_repository,
    )

    url = get_db_url_for_repo(repo_path)
    engine = create_engine(url)
    total = 0
    try:
        await init_db(engine)
        sf = create_session_factory(engine)
        async with get_session(sf) as session:
            repo = await upsert_repository(session, name=repo_path.name, local_path=str(repo_path))
            repo_id = repo.id
            await upsert_pages_from_generated(session, generated_pages, repo_id)

            # No related-pages backfill here. ``persist_incremental_index``
            # runs one repo-wide immediately after this, unskipped, so it
            # already heals these pages; doing it first and exempting them
            # would skip the only pages that need it.

            # Pages the cascade reached but the budget did not: marked stale so
            # the coverage view is honest about which template pages predate
            # the current commit.
            try:
                from repowise.core.pipeline.persist import mark_stale_pages

                await mark_stale_pages(session, repo_id, decay_paths or [])
            except Exception as exc:
                degraded.append(f"Stale-page decay: {exc}")

            # No page-tree rebuild here. ``persist_incremental_index`` runs one
            # unconditionally right after this call returns (see the caller in
            # ``update_cmd/command.py``), and it runs it *after* the sweeps and
            # tombstones this session cannot see — so it is strictly the better
            # placed of the two, and doing it twice only pays for a repo-wide
            # page read that the second pass immediately repeats. Same reason as
            # the related-pages backfill above. The cost of deferring is
            # atomicity: placement no longer commits in the same session as the
            # pages, so if the process dies between the two, this run's pages
            # sit unplaced until the next update. Recovery needs nothing to
            # re-render, since that rebuild runs unconditionally.

            # Real DB total, not an accumulation: regeneration upserts, so
            # adding len(generated_pages) each run inflates the count forever.
            total = len(generated_pages)
            try:
                from sqlalchemy import func as sa_func
                from sqlalchemy import select as sa_select

                from repowise.core.persistence.models import Page

                count_result = await session.execute(
                    sa_select(sa_func.count())
                    .select_from(Page)
                    .where(Page.repository_id == repo_id)
                )
                total = int(count_result.scalar_one())
            except Exception as exc:
                degraded.append(f"Page count: {exc}")

        try:
            fts = FullTextSearch(engine, repository_id=repo_id)
            await fts.ensure_index()
            await fts.index_pages(generated_pages)
        except Exception as exc:
            degraded.append(f"Full-text index: {exc}")
    finally:
        await engine.dispose()
    return total


def load_file_page_render_keys(repo_path: Path) -> dict[str, str]:
    """``page_id -> render key`` for every file page already in the wiki.

    A row with no key is kept rather than skipped: that is what a page written
    before the renderer carried a fingerprint looks like, and it is exactly the
    population the first run after that change has to refresh.
    """
    return run_async(_load_file_page_render_keys(repo_path))


def load_stale_file_page_ages(repo_path: Path) -> dict[str, float]:
    """``{file_path: staleness_age_seconds}`` for already-stale file pages.

    Drives the cascade-budget ordering in
    :func:`~repowise.core.ingestion.change_detector.ChangeDetector.get_affected_pages`
    so a constrained docs run spends its LLM calls on the oldest stale pages
    rather than reordering purely by importance (issues #847 / #851). Best
    effort, like the render-key load: an unreadable store yields ``{}``, which
    keeps the historical pure-importance ordering.
    """
    return run_async(_load_stale_file_page_ages(repo_path))


async def _load_stale_file_page_ages(repo_path: Path) -> dict[str, float]:
    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        get_stale_file_page_ages,
    )

    engine = create_engine(get_db_url_for_repo(repo_path))
    try:
        async with get_session(create_session_factory(engine)) as session:
            from repowise.core.persistence.crud import get_repository_by_path

            repo = await get_repository_by_path(session, str(repo_path))
            if repo is None:
                return {}
            return await get_stale_file_page_ages(session, repo.id)
    except Exception:
        return {}
    finally:
        await engine.dispose()


async def _load_file_page_render_keys(repo_path: Path) -> dict[str, str]:
    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.persistence import create_engine, create_session_factory, get_session

    engine = create_engine(get_db_url_for_repo(repo_path))
    try:
        import json

        from sqlalchemy import select as sa_select

        from repowise.core.generation.page_generator.structural import RENDER_KEY
        from repowise.core.persistence.crud import get_repository_by_path
        from repowise.core.persistence.models import Page

        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            if repo is None:
                return {}
            rows = await session.execute(
                sa_select(Page.id, Page.metadata_json).where(
                    Page.repository_id == repo.id, Page.page_type == "file_page"
                )
            )
            keys: dict[str, str] = {}
            for pid, meta_json in rows:
                try:
                    meta = json.loads(meta_json or "{}")
                except (TypeError, ValueError):
                    meta = {}
                keys[pid] = str(meta.get(RENDER_KEY) or "")
            return keys
    except Exception:
        # Never block an update on this. Returning nothing means no page looks
        # stale, so the run does what it would have done before the salt.
        return {}
    finally:
        await engine.dispose()


def hydrate_symbol_complexity(repo_path: Path, parsed_files: list, paths: set[str]) -> None:
    """Restore stored ``complexity_estimate`` on the symbols of *paths*.

    A parse leaves every symbol at the default of 1; only health analysis
    measures it, and an update analyses the changed files alone. Any other
    file it re-renders would otherwise print 1 on every spotlight. The stored
    value is what the last full health run measured for code that has not
    changed since. Best effort: an unreadable store leaves the defaults.
    """
    if not paths:
        return
    from repowise.core.pipeline.persist import apply_stored_complexity

    stored = run_async(_load_symbol_complexity(repo_path))
    apply_stored_complexity([pf for pf in parsed_files if pf.file_info.path in paths], stored)


async def _load_symbol_complexity(repo_path: Path) -> dict[str, int]:
    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.persistence import create_engine, create_session_factory, get_session

    engine = create_engine(get_db_url_for_repo(repo_path))
    try:
        from repowise.core.persistence.crud import get_repository_by_path
        from repowise.core.pipeline.persist import stored_symbol_complexity

        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            if repo is None:
                return {}
            return await stored_symbol_complexity(session, repo.id)
    except Exception:
        return {}
    finally:
        await engine.dispose()


def with_stored_git_meta(
    repo_path: Path, git_meta_map: dict, paths: list[str] | None
) -> dict | None:
    """*git_meta_map* plus the stored git rows of the *paths* it lacks (``None``: every file's).

    An update re-indexes git for the changed files only, but re-renders their
    neighbours too. Without their stored rows those pages lose every
    history-driven section. Fresh rows win over stored ones. ``None`` when the
    store could not be read: rendering then would strip history it holds.
    """
    missing = None if paths is None else [p for p in dict.fromkeys(paths) if p not in git_meta_map]
    if missing == []:
        return git_meta_map
    from repowise.core.pipeline.incremental import load_stored_git_rows

    stored = run_async(load_stored_git_rows(repo_path, missing))
    return None if stored is None else {**stored, **git_meta_map}


def load_spotlight_render_keys(repo_path: Path) -> dict[str, list[str]]:
    """``defining file path -> render keys`` for the wiki's symbol spotlights.

    Grouped by file rather than returned per page id because that is the unit
    the sweep and the regeneration both work in: a spotlight's target path is
    ``<file>::<symbol>``, and one stale spotlight makes its whole file the work
    item. A row with no key is kept as an empty string, which is what a page
    written before spotlights carried a fingerprint looks like.
    """
    return run_async(_load_spotlight_render_keys(repo_path))


async def _load_spotlight_render_keys(repo_path: Path) -> dict[str, list[str]]:
    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.persistence import create_engine, create_session_factory, get_session

    engine = create_engine(get_db_url_for_repo(repo_path))
    try:
        import json

        from sqlalchemy import select as sa_select

        from repowise.core.generation.page_generator.structural import RENDER_KEY
        from repowise.core.persistence.crud import get_repository_by_path
        from repowise.core.persistence.models import Page

        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            if repo is None:
                return {}
            rows = await session.execute(
                sa_select(Page.target_path, Page.metadata_json).where(
                    Page.repository_id == repo.id, Page.page_type == "symbol_spotlight"
                )
            )
            keys: dict[str, list[str]] = {}
            for target_path, meta_json in rows:
                if not target_path or "::" not in target_path:
                    # Not a shape this sweep can attribute to a file. Skipping
                    # it means the page is left alone rather than re-rendered
                    # on every run against an expectation we cannot compute.
                    continue
                try:
                    meta = json.loads(meta_json or "{}")
                except (TypeError, ValueError):
                    meta = {}
                file_path = target_path.split("::", 1)[0]
                keys.setdefault(file_path, []).append(str(meta.get(RENDER_KEY) or ""))
            return keys
    except Exception as exc:
        # Same contract as the file-page loader: never block an update on it.
        # Said out loud rather than swallowed, because the failure is silent by
        # construction — returning nothing makes every spotlight look current,
        # so an improved template would quietly never land and the run would
        # still report success. Printed rather than logged: the CLI sets the
        # logger to ERROR, so a warning there would not survive.
        console.print(f"[yellow]Could not read spotlight render keys: {exc}[/yellow]")
        return {}
    finally:
        await engine.dispose()


# Repo-wide pages the cascade marks stale on any decay. Both are model types.
_REPO_WIDE_MODEL_TYPES = ("repo_overview", "onboarding")


def split_cascade_overflow(rows: list[Any], skipped_paths: list[str]) -> tuple[int, int]:
    """``(model_pages, structural_pages)`` that budget-skipped files decay.

    ``rows`` are ``(page_type, target_path, metadata_json)``. Mirrors the
    ``none`` cascade the persist step applies: each file's page, the module
    and flow pages that cover it, and the repo-wide pages. A model-free
    page counts as structural (``is_model_written``).
    """
    import json

    from repowise.core.generation.models import is_model_written

    skipped = set(skipped_paths)
    model = structural = 0
    for page_type, target_path, meta_json in rows:
        if page_type == "file_page":
            structural += target_path in skipped
            continue
        if page_type not in _REPO_WIDE_MODEL_TYPES:
            try:
                meta = json.loads(meta_json or "{}")
            except (TypeError, ValueError):
                continue
            if not skipped.intersection(meta.get("file_paths") or meta.get("files") or []):
                continue
        if is_model_written(page_type, meta_json):
            model += 1
        else:
            structural += 1
    return model, structural


def load_cascade_overflow_split(
    repo_path: Path, skipped_paths: list[str]
) -> tuple[int, int] | None:
    """:func:`split_cascade_overflow` over the store; ``None`` when unreadable."""
    return run_async(_load_cascade_overflow_split(repo_path, skipped_paths))


async def _load_cascade_overflow_split(
    repo_path: Path, skipped_paths: list[str]
) -> tuple[int, int] | None:
    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.persistence import create_engine, create_session_factory, get_session

    engine = create_engine(get_db_url_for_repo(repo_path))
    try:
        from sqlalchemy import select as sa_select

        from repowise.core.persistence.crud import get_repository_by_path
        from repowise.core.persistence.models import Page

        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            if repo is None:
                return None
            rows = await session.execute(
                sa_select(Page.page_type, Page.target_path, Page.metadata_json).where(
                    Page.repository_id == repo.id,
                    Page.page_type.in_(
                        [
                            "file_page",
                            "module_page",
                            "flow_page",
                            *_REPO_WIDE_MODEL_TYPES,
                        ]
                    ),
                    Page.freshness_status != "tombstone",
                )
            )
            return split_cascade_overflow(list(rows), skipped_paths)
    except Exception:
        # The caller falls back to the unsplit warning.
        return None
    finally:
        await engine.dispose()
