"""The ``repowise workspace`` group and its config-editing subcommands."""

from __future__ import annotations

from pathlib import Path

import click
from rich.markup import escape
from rich.table import Table

from repowise.cli._setup import configure_cli_logging
from repowise.cli.commands.status_cmd import _format_relative_time, _query_repo_counts
from repowise.cli.errors import reasoned_error
from repowise.cli.helpers import (
    console,
    get_head_commit,
    release_update_locks,
    resolve_repo_path,
    try_acquire_update_locks,
)

from ._index import _resolve_docs_flag, _run_index_for_repo
from ._shared import _require_workspace

# ---------------------------------------------------------------------------
# Command group
# ---------------------------------------------------------------------------


@click.group("workspace")
def workspace_group() -> None:
    """Manage multi-repo workspaces."""


# ---------------------------------------------------------------------------
# workspace list
# ---------------------------------------------------------------------------


def _print_with_left_out(table: Table, ws_config) -> None:
    """Print *table* with a row and a line for each member that is not worked on here."""
    for member in ws_config.left_out:
        path = escape(member.entry.path)
        row = (escape(member.entry.alias), path, "-", "-", "-", "[yellow]skipped[/yellow]")
        table.add_row(*row)
    console.print(table)
    for member in ws_config.left_out:
        console.print(member.line, style="yellow", markup=False, soft_wrap=True)


@workspace_group.command("list")
@click.argument("path", required=False, default=None)
def workspace_list(path: str | None) -> None:
    """Show all repos in the workspace with their status."""
    from repowise.cli.commands.update_cmd.workspace import index_left_ahead
    from repowise.cli.helpers import get_repowise_dir, load_state
    from repowise.core.analysis.health.rescore_due import coverage_unread
    from repowise.core.workspace import check_repo_staleness
    from repowise.core.workspace.update import sync_workspace_state_from_disk

    start = resolve_repo_path(path)
    ws_root, ws_config = _require_workspace(start)
    # A member updated on its own leaves the config behind its store.
    sync_workspace_state_from_disk(ws_root, ws_config, save_if_changed=False)

    table = Table(title=f"Workspace: {ws_root.name}")
    table.add_column("Repo", style="cyan", min_width=16)
    table.add_column("Path", style="dim")
    table.add_column("Files", justify="right")
    table.add_column("Symbols", justify="right")
    table.add_column("Indexed", style="dim")
    table.add_column("Status")

    indexed_count = 0

    for entry in ws_config.repos:
        abs_path = (ws_root / entry.path).resolve()
        repowise_dir = get_repowise_dir(abs_path)

        label = entry.alias
        if entry.alias == ws_config.default_repo:
            label += " [bold](primary)[/bold]"

        rel_path = entry.path

        if not repowise_dir.exists():
            table.add_row(label, rel_path, "-", "-", "-", "[yellow]not indexed[/yellow]")
            continue

        indexed_count += 1

        # Query file/symbol counts from DB
        file_count, symbol_count = _query_repo_counts(abs_path)

        # Indexed timestamp
        indexed_ago = _format_relative_time(entry.indexed_at)

        # Staleness check
        is_stale, head, behind = check_repo_staleness(abs_path, entry.last_commit_at_index)
        is_stale = is_stale or index_left_ahead(load_state(abs_path))

        if is_stale and behind > 0:
            status = f"[yellow]{behind} new commit(s)[/yellow]"
        elif is_stale:
            status = "[yellow]stale[/yellow]"
        elif file_count > 0:
            status = "[green]up to date[/green]"
            if head and coverage_unread(abs_path):
                status += " · coverage waits for an update"
        else:
            status = "[yellow]empty[/yellow]"

        table.add_row(
            label,
            rel_path,
            str(file_count),
            f"{symbol_count:,}",
            indexed_ago,
            status,
        )

    _print_with_left_out(table, ws_config)

    total_repos = len(ws_config.listed)
    summary = f"\n  {indexed_count}/{total_repos} repos indexed."
    if ws_config.default_repo:
        summary += f" Default: {ws_config.default_repo}"
    console.print(summary)


# ---------------------------------------------------------------------------
# workspace add
# ---------------------------------------------------------------------------


