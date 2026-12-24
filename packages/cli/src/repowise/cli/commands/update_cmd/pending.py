"""One more update for commits that landed while an update was running.

A commit made during an update starts its own, which finds the lock held, leaves
its HEAD in ``.update.pending`` and exits. The update that held the lock looks for
those markers when it ends and runs again, so no commit waits for the next one.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from repowise.cli.helpers import (
    console,
    load_state,
    pending_commit_ahead,
    update_pending_since,
)


def update_pending_commits(target: Any, since: float, update: Callable[[Path, bool], Any]) -> None:
    """Call *update* for each repo turned away after *since* with a newer commit, until none is left.

    *target* is what the finished run updated. *update* gets the repo and whether
    that run covered it: a workspace's repos share a lock, so an update of one also
    turns away the others. Each commit is tried once, so an update that cannot
    advance the index is not repeated for the same one.
    """
    start = target.repo_path or target.ws_root
    tried: set[tuple[Path, str]] = set()
    while waiting := [found for found in _waiting(start, since) if found not in tried]:
        for path, head in waiting:
            tried.add((path, head))
            console.print(
                f"[bold]Commit {head[:8]} is waiting in {path.name}.[/bold] Updating again."
            )
            update(path, _covered(target, path))


def _waiting(start: Path, since: float) -> Iterator[tuple[Path, str]]:
    from repowise.core.update_lock import release_own_update_lock

    for path in _locked_repos(start):
        # An update keeps its lock until the process exits. Freed before the marker
        # is read, so a commit made after that runs its own update.
        release_own_update_lock(path)
        # An older marker is no commit this run turned away: its repo may not be
        # the one asked for, and an update of it can cost model calls.
        if not update_pending_since(path, since):
            continue
        head = pending_commit_ahead(path, load_state(path).get("last_sync_commit"))
        if head is not None:
            yield path, head


def _locked_repos(start: Path) -> list[Path]:
    """*start*, and in a workspace every member: they share its lock."""
    from repowise.core.workspace.config import WorkspaceConfig, find_workspace_root

    root = find_workspace_root(start)
    if root is None:
        return [start]
    try:
        entries = WorkspaceConfig.load(root).repos
    except Exception:  # a config that does not load holds nobody up
        return [start]
    return list(dict.fromkeys([start, *((root / entry.path).resolve() for entry in entries)]))


def _covered(target: Any, path: Path) -> bool:
    if not target.is_workspace:
        return path == target.repo_path
    if target.repo_filter is None:
        return True
    entry = target.ws_config.get_repo(target.repo_filter)
    return path == (target.ws_root / entry.path).resolve()
