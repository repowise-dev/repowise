"""The stale pages an update can regenerate, which are the only ones that wake it."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from repowise.core.docs_mode import resolve_docs_mode
from repowise.core.settings.model import flag

from .options import UpdateOptions, UpdateRun

if TYPE_CHECKING:
    from repowise.core.ingestion.change_detector import AffectedPages


def can_regenerate_pages(run: UpdateRun, opts: UpdateOptions) -> bool:
    """Whether this run's mode writes pages at all."""
    if opts.defer_docs:
        return False
    if run.index_only:
        # Index-only renders template wikis only; model pages wait for a model run.
        return resolve_docs_mode(run.state) == "deterministic"
    # An explicit --provider or --docs asked for a model: resolve (or prompt) as before.
    if opts.provider_name is not None or opts.docs_flag is True:
        return True
    from repowise.core.providers.llm.registry import provider_available_for_repo

    return provider_available_for_repo(run.repo_path)


def pages_of_moved_links(
    run: UpdateRun, opts: UpdateOptions, file_diffs: list
) -> AffectedPages | None:
    """The file pages of a wiki built from code whose text this change can move.

    Those of the changed files and of both files of every link the change added or
    dropped: a page lists the files its file uses and the ones that use it, never
    what they contain. Rendering is free, so nothing is left stale unless
    ``--cascade-budget`` asks for it, or only uncommitted files changed: that run
    keeps the knowledge graph, and a page rendered without it loses its layer.

    ``None`` when a model writes the wiki, or when nothing tells which links moved:
    the caller then takes the importers of the changed files, within the budget.
    """
    from repowise.core.ingestion.change_detector import AffectedPages
    from repowise.core.pipeline.incremental.graph import persisted_paths

    # Also when this run defers its pages: they are then owed to the next one, and
    # the graph it stores no longer tells which links moved.
    if not (run.index_only and resolve_docs_mode(run.state) == "deterministic"):
        return None
    moved = _files_of_moved_links(run)
    if moved is None:
        return None
    changed = dict.fromkeys(persisted_paths(file_diffs, run.graph_builder))
    pages = [*changed, *sorted(moved - changed.keys())]
    budget = len(pages) if opts.cascade_budget is None else max(opts.cascade_budget, 0)
    if run.working_tree_only:
        budget = min(budget, len(changed))
    return AffectedPages(
        regenerate=pages[:budget],
        rename_patch=[],
        decay_only=pages[budget:],
        stale_due_to_budget=len(pages[budget:]),
    )


def leave_moved_links_stale(run: UpdateRun) -> None:
    """Mark the file pages of a wiki a model writes whose links moved and this run does not render.

    The cascade follows the importers in the graph as it is now, so it misses the file
    a change starts or stops importing. No model writes a file page: a later update
    renders it. Marked here, not through ``decay_only``: a run over the index alone
    drops that list, and it reaches the pages a model writes above the file.
    """
    from repowise.cli.helpers import run_async

    # With the index lost the store has no links to compare with: all would look moved.
    moved = None if run.index_lost else _files_of_moved_links(run)
    # A run over the index alone renders no page of this wiki, its planned ones included.
    rendered = () if run.index_only else run.affected.regenerate
    if not moved or not (left := moved.difference(rendered)):
        return
    try:
        run_async(_mark_file_pages(run, left))
    except Exception as exc:
        run.degraded.append(f"Pages of moved imports: {exc}")


async def _mark_file_pages(run: UpdateRun, paths: set[str]) -> None:
    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import get_repository_by_path
    from repowise.core.pipeline.persist import mark_stale_pages

    engine = create_engine(get_db_url_for_repo(run.repo_path))
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(run.repo_path))
            if repo is not None:
                await mark_stale_pages(session, repo.id, sorted(paths))
    finally:
        await engine.dispose()


