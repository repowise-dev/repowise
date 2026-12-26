"""``repowise doctor --repair``: settings, stale index, store drift, agents, Claude Code entry."""

from __future__ import annotations

import time
from pathlib import Path as _DoctorPath
from types import SimpleNamespace

from repowise.cli.helpers import console, run_async

from ._checks.context import CheckContext, StoreDrift, open_store


async def _repair_fts(engine, sf, repository_id: str, drift: StoreDrift) -> int:
    """Re-index missing pages and delete orphans; returns entries repaired."""
    from repowise.core.persistence import FullTextSearch, get_session
    from repowise.core.persistence.crud import get_pages

    fts = FullTextSearch(engine, repository_id=repository_id)
    try:
        await fts.ensure_index()
    except Exception as exc:
        # The schema upgrade is not what was asked for, and it must not take
        # the repair down with it: it once refused on a drifted store with an
        # error telling the user to run this very command (issue #1309). The
        # drift was read by repository, so the columns the repairs need exist.
        console.print(f"  [yellow]Full-text index upgrade skipped: {exc}[/yellow]")
    repaired = 0
    # Orphans first: deleting needs two columns, re-indexing writes all of them.
    if drift.orphaned_fts:
        # One transaction for the lot: per-id deletes cost a write lock each.
        await fts.delete_many(list(drift.orphaned_fts))
        repaired += len(drift.orphaned_fts)
    if drift.missing_from_fts:
        async with get_session(sf) as session:
            pages = await get_pages(session, repository_id, drift.missing_from_fts)
            # ORM rows key on ``id``, not ``page_id``, so they go to
            # index_many as tuples rather than to index_pages.
            batch = [
                (p.id, p.title, p.content, p.summary, p.target_path, p.digest)
                for p in pages
            ]
            await fts.index_many(batch)
            repaired += len(batch)
    return repaired


def _announce_embedding(drift: StoreDrift, embedder_name: str) -> bool:
    """Say what a re-embed will cost; True when doctor should leave it to reindex.

    A hosted embedder here is a charge on a command people run to diagnose,
    not to spend. It is bounded by the missing pages, not the wiki, unless the
    store is empty.
    """
    missing = drift.missing_from_vector
    reindex_instead = bool(missing) and embedder_name != "mock" and drift.vector_store_empty
    if reindex_instead:
        console.print(
            f"  [yellow]The vector store is empty: {len(missing)} "
            f"page(s) need embedding with {embedder_name}. Not starting a "
            "paid re-embed of the whole wiki from doctor; run "
            "`repowise reindex` to do it.[/yellow]"
        )
    elif missing and embedder_name != "mock":
        console.print(
            f"  [dim]Embedding {len(missing)} missing page(s) with {embedder_name}.[/dim]"
        )
    return reindex_instead


async def _embed_missing(sf, vs, repository_id: str, missing: set[str]):
    """Yield once per page embedded, so a later failure keeps the count so far."""
    from repowise.core.persistence import get_session
    from repowise.core.persistence.crud import get_pages
    from repowise.core.persistence.vector_store import embed_item

    async with get_session(sf) as session:
        for page in await get_pages(session, repository_id, missing):
            if not (page.title or "").strip():
                # A vector no search can reach by name is not a repair; leave
                # the page reported as missing.
                console.print(f"  [yellow]Skipped {page.id}: no title to index it by.[/yellow]")
                continue
            # Same recipe as generation and ``reindex``, so a repaired page is
            # comparable with its neighbours.
            item = embed_item(
                page.id,
                title=page.title,
                page_type=page.page_type or "",
                target_path=page.target_path or "",
                summary=page.summary or "",
                content=page.content or "",
                page_metadata=page.metadata_json,
                digest=page.digest or "",
            )
            if item is None:
                # Below the information floor, so its absence is correct. Said
                # out loud so it does not read as the repair having failed.
                console.print(f"  [dim]Left out {page.id}: too thin to index.[/dim]")
                continue
            await vs.embed_and_upsert(*item)
            yield page.id