def _lock_for_add(repo_path: Path, ws_root: Path, alias: str, path: str):
    """Take the workspace lock and the added repo's lock, or refuse the add.

    One lock domain (#5341): adding indexes a repo, the same work a
    concurrent `repowise update` or workspace pass would do on it, so the
    add holds both locks for the whole add (config save, index, cross-repo
    hooks). A held lock fails fast with a retryable message instead of
    racing the other writer on the same index. A deferred add would strand
    the request, since no later pass runs it. The workspace being added to
    is guarded explicitly: the added repo may live outside it, where a
    walk-up would find none.
    """
    locks = try_acquire_update_locks(repo_path, get_head_commit(repo_path), workspace_root=ws_root)
    if locks.blocking_owner is not None:
        owner = locks.blocking_owner
        scope = "workspace" if locks.blocking_scope == "workspace" else "repo"
        raise reasoned_error(
            f"Cannot add '{alias}': another update is already running "
            f"(pid {owner.get('pid')}, holding the {scope} lock).",
            reason="update_running",
            next_step=f"wait for it to finish, then run repowise workspace add {path} again",
        )
    return locks


def _require_free_alias(ws_root: Path, ws_config, alias: str, repo_path: Path, path: str) -> None:
    """Refuse an alias the workspace lists; one that waits for its index gets that command."""
    left_out = ws_config.get_left_out(alias)
    if left_out is not None and (ws_root / left_out.entry.path).resolve() == repo_path:
        raise reasoned_error(
            f"This workspace already lists '{alias}', which has no index yet.",
            reason="alias_exists",
            next_step=f"repowise init {path}",
        )
    if left_out is not None or ws_config.get_repo(alias) is not None:
        raise reasoned_error(
            f"This workspace already has a repo with the alias '{alias}'.",
            reason="alias_exists",
            next_step=f"repowise workspace add {path} --alias <another-name>",
        )


def _index_later(ws_root: Path, repo_path: Path, alias: str, path: str) -> str:
    """The command that indexes a repo added with --no-index: an update does not
    start an index outside the workspace folder."""
    if repo_path.is_relative_to(ws_root):
        return f"repowise update --repo {alias}"
    return f"repowise init {path}"


@workspace_group.command("add")
@click.argument("path")
@click.option("--alias", default=None, help="Short name for the repo (default: directory name).")
@click.option(
    "--index/--no-index",
    "run_index",
    default=True,
    show_default=True,
    help="Run full indexing on the repo after adding it (graph, git, dead code).",
)
@click.option(
    "--docs/--no-docs",
    "run_docs",
    default=None,
    help=(
        "--docs writes the documentation with a model (the primary repo's "
        "provider, or --provider). --no-docs indexes only. Default: documentation "
        "built from code, with no model calls and no key. Ignored with --no-index."
    ),
)
@click.option(
    "--provider", "provider_name", default=None, help="LLM provider name (overrides primary's)."
)
@click.option("--model", default=None, help="Model identifier (overrides primary's).")
@click.option(
    "--concurrency", type=int, default=10, help="Max concurrent LLM calls during doc generation."
)
@click.option(
    "--save-key/--no-save-key",
    "save_key",
    default=True,
    help=(
        "Save the provider API key this run authenticated with into the added "
        "repo's .repowise/.env (gitignored). Default: on, because each workspace repo "
        "has its own .repowise/, so each needs its own key to be answerable by "
        "the MCP server. Same switch as `repowise init --no-save-key`."
    ),
)
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    default=False,
    help="Show debug logs from the pipeline.",
)
def workspace_add(
    path: str,
    alias: str | None,
    run_index: bool,
    run_docs: bool | None,
    provider_name: str | None,
    model: str | None,
    concurrency: int,
    save_key: bool,
    verbose: bool,
) -> None:
    """Add a repo to the workspace, index it and build its documentation.

    PATH is a relative or absolute path to a git repository.

    By default the repo is indexed and its documentation is built from code,
    with no model calls. Pass --docs (or --provider) to have a model write it,
    --no-docs to index only, or --no-index to only register the entry.
    """
    configure_cli_logging(verbose=verbose)

    from repowise.core.workspace.config import RepoEntry, WorkspaceConfig

    repo_path = Path(path).resolve()
    ws_root, ws_config = _require_workspace(Path.cwd())

    # Validate path exists
    if not repo_path.exists():
        raise reasoned_error(
            f"{repo_path} does not exist. Pass the path of a git repository to add.",
            reason="invalid_path",
        )

    # Validate it is a git repo
    if not (repo_path / ".git").exists():
        raise reasoned_error(
            f"{repo_path} is not a git repository (no .git in it). "
            "Pass the folder that holds the repo's .git.",
            reason="not_a_git_repository",
        )

    # Default alias to directory name
    if alias is None:
        alias = repo_path.name.lower()

    _require_free_alias(ws_root, ws_config, alias, repo_path, path)

    # Build a relative path from ws_root
    try:
        rel_path = repo_path.relative_to(ws_root).as_posix()
    except ValueError:
        # Repo is outside workspace root — store absolute path as-is
        rel_path = repo_path.as_posix()

    entry = RepoEntry(path=rel_path, alias=alias)

    locks = _lock_for_add(repo_path, ws_root, alias, path)

    try:
        # Re-read under the lock: the config loaded above may predate another
        # add or a member's sync that saved while this one waited to start.
        ws_config = WorkspaceConfig.load(ws_root)
        try:
            ws_config.add_repo(entry)
        except ValueError as exc:
            # Only a duplicate alias, which the check above has normally caught.
            raise reasoned_error(str(exc), reason="alias_exists") from exc

        ws_config.save(ws_root)
        console.print(f"[green]✓[/green] Added repo '{alias}' ({rel_path}) to workspace.")

        if not run_index:
            console.print(
                "[yellow]Skipping index[/yellow] (--no-index). "
                f"Run [bold]{escape(_index_later(ws_root, repo_path, alias, path))}[/bold] "
                "to index later."
            )
            return

        # Resolve whether docs should run.
        docs_mode, docs_skip_reason = _resolve_docs_flag(
            run_docs=run_docs, provider_name=provider_name
        )

        _run_index_for_repo(
            repo_path,
            alias,
            ws_root,
            ws_config,
            docs_mode=docs_mode,
            provider_name=provider_name,
            model=model,
            concurrency=concurrency,
            docs_skip_reason=docs_skip_reason,
            save_key=save_key,
        )
    finally:
        release_update_locks(repo_path, locks.workspace_root)


