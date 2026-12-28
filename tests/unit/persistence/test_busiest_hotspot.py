"""The file the first question names: the most-committed production hotspot."""

from __future__ import annotations

from repowise.core.persistence.crud.history import busiest_hotspot
from repowise.core.persistence.models import GitMetadata, HealthFileMetric
from tests.unit.persistence.helpers import insert_repo


async def test_tests_and_quiet_files_are_passed_over(async_session) -> None:
    repo = await insert_repo(async_session)
    assert await busiest_hotspot(async_session, repo.id) is None
    for path, commits, hot in (
        ("tests/test_core.py", 90, True),
        ("gen/api.py", 80, True),
        ("src/quiet.py", 70, False),
        ("src/z.py", 40, True),
        ("src/core.py", 40, True),
    ):
        async_session.add(
            GitMetadata(
                repository_id=repo.id, file_path=path, commit_count_total=commits, is_hotspot=hot
            )
        )
    async_session.add(
        HealthFileMetric(repository_id=repo.id, file_path="gen/api.py", score=5.0, code_origin="generated")
    )
    await async_session.flush()
    assert await busiest_hotspot(async_session, repo.id) == "src/core.py"