async def _repair_vectors(sf, repository_id: str, repo_path: _DoctorPath) -> int:
    """Re-embed missing pages and delete orphans; returns entries repaired."""
    repaired = 0
    try:
        from repowise.cli.providers import (
            build_embedder,
            build_vector_store,
            resolve_embedder_for_repo,
        )
        from repowise.cli.providers.vector_store import recover_pending_decision_vectors
        from repowise.core.persistence.vector_store.numpy_store import (
            has_pending_decision_rekey,
            vectors_dir,
        )

        from ._checks.stores import _reconcile

        # Repair with the embedder that built this store, not a hardcoded
        # mock: writing 8-wide mock vectors into a real store rebuilds it at
        # the mock's width. build_vector_store refuses that and returns None.
        embedder_name = resolve_embedder_for_repo(repo_path)
        repowise_dir = repo_path / ".repowise"
        if has_pending_decision_rekey(vectors_dir(repo_path)):
            await recover_pending_decision_vectors(repo_path)
            repaired += 1
        # The diagnostic scan ran before we took the writer lock. An update
        # in between can make a former orphan the only valid copy of a vector.
        drift, _, error = await _reconcile(repo_path, repowise_dir)
        if error is not None:
            raise RuntimeError(error)
        reindex_instead = _announce_embedding(drift, embedder_name)
        if not drift.orphaned_vector and (reindex_instead or not drift.missing_from_vector):
            return repaired
        embedder = build_embedder(embedder_name, repo_path)
        vs = build_vector_store(_DoctorPath(repo_path), embedder)
        if vs is None:
            raise RuntimeError(
                "no embedder available that can write this store; "
                "set an embedder key and run `repowise reindex`"
            )
        try:
            if drift.missing_from_vector and not reindex_instead:
                async for _page_id in _embed_missing(
                    sf, vs, repository_id, drift.missing_from_vector
                ):
                    repaired += 1
            if drift.orphaned_vector:
                # One write for every orphan, not one per id.
                await vs.delete_many(sorted(drift.orphaned_vector))
                repaired += len(drift.orphaned_vector)
        finally:
            await vs.close()
    except Exception as exc:
        console.print(f"[yellow]Vector repair skipped: {exc}[/yellow]")
    return repaired


async def _repair_stores(ctx: CheckContext) -> int:
    from repowise.core.persistence import get_repository_by_path, get_session

    engine, sf = await open_store(ctx.repo_path)
    async with get_session(sf) as session:
        repo = await get_repository_by_path(session, str(ctx.repo_path))
    if repo is None:  # deleted since the checks found the drift
        await engine.dispose()
        return 0
    drift = ctx.drift
    repaired = 0
    if drift.missing_from_fts or drift.orphaned_fts:
        repaired += await _repair_fts(engine, sf, repo.id, drift)
    from repowise.core.persistence.database import VECTORS_DIRNAME

    from ._checks.stores import _store_present

    if (_store_present(ctx.repowise_dir / VECTORS_DIRNAME) or drift.vector_store_empty) and (
        drift.missing_from_vector or drift.orphaned_vector or drift.decision_rekey_pending
    ):
        from repowise.core.update_lock import holding_update_lock

        with holding_update_lock(ctx.repo_path) as locked:
            if locked:
                repaired += await _repair_vectors(sf, repo.id, ctx.repo_path)
            else:
                console.print(
                    "[yellow]Vector repair skipped: another update is writing this index.[/yellow]"
                )
    await engine.dispose()
    return repaired