# ---------------------------------------------------------------------------
# workspace remove
# ---------------------------------------------------------------------------


def _require_alias(ws_config, alias: str) -> None:
    """Refuse an alias the workspace does not list, naming the ones it does."""
    if ws_config.get_repo(alias) is not None:
        return
    left_out = ws_config.get_left_out(alias)
    if left_out is not None:
        raise reasoned_error(left_out.line, reason="no_index")
    aliases = ws_config.repo_aliases()
    if not aliases:
        raise reasoned_error(
            "This workspace has no repos yet.",
            reason="unknown_alias",
            next_step="repowise workspace add <path>",
        )
    raise reasoned_error(
        f"No repo in this workspace has the alias '{alias}'. Its aliases: {', '.join(aliases)}.",
        reason="unknown_alias",
    )


@workspace_group.command("remove")
@click.argument("alias")
def workspace_remove(alias: str) -> None:
    """Remove a repo from the workspace config.

    The repo's .repowise/ directory is preserved; only the workspace
    entry is deleted.
    """
    ws_root, ws_config = _require_workspace(Path.cwd())

    if ws_config.get_left_out(alias) is None:
        _require_alias(ws_config, alias)

    is_default = alias == ws_config.default_repo

    removed = ws_config.remove_repo(alias)
    if removed is None:
        # Gone between the check above and the write, e.g. the file was edited.
        raise reasoned_error(
            f"No repo in this workspace has the alias '{alias}' any more.",
            reason="unknown_alias",
            next_step="repowise workspace list",
        )

    ws_config.save(ws_root)
    console.print(f"[green]✓[/green] Removed repo '{alias}' from workspace.")

    if is_default and ws_config.repos:
        new_default = ws_config.repos[0].alias
        console.print(
            f"[yellow]Note:[/yellow] '{alias}' was the default repo. "
            f"New default is '{new_default}'."
        )
    elif is_default:
        console.print("[yellow]Note:[/yellow] Workspace now has no repos and no default.")

    console.print(f"  (Indexed data at {removed.path}/.repowise/ was [bold]not[/bold] deleted.)")


# ---------------------------------------------------------------------------
# workspace scan
# ---------------------------------------------------------------------------