def _files_of_moved_links(run: UpdateRun) -> set[str] | None:
    """The indexed files at either end of a link that moved; ``None`` when nothing tells."""
    from repowise.core.pipeline.incremental.changes import (
        SHORT_GRAPH,
        GraphDelta,
        files_with_moved_links,
        files_with_unstored_links,
    )

    from .deterministic import load_stored_file_links

    delta = getattr(run.graph_builder, "graph_delta", None)
    if isinstance(delta, GraphDelta):
        moved = files_with_moved_links(delta)
    elif getattr(delta, "reason", None) == SHORT_GRAPH:
        return None  # The links the graph lacks would look dropped.
    elif (stored := load_stored_file_links(run.repo_path)) is not None:
        moved = files_with_unstored_links(run.graph_builder.graph(), stored)
    else:
        return None
    return moved & {pf.file_info.path for pf in run.parsed_files}


def load_actionable_stale_targets(run: UpdateRun, opts: UpdateOptions) -> int:
    """Set ``run.stale_*`` to the stale pages this run heals; return how many it leaves stale.

    Pages this mode cannot regenerate stay marked stale but must not wake the
    pipeline, or every no-op update re-indexes the whole repo for nothing.
    """
    from repowise.core.persistence import load_stale_update_targets

    from .catch_up import UNCAPPED_CASCADE

    paths, page_ids = load_stale_update_targets(run.repo_path)
    if opts.cascade_budget != UNCAPPED_CASCADE:
        # A model-free onboarding page renders from every file's history: the
        # catch-up of `update --full` pays for that, not every commit's update.
        page_ids = {pid for pid in page_ids if not pid.startswith("onboarding:")}
    if not (paths or page_ids) or can_regenerate_pages(run, opts):
        run.stale_db_paths, run.stale_deterministic_ids = paths, page_ids
        return 0
    # A page whose file is gone is index work: the deletion path prunes it in any mode.
    absent = [path for path in paths if not (run.repo_path / path).exists()]
    run.stale_db_paths, run.stale_deterministic_ids = absent, set()
    return len(paths) - len(absent) + len(page_ids)


async def defer_renderer_pages(run: UpdateRun) -> None:
    """A docs-only renderer change needs no graph rebuild to mark its pages."""
    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_repository_by_path,
        get_session,
    )
    from repowise.core.pipeline.persist.tombstones import mark_deferred_pages

    engine = create_engine(get_db_url_for_repo(run.repo_path))
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(run.repo_path))
            if repo is not None:
                await mark_deferred_pages(
                    session, repo.id, scope="template", repo_path=run.repo_path
                )
    finally:
        await engine.dispose()


def structure_ids_to_render(run: UpdateRun, prior_pages: Mapping[str, Any] | None) -> set[str]:
    """The whole-repo structure pages a rendering update renders by id.

    The stale ones, plus the selected API-contract and infra pages that the
    store (*prior_pages*) lacks or whose file or routes changed, plus the selected flow
    pages, and How It Works that lists them, where the
    store has no visible row. The flow term lives here, not in the shared
    selector: a flow page calls the model unless the template renderer writes
    it, and the server sync renders the shared ids with a model.
    """
    from repowise.core.generation.selection.selector import structure_ids_for_incremental_run

    rendered = run.affected.regenerate if run.affected is not None else []
    return (
        set(run.stale_deterministic_ids)
        | structure_ids_for_incremental_run(
            run.parsed_files or [], prior_pages or {}, rendered, run.graph_builder
        )
        | _unwritten_flow_ids(run)
    )


def _how_it_works_id() -> str:
    from repowise.core.generation.models import compute_page_id
    from repowise.core.generation.onboarding import SLOT_HOW_IT_WORKS, target_path

    return compute_page_id("onboarding", target_path(SLOT_HOW_IT_WORKS))


def _unwritten_flow_ids(run: UpdateRun) -> set[str]:
    """The selected flow pages, and the page that lists them, without a visible row.

    Read from the store here, not taken from the caller's page map: that map is
    empty after a failed read and, on a model wiki, leaves out the pages whose
    model call failed, and rendering either kind would put template text over a
    page a model wrote or over the failure marker ``doctor`` reads. A store
    that cannot be read therefore adds no page.
    """
    from repowise.cli.helpers import load_config, run_async
    from repowise.core.generation.flow_pages import selected_flow_page_ids

    selected = selected_flow_page_ids(run.graph_builder, run.parsed_files or [])
    if not selected:
        return set()
    if flag(load_config(run.repo_path).get("enable_onboarding"), True):
        selected = selected | {_how_it_works_id()}
    try:
        written = run_async(_visible_flow_page_ids(run.repo_path))
    except Exception as exc:
        run.degraded.append(f"New flow pages: {exc}")
        return set()
    return set() if written is None else selected - written