def _update_index(ctx: CheckContext) -> bool:
    """Bring an index behind HEAD up to date, the way ``update --index-only`` does.

    ``False`` when it did not finish; the other repairs run either way.
    """
    from rich.markup import escape

    from repowise.cli.commands.update_cmd.command import UpdateOutcome, run_update
    from repowise.cli.commands.update_cmd.pending import update_pending_commits
    from repowise.core.update_lock import release_own_update_lock

    started = time.time()
    outcomes = []

    def update(path: _DoctorPath, _covered: bool = True) -> None:
        # Doctor spends nothing: pages a paid embedder would read wait.
        defer_docs = _embeds_at_a_cost(path)
        outcomes.append(
            run_update(path=str(path), no_workspace=True, index_only=True, defer_docs=defer_docs)
        )
        if defer_docs and outcomes[-1] is not UpdateOutcome.DEFERRED:
            console.print("[dim]Its wiki pages wait for the next `repowise update`.[/dim]")

    console.print("\n[bold]Updating the code index...[/bold]")
    try:
        update(ctx.repo_path)
        # A commit made meanwhile was turned away by this update's lock.
        target = SimpleNamespace(repo_path=ctx.repo_path, is_workspace=False)
        update_pending_commits(target, started, update)
    except (Exception, SystemExit) as exc:
        reason = getattr(exc, "message", None) or str(exc) or type(exc).__name__
        console.print(f"[red]The update did not finish:[/red] {escape(str(reason))}")
        return False
    finally:
        # The update holds it until the process exits; the store repair and
        # the next workspace repo need it free.
        release_own_update_lock(ctx.repo_path)
    if UpdateOutcome.DEFERRED in outcomes and _still_behind(ctx.repo_path):
        console.print(
            "[yellow]Not updated: another repowise run is writing this index, which is still "
            "behind HEAD. That run or the next `repowise update` brings it up to date.[/yellow]"
        )
        return False
    return UpdateOutcome.PRUNE_REFUSED not in outcomes


def _still_behind(repo_path: _DoctorPath) -> bool:
    """Whether the index names another commit than HEAD, read again."""
    from repowise.cli.helpers import load_state

    from ._checks.core import _index_freshness_row

    row = _index_freshness_row(repo_path, load_state(repo_path))
    return row is not None and row.level == "warn"


def _embeds_at_a_cost(repo_path: _DoctorPath) -> bool:
    """Whether an update of this repo could call a paid embedder."""
    from repowise.cli.commands.update_cmd.owed_vectors import embedder_of_run
    from repowise.cli.helpers import load_config
    from repowise.cli.providers.embedders import is_free_embedder

    cfg = load_config(repo_path)
    return not all(
        is_free_embedder(embedder_of_run(repo_path, cfg, index_only=index_only))
        for index_only in (True, False)
    )


def _reread_drift(ctx: CheckContext) -> bool:
    """The update moved the stores, so the drift the checks found no longer holds.

    ``False`` when it could not be read: the store repair then has nothing to go by.
    """
    from rich.markup import escape

    from ._checks.stores import _reconcile

    try:
        ctx.drift = run_async(_reconcile(ctx.repo_path, ctx.repowise_dir))[0]
    except Exception as exc:
        ctx.drift = StoreDrift()
        reason = escape(f"{type(exc).__name__}: {exc}")
        console.print(f"[red]Store repair skipped:[/red] {reason}")
        return False
    return True


def _report_store_repair(ctx: CheckContext, *, repo_ok: bool = True) -> None:
    has_mismatches = ctx.drift.has_mismatches()
    if has_mismatches:
        console.print("\n[bold]Repairing store mismatches...[/bold]")
        repaired_count = run_async(_repair_stores(ctx))
        console.print(f"[bold green]Repaired {repaired_count} entries.[/bold green]")
        if ctx.stale_guidance:
            console.print(f"[yellow]{ctx.stale_guidance}[/yellow]")
    elif not (
        ctx.index_behind
        or ctx.registration_wedged
        or ctx.agents_need_refresh
        or ctx.invalid_settings
        or ctx.retired_settings
        or ctx.legacy_vector_dir is not None
    ):
        if ctx.stale_guidance:
            console.print(f"[yellow]No store drift to repair. {ctx.stale_guidance}[/yellow]")
        elif repo_ok:
            console.print("[green]Nothing to repair.[/green]")
        else:
            console.print(
                "[yellow]Nothing here for --repair to fix; see the FAIL rows "
                "above and run the fix each one names.[/yellow]"
            )