@workspace_group.command("scan")
@click.argument("path", required=False, default=None)
@click.option(
    "--yes",
    "-y",
    is_flag=True,
    default=False,
    help="Auto-add all discovered repos without prompting.",
)
@click.option(
    "--exclude",
    "exclude_globs",
    multiple=True,
    metavar="GLOB",
    help=(
        "Skip discovered repos whose path matches this glob, matched like "
        ".gitignore (e.g. 'test-repos/*'). A slashless name such as 'legacy' "
        "now matches at any depth (older versions skipped only the top-level "
        "one), and 'legacy/' does too; write '/legacy' for the top-level one "
        "only. Repeatable."
    ),
)
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    default=False,
    help="Show debug logs from the pipeline.",
)
def workspace_scan(
    path: str | None, yes: bool, exclude_globs: tuple[str, ...], verbose: bool
) -> None:
    """Scan the workspace root for new repos not yet in the config."""
    configure_cli_logging(verbose=verbose)

    from repowise.core.workspace.config import RepoEntry
    from repowise.core.workspace.scanner import scan_for_repos

    start = resolve_repo_path(path)
    ws_root, ws_config = _require_workspace(start)

    console.print(f"Scanning [cyan]{ws_root}[/cyan] for git repositories…")
    scan_result = scan_for_repos(ws_root)

    existing = {(ws_root / e.path).resolve().as_posix(): e.alias for e in ws_config.listed}

    new_repos = [
        r
        for r in scan_result.repos
        if r.path.as_posix() not in existing and r.alias not in existing.values()
    ]

    if exclude_globs:
        # The one engine for user-written globs (#5779): gitignore semantics,
        # as in health rules and exclude patterns. Backslashes are separators.
        from repowise.core.analysis.health.config import compile_glob

        matchers = [compile_glob(g.replace("\\", "/")) for g in exclude_globs]

        def _excluded(repo_path: Path) -> bool:
            try:
                rel = repo_path.relative_to(ws_root).as_posix()
            except ValueError:
                rel = repo_path.as_posix()
            # A repo is a directory: a trailing-slash pattern names it too.
            return any(m.match_file(rel) or m.match_file(f"{rel}/") for m in matchers)

        before = len(new_repos)
        new_repos = [r for r in new_repos if not _excluded(r.path)]
        skipped = before - len(new_repos)
        if skipped:
            console.print(f"[dim]Excluded {skipped} repo(s) by --exclude.[/dim]")

    if not new_repos:
        console.print("[green]No new repositories discovered.[/green]")
        return

    console.print(f"\nFound [bold]{len(new_repos)}[/bold] new repo(s) not in workspace:\n")
    for repo in new_repos:
        indexed_marker = " [green](indexed)[/green]" if repo.has_repowise else ""
        console.print(f"  [cyan]{repo.alias}[/cyan] — {repo.path}{indexed_marker}")

    console.print()

    # A scan of a directory full of fixtures can find a hundred repos, and
    # prompting per repo with no way out but Ctrl-C is not a choice. Ask once
    # before starting, so declining everything costs one keystroke.
    if not yes and not click.confirm(
        f"Review these {len(new_repos)} repo(s) one at a time?", default=True
    ):
        console.print(
            "\nNo repos added. Narrow the scan with [bold]--exclude 'dir/*'[/bold] "
            "or add all with [bold]--yes[/bold]."
        )
        return

    added = 0
    for repo in new_repos:
        alias = repo.alias

        # Resolve alias collisions
        base_alias = alias
        suffix = 2
        while ws_config.get_repo(alias) is not None:
            alias = f"{base_alias}-{suffix}"
            suffix += 1

        if yes:
            do_add = True
        else:
            do_add = click.confirm(f"Add '{alias}' ({repo.path.relative_to(ws_root)})?")

        if do_add:
            try:
                rel_path = repo.path.relative_to(ws_root).as_posix()
            except ValueError:
                rel_path = repo.path.as_posix()

            entry = RepoEntry(path=rel_path, alias=alias)
            ws_config.add_repo(entry)
            console.print(f"  [green]✓[/green] Added '{alias}'.")
            added += 1

    if added > 0:
        ws_config.save(ws_root)
        console.print(f"\n[green]{added} repo(s) added to workspace.[/green]")
    else:
        console.print("\nNo repos added.")


# ---------------------------------------------------------------------------
# workspace set-default
# ---------------------------------------------------------------------------


@workspace_group.command("set-default")
@click.argument("alias")
def workspace_set_default(alias: str) -> None:
    """Change the default (primary) repo in the workspace."""
    ws_root, ws_config = _require_workspace(Path.cwd())

    _require_alias(ws_config, alias)

    previous_default = ws_config.default_repo

    # Update is_primary flags on all entries
    for repo_entry in ws_config.listed:
        repo_entry.is_primary = repo_entry.alias == alias

    ws_config.default_repo = alias
    ws_config.save(ws_root)

    if previous_default and previous_default != alias:
        console.print(
            f"[green]✓[/green] Default repo changed from "
            f"'[dim]{previous_default}[/dim]' to '[bold]{alias}[/bold]'."
        )
    else:
        console.print(f"[green]✓[/green] Default repo set to '[bold]{alias}[/bold]'.")
