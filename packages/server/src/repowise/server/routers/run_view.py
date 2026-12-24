"""What runs, what it talks to, and where that was read: the run view of a workspace or a repo.

Both read the stored ``run_view.json`` as it is on disk now, so an update that
another process ran shows without a restart.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request

from repowise.core.persistence.models import Repository
from repowise.server.deps import verify_api_key
from repowise.server.routers._local_git import resolve_local_repo
from repowise.server.schemas.run_view import RunViewResponse, RunViewUnavailable

router = APIRouter(prefix="/api", tags=["workspace"], dependencies=[Depends(verify_api_key)])

_Response = RunViewResponse | RunViewUnavailable


async def _stored(folder: Path, reason: str) -> _Response:
    from repowise.core.workspace.run_view import load_run_view

    view = await asyncio.to_thread(load_run_view, folder)
    if view is None:
        return RunViewUnavailable(available=False, reason=reason)
    return RunViewResponse(available=True, **view)


@router.get("/workspace/run-view", response_model=_Response, response_model_exclude_unset=True)
async def get_workspace_run_view(request: Request) -> _Response:
    """The programs of every repository, the topics and stores between them, and outside systems."""
    from repowise.core.workspace.config import WORKSPACE_DATA_DIR

    root = getattr(request.app.state, "workspace_root", None)
    if root is None:
        raise HTTPException(status_code=404, detail="Not running in workspace mode")
    return await _stored(
        Path(root) / WORKSPACE_DATA_DIR,
        "The workspace has no run view yet. Run `repowise update --workspace`.",
    )


@router.get(
    "/repos/{repo_id}/run-view", response_model=_Response, response_model_exclude_unset=True
)
async def get_repo_run_view(repo: Repository = Depends(resolve_local_repo)) -> _Response:
    """The programs inside one repository. None where ``contracts.in_repo`` is off."""
    from repowise.core.workspace.config import in_repo_contracts_on

    if not await asyncio.to_thread(in_repo_contracts_on, repo.local_path):
        return RunViewUnavailable(
            available=False,
            reason="This repository keeps no run view of its own: `contracts.in_repo` is off, "
            "or it is in a workspace, whose run view covers it.",
        )
    return await _stored(
        Path(repo.local_path) / ".repowise",
        "This repository has no run view yet. Run `repowise update`.",
    )
