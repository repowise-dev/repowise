"""What a person recorded on a file, and its coverage, follow the file's rename.

Only what a new analysis cannot rebuild moves: findings and plans a person
triaged, and measured coverage. Runs before the findings are written, so the
detectors find the moved rows under the new path and fold into them. A row the
new path already has wins, and the old one stays, unseen, where it was.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ....analysis.health.finding_identity import finding_public_id, legacy_finding_public_id
from ....analysis.health.refactoring.identity import (
    REFACTORING_MODEL_VERSION,
    refactoring_public_id,
)
from ...batches import scalars_in
from ...models import CoverageFile, DeadCodeFinding, HealthFinding, RefactoringSuggestion


async def follow_file_renames(
    session: AsyncSession, repository_id: str, renames: Mapping[str, str]
) -> int:
    """Move each old path's kept rows to its new path. Returns how many moved."""
    renames = {old: new for old, new in renames.items() if old != new}
    if not renames:
        return 0
    moved = 0
    for model, where, identity in (
        (DeadCodeFinding, DeadCodeFinding.status != "open", _dead_code_identity),
        (HealthFinding, HealthFinding.status != "open", _public_id),
        (RefactoringSuggestion, _decided_plan(), _public_id),
        (CoverageFile, None, _path),
    ):
        moved += await _move(session, repository_id, model, where, identity, renames)
    await session.flush()
    return moved


async def _move(
    session: AsyncSession,
    repository_id: str,
    model: Any,
    where: Any,
    identity: Callable[[Any], Any],
    renames: Mapping[str, str],
) -> int:
    query = select(model).where(model.repository_id == repository_id)
    if where is not None:
        query = query.where(where)
    rows = await scalars_in(session, query, model.file_path, {*renames, *renames.values()})
    taken = {identity(row) for row in rows}
    moved = 0
    for row in rows:
        new_path = renames.get(row.file_path)
        if new_path is None:
            continue
        values = _values_at(row, new_path)
        if values is None or (target := identity(_At(row, values))) in taken:
            continue
        for name, value in values.items():
            setattr(row, name, value)
        taken.add(target)
        moved += 1
    return moved


class _At:
    """A stored row read as if *values* were already written to it."""

    def __init__(self, row: Any, values: Mapping[str, Any]) -> None:
        self._row, self._values = row, values

    def __getattr__(self, name: str) -> Any:
        return self._values[name] if name in self._values else getattr(self._row, name)


def _values_at(row: Any, new_path: str) -> dict[str, Any] | None:
    """The columns that change when *row*'s file is at *new_path*; ``None`` to leave it.

    A public id is recomputed only by the rule that made it. A plan named by
    other files too (a clone, a cycle), or told apart from a twin by its order,
    keeps its row: its new id cannot be read off this row alone.
    """
    values: dict[str, Any] = {"file_path": new_path}
    if isinstance(row, HealthFinding):
        rule = next(
            (r for r in (finding_public_id, legacy_finding_public_id) if r(row) == row.public_id),
            finding_public_id,
        )
        values["public_id"] = rule(_At(row, values))
    elif isinstance(row, RefactoringSuggestion):
        new_id = refactoring_public_id(_At(row, values))
        if new_id == row.public_id or refactoring_public_id(row) != row.public_id:
            return None
        values["public_id"] = new_id
    return values


def _decided_plan() -> Any:
    """Current-model plans whose status a person gave."""
    p = RefactoringSuggestion
    return and_(
        p.model_version == REFACTORING_MODEL_VERSION,
        or_(
            p.status.in_(("acknowledged", "false_positive")),
            and_(p.status == "resolved", p.status_reason == "user"),
        ),
    )


def _dead_code_identity(row: Any) -> tuple:
    return (row.file_path, row.kind, row.symbol_name)


def _public_id(row: Any) -> str | None:
    return row.public_id


def _path(row: Any) -> str:
    return row.file_path


__all__ = ["follow_file_renames"]
