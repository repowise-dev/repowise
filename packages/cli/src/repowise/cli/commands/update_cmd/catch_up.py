"""``repowise update --full`` on a repo a model already documented: leave nothing stale.

A plain update caps how many dependent pages it re-renders and only marks the
pages a model wrote as stale. ``--full`` on a full index runs the same update
with no cap, renders any structural page still stale, then has the model
rewrite every stale page it wrote, through ``repowise generate --stale``'s own
planner and cost question.
"""

from __future__ import annotations

import contextlib
import sys
from pathlib import Path
from typing import Any

from repowise.cli.helpers import console, get_head_commit, load_config, load_state, run_async
from repowise.core.docs_mode import resolve_docs_mode
from repowise.core.index_scope import resolve_index_scope

from .options import UpdateOptions

#: No cascade cap: every dependent page of the change is re-rendered this run.
UNCAPPED_CASCADE = sys.maxsize


def is_full_index(repo_path: Path) -> bool:
    """A model wrote the documentation and the git history is full.

    An Index only repo (``--mode fast``) or one whose documentation was built
    from code takes the upgrade instead.
    """
    state = load_state(repo_path)
    scope = resolve_index_scope(state, load_config(repo_path))
    return resolve_docs_mode(state) == "llm" and scope["git_tier"] != "essential"


def catch_up_command(repo_path: Path) -> str:
    """``repowise update --full``, aimed at this repo's alias when it is a workspace member."""
    from repowise.core.index_scope import fast_to_full_command

    try:
        from repowise.cli.helpers import find_workspace_root
        from repowise.core.workspace import WorkspaceConfig

        from .command import _workspace_alias

        ws_root = find_workspace_root(repo_path)
        if ws_root is None:
            return fast_to_full_command()
        return fast_to_full_command(_workspace_alias(ws_root, WorkspaceConfig.load(ws_root), repo_path))
    except Exception:
        # A hint never fails the run; the bare command still works inside the repo.
        return fast_to_full_command()


def _update_pass(opts: UpdateOptions, repo_path: Path, **overrides: Any) -> Any:
    """One plain update of this repo with the options of the ``--full`` run around it."""
    from repowise.core.update_lock import release_own_update_lock

    from .command import run_update

    # A pass before this one holds the lock until the process exits.
    release_own_update_lock(repo_path)
    passed: dict[str, Any] = {
        "provider_name": opts.provider_name,
        "model": opts.model,
        "since": opts.since,
        "reasoning": opts.reasoning,
        "cascade_budget": UNCAPPED_CASCADE,
        "dry_run": opts.dry_run,
        "yes": opts.yes,
        "workspace": False,
        "no_workspace": True,
        "repo_alias": None,
        "agents_md": opts.agents_md,
        "concurrency": opts.concurrency,
        "no_cost_tracking": opts.no_cost_tracking,
        "verbose": opts.verbose,
        "progress": opts.progress,
        "skip_cross_repo_hooks": opts.skip_cross_repo_hooks,
        "include_working_tree": opts.include_working_tree,
    }
    return run_update(path=str(repo_path), **{**passed, **overrides})


def bring_commits_in(opts: UpdateOptions, repo_path: Path) -> Any:
    """Index the commits since the last sync before an upgrade reuses the stored graph.

    Returns the pass's outcome, or None when the index is at HEAD already. An
    index that never finished a sync is refused by the pass, as ``update`` does.
    """
    from repowise.core.ingestion.change_detector import ChangeDetector
    from repowise.core.pipeline.uncommitted_reads import undone_reads
    from repowise.core.update_lock import release_own_update_lock

    state, head = load_state(repo_path), get_head_commit(repo_path)
    synced = state.get("last_sync_commit") == head
    # The stored graph can hold an edit that was undone without a commit.
    if head is None or (synced and not undone_reads(state, ChangeDetector(repo_path))):
        return None
    # The run around this one owns the JSON event stream: this pass prints to stderr
    # then, and debug logs, which go to stdout, stay off.
    outcome = _update_pass(
        opts,
        repo_path,
        since=None,
        index_only=True,
        progress="rich",
        verbose=opts.verbose and opts.progress != "json",
    )
    release_own_update_lock(repo_path)
    return outcome