async def _visible_flow_page_ids(repo_path: object) -> set[str] | None:
    """Ids of the flow pages and How It Works a reader can open.

    ``None`` for an unregistered repository.

    A tombstone is left out: it hides the page of an entry a full generation
    dropped, and an entry selected again needs a page before the row expires.
    """
    from sqlalchemy import or_, select

    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import get_repository_by_path
    from repowise.core.persistence.models import Page

    engine = create_engine(get_db_url_for_repo(repo_path))
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            if repo is None:
                return None
            rows = await session.execute(
                select(Page.id).where(
                    Page.repository_id == repo.id,
                    or_(Page.page_type == "flow_page", Page.id == _how_it_works_id()),
                    # shortcut: a model-written tombstone is re-rendered, restore to reuse its prose
                    Page.freshness_status != "tombstone",
                )
            )
            return set(rows.scalars())
    finally:
        await engine.dispose()


def stale_flow_pages(
    run: UpdateRun, file_diffs: list | None = None, *, dry_run: bool = False
) -> int:
    """Decay the flow pages a changed file is part of, before or after the change.

    A walkthrough cites its steps by line, so any edit to a step's file can move
    what it points at. The stored page's own ``file_paths`` decide first: a page
    whose entry was renamed away still names the files it was written from.
    This commit's selection adds the pages that now walk into a changed file,
    such as a second implementation of an interface a step calls. A page still
    in its keyless rendering is re-rendered in this run from the full graph,
    which costs nothing; one a model wrote is only marked stale, and rewriting
    it is ``repowise generate --stale``, the same opt-in every model-written
    page takes. How It Works lists the same operations and takes the same two
    paths. A dry run plans the same pages and marks none. Returns how many were touched.
    """
    file_diffs = run.file_diffs if file_diffs is None else file_diffs
    changed = {fd.path for fd in file_diffs} | {
        fd.old_path for fd in file_diffs if getattr(fd, "old_path", None)
    }
    if not changed:
        return 0
    from repowise.cli.helpers import run_async

    try:
        touched, stubs = run_async(_decay_flow_pages(run, changed, dry_run=dry_run))
    except Exception as exc:
        run.degraded.append(f"Flow page staleness: {exc}")
        return 0
    run.stale_deterministic_ids = set(run.stale_deterministic_ids) | stubs
    return touched


def stale_pages_naming_gone_files(run: UpdateRun, file_diffs: list, opts: UpdateOptions) -> None:
    """Mark the pages that still name a file this change deleted or renamed away.

    The cascade follows the graph as it is now, where the old path has no edges, so
    it misses the pages that list it as an import or a user. A file's own page, which
    no model writes, is rendered in this run when it can write pages; the others wait
    for ``--full``.
    """
    from pathlib import PurePosixPath

    from repowise.cli.helpers import run_async
    from repowise.core.pipeline.persist import tombstone_candidates

    # A root file without an extension, such as ``run``, reads like any other word.
    gone = {
        path
        for path, _ in tombstone_candidates(file_diffs)
        if "/" in path or PurePosixPath(path).suffix
    }
    if not gone:
        return
    try:
        paths = run_async(_mark_pages_naming(run, gone, dry_run=opts.dry_run))
    except Exception as exc:
        run.degraded.append(f"Pages naming a removed file: {exc}")
        return
    if can_regenerate_pages(run, opts):
        run.stale_db_paths = list(dict.fromkeys([*run.stale_db_paths, *paths]))


