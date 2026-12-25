"""What runs, what it talks to, and where that was read: the run view of a workspace or a repo.

Both read the stored ``run_view.json`` as it is on disk now, so an update that
another process ran shows without a restart.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from repowise.core.persistence.models import Repository
from repowise.server.deps import verify_api_key
from repowise.server.routers._local_git import resolve_local_repo
from repowise.server.schemas.run_view import RunViewResponse, RunViewUnavailable

router = APIRouter(prefix="/api", tags=["workspace"], dependencies=[Depends(verify_api_key)])

_Response = RunViewResponse | RunViewUnavailable


def _answer(view: dict[str, Any] | None, reason: str) -> _Response:
    if view is None:
        return RunViewUnavailable(available=False, reason=reason)
    return RunViewResponse(available=True, **view)


@dataclass(frozen=True)
class _Source:
    """Where the run view of one repository is read, and what to say when it is not there."""

    reason: str
    #: Whether the view the repository stores itself counts.
    own: bool = False
    #: The workspace root and the alias in it, when the workspace's contracts stand in.
    member: tuple[Path, str] | None = None


def _source(repo_path: Path) -> _Source:
    from repowise.core.repo_config import RepoConfigError
    from repowise.core.settings.model import Source
    from repowise.core.settings.writers import current
    from repowise.core.workspace.config import in_repo_contracts_on, workspace_member

    try:
        setting = current(repo_path, "contracts.in_repo")
    except (RepoConfigError, OSError) as exc:
        # It does not say that the setting is off, so what is stored stays.
        return _Source(str(exc), own=True)
    written = setting.source is not Source.DEFAULT
    if written and not setting.value:
        return _Source(
            "This repository has no run view, as `contracts.in_repo` is off. "
            "Set it to true and run `repowise update`."
        )
    try:
        member = workspace_member(repo_path)
    except Exception as exc:  # a broken workspace file: whether it is a member is not known
        return _Source(str(exc), own=written)
    command = "repowise update --workspace" if member else "repowise update"
    reason = setting.problem or f"This repository has no run view yet. Run `{command}`."
    return _Source(reason, own=in_repo_contracts_on(repo_path), member=member)


@router.get("/workspace/run-view", response_model=_Response, response_model_exclude_unset=True)
async def get_workspace_run_view(request: Request) -> _Response:
    """The programs of every repository, the topics and stores between them, and outside systems."""
    from repowise.core.workspace.config import WORKSPACE_DATA_DIR
    from repowise.core.workspace.run_view import load_run_view

    root = getattr(request.app.state, "workspace_root", None)
    if root is None:
        raise HTTPException(status_code=404, detail="Not running in workspace mode")
    view = await asyncio.to_thread(load_run_view, Path(root) / WORKSPACE_DATA_DIR)
    return _answer(view, "The workspace has no run view yet. Run `repowise update --workspace`.")


@router.get(
    "/repos/{repo_id}/run-view", response_model=_Response, response_model_exclude_unset=True
)
async def get_repo_run_view(repo: Repository = Depends(resolve_local_repo)) -> _Response:
    """The programs inside one repository, unless ``contracts.in_repo`` is off.

    A workspace member that stores no view of its own gets one built from what
    the workspace holds of it.
    """
    from repowise.core.workspace.run_view import load_run_view, member_run_view

    root = Path(repo.local_path)
    source = await asyncio.to_thread(_source, root)
    view = await asyncio.to_thread(load_run_view, root / ".repowise") if source.own else None
    if view is None and source.member:
        try:
            view = await member_run_view(*source.member, root)
        except Exception:  # logged where it was built
            return _answer(None, "The run view could not be built. The server log says why.")
    return _answer(view, source.reason)
