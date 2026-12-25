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
    touch_update_pending,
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
    from repowise.core.update_lock import (
        read_update_lock,
        read_workspace_update_lock,
        release_own_update_lock,
    )
    from repowise.core.workspace.config import find_workspace_root

    root = find_workspace_root(start)
    repos = _locked_repos(start, root)
    # An update keeps its lock until the process exits. Freed before a marker is
    # read, so a commit made after that runs its own update. An older lock turned
    # this run away: it is not this run's to free, even in the same process.
    for path in repos:
        lock = read_update_lock(path)
        if lock is not None and (lock.get("started_at") or 0) >= since:
            release_own_update_lock(path)
    if root is not None and read_workspace_update_lock(root) is not None:
        # The update holding it now looks for them when it ends, but only for ones
        # written since it began: touched, this run's count as that.
        for path in repos:
            if update_pending_since(path, since):
                touch_update_pending(path)
        if read_workspace_update_lock(root) is not None:
            return  # else it may have looked before they were touched
    for path in repos:
        if read_update_lock(path) is not None:
            continue
        # An older marker is no commit this run turned away: its repo may not be
        # the one asked for, and an update of it can cost model calls.
        if not update_pending_since(path, since):
            continue
        head = pending_commit_ahead(path, load_state(path).get("last_sync_commit"))
        if head is not None:
            yield path, head


def member_alias(target: Any, path: Path) -> str | None:
    """The name *path* has in the workspace *target* updates, if it updates one."""
    if not target.is_workspace:
        return None
    for entry in target.ws_config.repos:
        if (target.ws_root / entry.path).resolve() == path:
            return entry.alias
    return None


def _locked_repos(start: Path, root: Path | None) -> list[Path]:
    """*start*, and in the workspace at *root* every member: they share its lock."""
    from repowise.core.workspace.config import WorkspaceConfig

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
    return target.repo_filter in (None, member_alias(target, path))