async def _mark_pages_naming(run: UpdateRun, gone: set[str], *, dry_run: bool) -> list[str]:
    """Mark the live pages whose text names a path of *gone*; the files whose own page does."""
    import re

    from sqlalchemy import select

    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import get_repository_by_path
    from repowise.core.persistence.models import Page
    from repowise.core.pipeline.persist import mark_page_ids_stale

    def names_gone(text: str) -> bool:
        # Pages write a path as a code span, whole or as ``path::symbol``.
        spans = re.findall(r"`([^`\n]+)`", text)
        return any(span.partition(":")[0] in gone for span in spans)

    engine = create_engine(get_db_url_for_repo(run.repo_path))
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(run.repo_path))
            if repo is None:
                return []
            rows = await session.stream(
                select(Page.id, Page.page_type, Page.target_path, Page.content)
                .where(
                    Page.repository_id == repo.id,
                    Page.freshness_status != "tombstone",
                    # The text of a document in the repository, which may name what it likes.
                    Page.page_type != "document_section",
                )
                .execution_options(yield_per=500)
            )
            naming = [
                (page_id, page_type, target)
                async for page_id, page_type, target, text in rows
                if target not in gone and names_gone(text or "")
            ]
            if not dry_run:
                await mark_page_ids_stale(session, repo.id, [page_id for page_id, *_ in naming])
            return [target for _, page_type, target in naming if page_type == "file_page"]
    finally:
        await engine.dispose()


def stale_front_pages(run: UpdateRun, file_diffs: list | None = None) -> None:
    """Mark the overview and Getting Started stale when a file they quote or count changed.

    So does a change of the entry points they list. Only their keyless
    rendering: a model-written one waits for its next generation. Not rendered
    here, unlike the flow pages: the overview's map reads the whole repository
    again, too much for every commit. ``repowise update --full`` renders both.

    shortcut: what the overview derives from code inside existing files (lines,
    churn, import cycles, cluster sizes, the map, which entry point comes first)
    marks nothing. Few commits move more than the lines and churn; a stored
    digest of the rest would catch those.
    """
    from repowise.cli.helpers import run_async
    from repowise.core.generation.onboarding.docs import is_readme, is_source_doc
    from repowise.core.generation.onboarding.stated_commands import may_state_commands
    from repowise.core.ingestion.external_systems import affects_packages

    file_diffs = run.file_diffs if file_diffs is None else file_diffs
    paths = {p for fd in file_diffs for p in (fd.path, fd.old_path) if p}
    packages = any(map(affects_packages, paths))
    counts = any(fd.status != "modified" for fd in file_diffs)
    overview = packages or counts or any(map(is_readme, paths))
    started = packages or any(is_source_doc(p) or may_state_commands(p) for p in paths)
    try:
        run_async(_mark_front_pages(run, overview=overview, started=started))
    except Exception as exc:
        run.degraded.append(f"Front page staleness: {exc}")


async def _mark_front_pages(run: UpdateRun, *, overview: bool, started: bool) -> None:
    from sqlalchemy import or_, select

    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.generation.entry_points import (
        orientation_entry_points,
        orientation_entry_points_view,
        overview_names,
    )
    from repowise.core.generation.models import STUB_FALLBACK_ERROR, compute_page_id
    from repowise.core.generation.onboarding import SLOT_GETTING_STARTED, target_path
    from repowise.core.generation.onboarding.subkinds.getting_started import (
        MAX_ENTRY_POINTS,
        listed_entry_points,
    )
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import get_repository_by_path
    from repowise.core.persistence.models import Page
    from repowise.core.pipeline.persist import mark_page_ids_stale

    started_id = compute_page_id("onboarding", target_path(SLOT_GETTING_STARTED))
    entries = orientation_entry_points(run.repo_structure)
    shown = orientation_entry_points_view(entries)
    engine = create_engine(get_db_url_for_repo(run.repo_path))
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(run.repo_path))
            if repo is None:
                return
            found = await session.execute(
                select(Page.id, Page.content).where(
                    Page.repository_id == repo.id,
                    or_(Page.page_type == "repo_overview", Page.id == started_id),
                    Page.provider_name == "template",
                    # A stub over a failed model call is for the model to retry.
                    ~Page.metadata_json.contains(STUB_FALLBACK_ERROR),
                    Page.freshness_status != "tombstone",
                )
            )
            # Each page is held against its own list, so one rendered alone stays fresh.
            stale = {
                page_id
                for page_id, text in found
                if (
                    started or listed_entry_points(text) != entries[:MAX_ENTRY_POINTS]
                    if page_id == started_id
                    else overview or not overview_names(text, shown)
                )
            }
            await mark_page_ids_stale(session, repo.id, stale)
    finally:
        await engine.dispose()


