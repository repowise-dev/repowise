"""A finding that quotes a file's rank says the rank of now, and stays the finding it was."""

from __future__ import annotations

import json

from sqlalchemy import select, update

from repowise.core.persistence import crud
from repowise.core.persistence.models import GitMetadata, HealthFinding
from repowise.core.pipeline.incremental.health import refresh_unchanged_history
from tests.unit.persistence.test_plans_follow_history import _IDLE, _seed


async def test_the_text_follows_the_rank_and_the_id_stays(async_session, tmp_path) -> None:
    others = {f"src/f{i}.py": i for i in range(9)}
    repo = await _seed(async_session, tmp_path, {_IDLE: 20, **others})

    async def finding() -> tuple[str, str, str]:
        await crud.recompute_git_percentiles(async_session, repo.id)
        await refresh_unchanged_history(async_session, repo.id, tmp_path, skip_paths=set())
        columns = (HealthFinding.id, HealthFinding.reason, HealthFinding.details_json)
        return tuple(
            (
                await async_session.execute(
                    select(*columns).where(
                        HealthFinding.file_path == _IDLE,
                        HealthFinding.biomarker_type == "prior_defect",
                    )
                )
            ).one()
        )

    first = await finding()
    assert await finding() == first

    await async_session.execute(
        update(GitMetadata).where(GitMetadata.file_path == "src/f8.py").values(prior_defect_count=30)
    )
    row = HealthFinding.id == first[0]
    stale = {**json.loads(first[2]), "gone": 1, "symbol_line": 7}
    await async_session.execute(
        update(HealthFinding).where(row).values(details_json=json.dumps(stale))
    )
    second = await finding()
    assert second[0] == first[0]
    assert second[1] != first[1]
    details = json.loads(second[2])
    assert details.pop("symbol_line") == 7, "no refresh reads the lines, so the anchor stays"
    assert details.keys() == json.loads(first[2]).keys()
    assert details != json.loads(first[2])
