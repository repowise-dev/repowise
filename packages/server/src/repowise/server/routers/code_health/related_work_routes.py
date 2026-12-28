"""What every other lens holds for a set of files, for a drawer's see-also.

A thin adapter: one read per lens, scoped to the files in the body, then
``related_work`` in core groups and caps them. Fix first comes from its cached
loader, so asking costs a queue build at most once per store write.
"""

from __future__ import annotations

from typing import Any

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.dead_code.serving import serve_findings, split_listed
from repowise.core.analysis.finding_registry import GateLayer, preview_label
from repowise.core.analysis.related_work import related_work
from repowise.core.persistence import crud
from repowise.core.persistence.crud.analysis.fix_first import load_fix_first
from repowise.core.persistence.crud.analysis.performance import (
    list_performance_opportunities,
)
from repowise.server.auth import read_route
from repowise.server.deps import cross_repo_cut_inputs, get_db_session
from repowise.server.repo_paths import normalize_target_path
from repowise.server.schemas import RelatedWorkRequest, RelatedWorkResponse

from ._router import router

MAX_FILES = 200
"""Files one request may name. A drawer asks about one; a selection, a few."""

_ROWS_CEILING = 10_000
"""Ceiling on the rows any one lens read returns for the whole request.

The per-file totals need every row for the named files, so each read is
bounded here rather than per file. 200 files never come near it on a real
index; past it the totals undercount. Upgrade path: a grouped count per file.
"""


def _validated(raw: list[str]) -> list[str]:
    """Repo-relative slash paths, unique, 1..MAX_FILES; 422 on anything else.

    The shared normalizer would quietly make an absolute path relative, so
    absolute, drive-qualified and ``..`` paths are refused before it runs.
    """
    if not 1 <= len(raw) <= MAX_FILES:
        raise HTTPException(status_code=422, detail=f"file_paths must name 1 to {MAX_FILES} files")
    paths: list[str] = []
    for value in raw:
        slashed = value.strip().replace("\\", "/")
        path = normalize_target_path(slashed)
        if (
            not path
            or slashed.startswith("/")
            or slashed[1:2] == ":"
            or ".." in path.split("/")
        ):
            raise HTTPException(
                status_code=422, detail=f"not a repo-relative file path: {value!r}"
            )
        paths.append(path)
    if len(set(paths)) != len(paths):
        raise HTTPException(status_code=422, detail="file_paths must be unique")
    return paths


@router.post(
    "/api/repos/{repo_id}/health/related-work",
    response_model=RelatedWorkResponse,
    # An item states only what its lens knows; a null would claim a field.
    response_model_exclude_none=True,
)
@read_route
async def get_related_work(
    repo_id: str,
    payload: RelatedWorkRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Per file, what findings, Fix first, refactoring, performance and dead
    code each hold, capped per lens with the full count beside it."""
    paths = _validated(payload.file_paths)
    findings = await crud.get_health_findings(
        session,
        repo_id,
        file_paths=paths,
        # Performance findings are the evidence behind the performance lens's
        # opportunities; listing them as findings would show one cause twice.
        exclude_dimensions=("performance",),
        limit=_ROWS_CEILING,
    )
    # Production scope, unlike the other lenses: the link lands on the default
    # Fix-first view, which is production scope.
    queue = await load_fix_first(session, repo_id, limit=None)
    refactoring, _ = await crud.list_refactoring_opportunities(
        session, repo_id, file_paths=paths, order="rank", limit=_ROWS_CEILING
    )
    # Every execution context: the reader opened these files, so the question
    # is what was found in them, not whether they are production code.
    performance, _ = await list_performance_opportunities(
        session, repo_id, file_paths=tuple(paths), limit=_ROWS_CEILING
    )
    dead_rows = await crud.get_dead_code_findings(
        session, repo_id, file_paths=paths, limit=_ROWS_CEILING
    )
    dead_code, _need_a_look = split_listed(
        serve_findings(dead_rows, **cross_repo_cut_inputs(request, repo_id))
    )
    body = related_work(
        paths,
        findings=findings,
        fix_first=queue.items,
        refactoring=refactoring,
        performance=performance,
        dead_code=dead_code,
    ).as_dict()
    # One file's rows share its language, so a lens carries one label at most. Fix
    # first mixes layers, so it carries none.
    for entry in body["files"]:
        for lens, block in entry["lenses"].items():
            layer = _LENS_LAYER.get(lens)
            if layer is None:
                continue
            notes = (preview_label(layer, entry["file_path"], i["kind"]) for i in block["items"])
            if note := next(filter(None, notes), None):
                block["preview"] = note
    return body


_LENS_LAYER: dict[str, GateLayer] = {
    "findings": "health",
    "refactoring": "refactoring",
    "performance": "performance",
    "dead_code": "dead_code",
}


__all__ = ["get_related_work"]