def _graph_operations(
    run: UpdateRun, changed: set[str], kept: dict[str, str], how_it_works: dict
) -> tuple[set[str], dict[str, str], str]:
    """What the graph selects now: the flow pages that walk into *changed*, the title of
    every flow page, and what How It Works says of them.

    *kept* are the titles of the pages this update does not write, *how_it_works*
    the stored metadata of that page.
    """
    from repowise.core.entries.collect import entries_of_run
    from repowise.core.generation.flow_pages import flow_pages_of_files, plans_for_index
    from repowise.core.generation.flow_titles import changed_route_pages, titled
    from repowise.core.generation.onboarding.starts import run_starts
    from repowise.core.generation.onboarding.subkinds.how_it_works import (
        walkthrough_digest,
        walkthroughs,
    )

    plans = plans_for_index(run.graph_builder, run.parsed_files or [])
    called = titled(plans, kept)
    rows = walkthroughs(called, run.graph_builder.graph())
    starts = run_starts(run.graph_builder, run.parsed_files or [], how_it_works, called)
    pages_of = flow_pages_of_files(plans)
    reached = {page_id for path in changed for page_id in pages_of.get(path, ())}
    if kept and any(path.endswith(".py") for path in changed):
        listed = entries_of_run(run.graph_builder, run.parsed_files or [])
        if listed is not None:
            reached.update(changed_route_pages(listed.entries, kept))
    titles = {plan.page_id: plan.title for plan in plans}
    return reached, titles, walkthrough_digest(rows, starts)


def _tells_other_operations(
    page_id: str, title: str, provider: str, metadata: dict, titles: dict[str, str], digest: str
) -> bool:
    """Whether a page tells of the graph's operations under another name or in another way.

    A flow page is titled among the others, so a new operation can rename one
    whose files did not change. Its free rendering follows; the title of a page
    a model wrote waits for its next generation. How It Works from before the
    digest was kept cannot say, and only its free rendering is redone once.
    """
    from repowise.core.generation.onboarding.subkinds.how_it_works import WALKTHROUGH_DIGEST_KEY

    keyless = provider == "template"
    if page_id.startswith("flow_page:"):
        return keyless and titles.get(page_id, title) != title
    stored = metadata.get(WALKTHROUGH_DIGEST_KEY)
    return keyless if stored is None else stored != digest


async def _decay_flow_pages(
    run: UpdateRun, changed: set[str], *, dry_run: bool
) -> tuple[int, set[str]]:
    """Mark the pages telling operations that walk through *changed* stale.

    Returns how many, and the ids of the keyless ones.
    """
    import json

    from sqlalchemy import or_, select

    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import get_repository_by_path
    from repowise.core.persistence.models import Page
    from repowise.core.pipeline.persist import mark_page_ids_stale

    engine = create_engine(get_db_url_for_repo(run.repo_path))
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(run.repo_path))
            if repo is None:
                return 0, set()
            found = await session.execute(
                select(Page.id, Page.title, Page.provider_name, Page.metadata_json).where(
                    Page.repository_id == repo.id,
                    or_(Page.page_type == "flow_page", Page.id == _how_it_works_id()),
                    # Nothing links to a hidden page, so its old title counts for nothing.
                    Page.freshness_status != "tombstone",
                )
            )
            rows = [(*row, json.loads(meta or "{}")) for *row, meta in found]
            if not rows:
                return 0, set()
            touched = {
                (page_id, provider)
                for page_id, _, provider, meta in rows
                if changed.intersection(meta.get("file_paths") or ())
            }
            try:
                reached, titles, digest = _graph_operations(
                    run,
                    changed,
                    {pid: title for pid, title, provider, _ in rows if provider != "template"},
                    next((meta for pid, *_, meta in rows if pid == _how_it_works_id()), {}),
                )
            except Exception as exc:  # the files of the stored pages still count
                run.degraded.append(f"Flow page selection: {exc}")
            else:
                touched |= {
                    (page_id, provider)
                    for page_id, title, provider, meta in rows
                    if page_id in reached
                    or _tells_other_operations(page_id, title, provider, meta, titles, digest)
                }
            if not dry_run:
                await mark_page_ids_stale(session, repo.id, {page_id for page_id, _ in touched})
            return len(touched), {pid for pid, provider in touched if provider == "template"}
    finally:
        await engine.dispose()