def _refresh_agents(repo_path: _DoctorPath) -> None:
    from repowise.cli.commands.agents_cmd import refresh_wired_agents

    console.print("\n[bold]Refreshing agent integrations...[/bold]")
    payload = refresh_wired_agents(repo_path)
    for agent in payload["agents"]:
        for scope, write in agent["writes"].items():
            for entry in write["files"]:
                console.print(f"  {agent['id']} [{scope}]: {entry['action']} {entry['path']}")
    if not payload["changed"]:
        console.print(
            "[yellow]Nothing moved. A hook whose matcher is stale needs "
            "[bold]repowise hook rewrite install[/bold]; a damaged config file "
            "has to be fixed or removed by hand.[/yellow]"
        )


def _reregister_claude(repo_path: _DoctorPath) -> None:
    from repowise.cli.editor_integrations.claude_config import register_with_claude_code

    fixed = register_with_claude_code(repo_path)
    if fixed:
        console.print(
            f"[bold green]Re-registered the Claude Code MCP entry ({fixed}).[/bold green]"
        )
    else:
        console.print(
            "[yellow]Could not re-register the Claude Code MCP entry; "
            "run `repowise init` to redo editor setup.[/yellow]"
        )


def _reset_invalid_settings(ctx: CheckContext) -> None:
    """Put each config.yaml value repowise ignores back to its default.

    Only the file: an environment variable is the shell's to change. Each
    reset says what moved and how to set the value again.
    """
    from repowise.core.settings.writers import reset_value

    console.print("\n[bold]Resetting settings repowise could not use...[/bold]")
    for key in ctx.invalid_settings:
        try:
            reset_value(ctx.repo_path, key)
        except Exception as exc:
            console.print(f"  [yellow]{key}: not reset ({exc})[/yellow]")
            continue
        console.print(
            f"  [green]{key}[/green] is back to its default; "
            f"set it again with 'repowise config set {key} <value>'"
        )


def _remove_retired_settings(ctx: CheckContext) -> None:
    """Drop config.yaml keys repowise no longer reads; every other key is kept."""
    from repowise.core.settings.writers import write_file_value

    console.print("\n[bold]Removing settings repowise no longer reads...[/bold]")
    for key in ctx.retired_settings:
        try:
            write_file_value(ctx.repo_path, key, None)
        except Exception as exc:
            console.print(f"  [yellow]{key}: not removed ({exc})[/yellow]")
            continue
        console.print(f"  [green]{key}[/green] removed from .repowise/config.yaml")


def _remove_legacy_vector_store(legacy: _DoctorPath) -> None:
    """Delete a replaced LanceDB store. An older repowise holding it open keeps it."""
    import shutil

    try:
        shutil.rmtree(legacy)
    except OSError as exc:
        console.print(
            f"[yellow]Old vector store not removed ({exc}). Close any older repowise "
            "process using it and run `repowise doctor --repair` again.[/yellow]"
        )
        return
    console.print(f"[green]Removed the old vector store at {legacy}.[/green]")


def run_repair(ctx: CheckContext, *, repo_ok: bool = True) -> bool:
    """Invalid settings, a stale index, then store drift, agents and the Claude Code entry.

    Returns ``False`` when the update of an index behind HEAD did not finish,
    or the stores could not be compared after it.

    *repo_ok* is the repo's overall health. When it is False, the
    "nothing to do" branch points at the failing rows instead of
    reporting the repo clean.
    """
    if ctx.invalid_settings:
        _reset_invalid_settings(ctx)
    if ctx.retired_settings:
        _remove_retired_settings(ctx)
    updated = True
    if ctx.index_behind:
        # First: the update moves the stores the drift repair reconciles.
        updated = _update_index(ctx)
        updated = _reread_drift(ctx) and updated
    _report_store_repair(ctx, repo_ok=repo_ok)
    if ctx.legacy_vector_dir is not None:
        _remove_legacy_vector_store(ctx.legacy_vector_dir)
    if ctx.agents_need_refresh:
        _refresh_agents(ctx.repo_path)
    if ctx.registration_wedged:
        _reregister_claude(ctx.repo_path)
    return updated
