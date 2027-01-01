"""A whole re-score drops git rows of excluded files, and ranks the others without them."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from repowise.core.persistence.crud import recompute_git_percentiles
from repowise.core.persistence.models import GitMetadata
from repowise.core.pipeline.incremental.rescore import _load_git_meta
from tests.unit.persistence.helpers import insert_repo


@pytest.mark.parametrize("by", ["config", ".repowiseIgnore"])
async def test_a_hotspot_hidden_by_excluded_files_is_one_again(
    async_session, tmp_path, by
) -> None:
    repo_id = (await insert_repo(async_session)).id
    async_session.add_all(
        GitMetadata(
            repository_id=repo_id,
            file_path=path,
            commit_count_90d=commits,
            temporal_hotspot_score=float(commits),
        )
        for path, commits in {
            **{f"vendor/v{i}.py": 20 for i in range(6)},
            "src/busy.py": 10,
            **{f"src/quiet{i}.py": 0 for i in range(4)},
        }.items()
    )
    await async_session.flush()
    await recompute_git_percentiles(async_session, repo_id)
    hot = select(GitMetadata.file_path).where(GitMetadata.is_hotspot)
    assert "src/busy.py" not in set(await async_session.scalars(hot))
    async_session.expire_all()

    patterns = ["vendor/"] if by == "config" else []
    if not patterns:
        (tmp_path / by).write_text("vendor/\n", encoding="utf-8")
    git_meta, dropped = await _load_git_meta(async_session, repo_id, tmp_path, [], patterns)

    assert len(dropped) == 6
    assert [path for path, row in git_meta.items() if row["is_hotspot"]] == ["src/busy.py"]
    assert set(await async_session.scalars(hot)) == {"src/busy.py"}