def catch_up(opts: UpdateOptions, repo_path: Path) -> Any:
    """Bring the commits in uncapped, refresh structural pages, rewrite stale model pages."""
    from repowise.cli.errors import reasoned_error

    from .command import UpdateOutcome

    if opts.progress == "json":
        # Ceiling: the catch-up chains whole update runs, each with its own
        # event stream; one stream for the chain needs the emitter shared.
        raise reasoned_error(
            "--progress json is not supported by --full on a full index; "
            "run it with the default progress.",
            reason="full_catch_up_json_progress",
        )
    console.print(f"[bold]repowise update --full[/bold]: bringing {repo_path} fully up to date")

    outcome = _update_pass(opts, repo_path)
    if outcome == UpdateOutcome.DEFERRED:
        return outcome

    if _stale(repo_path, model_written=True):
        from repowise.cli.commands.generate_cmd.command import run_generate

        console.print()
        # "full": the overview and other repo-wide pages are rewritten too, so
        # the run leaves none of them stale.
        written = run_generate(
            str(repo_path),
            stale=True,
            cascade="full",
            provider_name=opts.provider_name,
            model=opts.model,
            reasoning=opts.reasoning,
            concurrency=opts.concurrency,
            dry_run=opts.dry_run,
            yes=opts.yes,
        )
        if written is not None and not opts.dry_run:
            asked = written.stale_page_ids & written.plan.generate_ids
            retire_unproduced(repo_path, asked, written.generated_pages)
    # Pages the change reached only at a distance (two hops, co-change) were
    # marked stale above, not rendered; a plain pass renders them, free.
    if not opts.dry_run and _stale(repo_path, model_written=False):
        _update_pass(opts, repo_path)
    if not opts.dry_run:
        _report_remaining(repo_path)
    return outcome


def retire_unproduced(repo_path: Path, asked: set[str], pages: list[Any]) -> None:
    """Retire the pages a render was asked for and no longer yields.

    Rendering again cannot refresh them, so left alone they would stay stale for good.
    """
    gone = asked - {page.page_id for page in pages}
    if not gone:
        return
    retired = run_async(_retire(repo_path, gone))
    if retired:
        console.print(f"Retired {len(retired)} page(s) the code no longer yields.")


async def _retire(repo_path: Path, page_ids: set[str]) -> list[str]:
    """Tombstone these pages and take them out of search.

    Their vectors go at the next update's persist (the same run, from the
    update path), which drains the cleanup debt: no vector store is open here.
    The debt also retries a full-text delete that fails below.
    """
    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.persistence import (
        FullTextSearch,
        create_engine,
        create_session_factory,
        get_repository_by_path,
        get_session,
    )
    from repowise.core.pipeline.cleanup_debt import record_cleanup_debt
    from repowise.core.pipeline.persist.tombstones import retire_page_ids

    engine = create_engine(get_db_url_for_repo(repo_path))
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            if repo is None:
                return []
            retired = await retire_page_ids(session, repo.id, page_ids)
        if retired:
            for kind in ("fts", "vectors"):
                record_cleanup_debt(repo_path, kind, set(retired))
            # Search skips a retired page anyway; this only frees its fetch slot.
            with contextlib.suppress(Exception):
                await FullTextSearch(engine, repository_id=repo.id).delete_many(retired)
        return retired
    finally:
        await engine.dispose()


def _stale(repo_path: Path, *, model_written: bool) -> int:
    from repowise.cli.commands._page_freshness import stale_page_count

    return run_async(stale_page_count(repo_path, model_written=model_written)) or 0


def _report_remaining(repo_path: Path) -> None:
    from repowise.cli.commands._page_freshness import stale_page_count

    left = run_async(stale_page_count(repo_path))
    if left == 0:
        console.print("[green]Up to date: no stale pages.[/green]")
    elif left:
        console.print(
            f"[yellow]{left} page(s) are still stale.[/yellow] "
            "Run [bold]repowise doctor[/bold] to see why."
        )
