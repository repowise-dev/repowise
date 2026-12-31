"""Rebuild an index whose commit git no longer has, without a model or an embedder.

A rebase, a force push or a shallow clone can drop the commit an index names.
No commit range then says what changed, so the update reads every file again,
as it does after a config change that touches the whole index. Pages a model
wrote are kept: the stored source hash of each file page says which files
really changed, and only pages that depend on those are marked stale.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from repowise.cli.helpers import console, run_async
from repowise.core.docs_mode import resolve_docs_mode
from repowise.core.ingestion.change_detector import FileDiff

from .options import UpdateOptions, UpdateRun, own_diffs

if TYPE_CHECKING:
    from collections.abc import Iterable


def commit_lost(repo_path: Path, commit: object) -> bool:
    """Whether git answers that *commit* is not in this repository; never fetches."""
    from repowise.core.git_refs import commit_exists

    return isinstance(commit, str) and bool(commit) and commit_exists(str(repo_path), commit) is False


def member_lost(repo_path: Path, state: dict, head: str | None, *, docs: bool) -> bool:
    """Whether a workspace repo's index, or with *docs* its wiki, names a commit git lost."""
    commits = {state.get("last_sync_commit"), state.get("last_docs_commit") if docs else None}
    return bool(head) and any(commit_lost(repo_path, commit) for commit in commits - {head, None})


def start_rebuild(run: UpdateRun) -> None:
    """Turn *run* into the index-only rebuild and say why."""
    lost = str(run.state["last_sync_commit"])
    run.index_lost = run.index_only = True
    run.base_ref = None
    # The rebuild covers whatever an earlier update did not save.
    run.state.pop("pending_repair", None)
    console.print(
        f"[yellow]This index was built at commit {lost[:8]}, which is no longer in the git "
        "history (a rebase, a force push or a shallow clone drops commits). "
        f"{'It has to be rebuilt' if run.dry_run else 'Rebuilding the index'} from the current files, "
        "with no model or embedding calls.[/yellow]"
    )


def rebuild_everything(opts: UpdateOptions, run: UpdateRun) -> UpdateOptions:
    """Mark every part of the index as due. Call after the config is classified."""
    owed_generation = run.config.generation_changed
    # Rendering a wiki built from code is free. A model's pages, and pages whose
    # config change asks for new vectors, wait for the next update.
    defer = (
        opts.defer_docs
        or owed_generation
        or opts.docs_flag is True
        or resolve_docs_mode(run.state) != "deterministic"
    )
    run.defer_docs = defer
    run.config = replace(
        run.config,
        changed=True,
        traversal_changed=True,
        health_changed=True,
        generation_changed=owed_generation or not defer,
        # A failed step keeps the old commit in the state, so the next update retries.
        rebuild_required=True,
    )
    return replace(opts, index_only=True, defer_docs=defer, refresh_git=True)


def every_file(run: UpdateRun) -> list[FileDiff]:
    """A diff for each file the walk reads now, and for each stored one that is gone."""
    from repowise.core.ingestion.traverser import FileTraverser

    stored = run_async(_stored_files(run.repo_path))
    walked = {
        info.path
        for info in FileTraverser(
            run.repo_path,
            extra_exclude_patterns=run.cfg.get("exclude_patterns") or None,
            include_submodules=bool(run.state.get("include_submodules", False)),
            include_nested_repos=bool(run.state.get("include_nested_repos", False)),
        ).traverse()
    }
    return [
        *(_diff(path, "modified" if path in stored else "added") for path in sorted(walked)),
        *(_diff(path, "deleted") for path in sorted(stored - walked)),
    ]


def changed_since_written(run: UpdateRun, moved: Iterable[str]) -> list[FileDiff]:
    """What the page plan takes as changed when no commit range says it.

    *moved* are the files whose stored page was written from other content.
    """
    moved = set(moved)
    known = {fd.path for fd in own_diffs(run)}
    return [
        *(
            fd
            for fd in own_diffs(run)
            if not run.index_lost or fd.status != "modified" or fd.path in moved
        ),
        *(_diff(path, "modified") for path in sorted(moved - known)),
    ]


def _diff(path: str, status: str) -> FileDiff:
    return FileDiff(path, status, path if status == "deleted" else None, None, None, None)


async def _stored_files(repo_path: Path) -> set[str]:
    from sqlalchemy import select

    from repowise.cli.helpers import repo_index_session
    from repowise.core.persistence.crud.external_systems import indexed_file
    from repowise.core.persistence.models import GraphNode

    async with repo_index_session(repo_path, required=True) as opened:
        if opened is None:
            return set()
        session, repository_id = opened
        return set(
            await session.scalars(
                select(GraphNode.node_id).where(
                    GraphNode.repository_id == repository_id, indexed_file()
                )
            )
        )
