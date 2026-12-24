"""One more update for commits that landed while an update was running.

A commit made during an update starts its own, which finds the lock held, leaves
its HEAD in ``.update.pending`` and exits. The update that held the lock looks for
those markers when it ends and runs again, so no commit waits for the next one.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from repowise.cli.helpers import console, load_state, pending_commit_ahead


def update_pending_commits(target: Any, update: Callable[[Path, bool], Any]) -> None:
    """Call *update* for each repo with a newer commit waiting, until none has.

    *target* is what the finished run updated. *update* gets the repo and whether
    that run covered it: a workspace's repos share a lock, so an update of one also
    turns away the others. Each commit is tried once, so an update that cannot
    advance the index is not repeated for the same one.
    """
    from repowise.core.update_lock import release_own_update_lock

    start = target.repo_path or target.ws_root
    tried: set[str] = set()
    while waiting := [(p, head) for p, head in _waiting(start) if head not in tried]:
        for path, head in waiting:
            tried.add(head)
            console.print(
                f"[bold]Commit {head[:8]} landed in {path.name} during the update.[/bold] "
                "Updating again."
            )
            # An update keeps its lock until the process exits.
            release_own_update_lock(path)
            update(path, _covered(target, path))


def _waiting(start: Path) -> Iterator[tuple[Path, str]]:
    for path in _locked_repos(start):
        head = pending_commit_ahead(path, load_state(path).get("last_sync_commit"))
        if head is not None:
            yield path, head


def _locked_repos(start: Path) -> list[Path]:
    """*start*, and in a workspace every member: they share its lock."""
    from repowise.core.workspace.config import WorkspaceConfig, find_workspace_root

    root = find_workspace_root(start)
    if root is None:
        return [start]
    members = [(root / entry.path).resolve() for entry in WorkspaceConfig.load(root).repos]
    return list(dict.fromkeys([start, *members]))


def _covered(target: Any, path: Path) -> bool:
    if not target.is_workspace:
        return path == target.repo_path
    if target.repo_filter is None:
        return True
    entry = target.ws_config.get_repo(target.repo_filter)
    return path == (target.ws_root / entry.path).resolve()
