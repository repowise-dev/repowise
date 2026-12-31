"""A finding that quotes a file's rank says the rank of now, and stays the finding it was."""

from __future__ import annotations

import json
from types import SimpleNamespace

from sqlalchemy import delete, select, update

from repowise.core.analysis.health.models import HealthFindingData, Severity
from repowise.core.co_change import STRUCTURAL_UNEXPLAINED
from repowise.core.persistence import crud
from repowise.core.persistence.models import GitMetadata, HealthFinding
from repowise.core.pipeline.incremental.health import _moved_says, refresh_unchanged_history
from tests.unit.persistence.test_plans_follow_history import _IDLE, _seed


async def _found(session, repo, root, marker: str) -> dict[str, HealthFinding]:
    """The stored *marker* findings of the idle file after a refresh, by id."""
    await crud.recompute_git_percentiles(session, repo.id)
    await refresh_unchanged_history(session, repo.id, root, skip_paths=set())
    await session.flush()
    rows = await session.execute(
        select(HealthFinding).where(
            HealthFinding.file_path == _IDLE, HealthFinding.biomarker_type == marker
        ),
        execution_options={"populate_existing": True},
    )
    return {row.id: row for row in rows.scalars()}


def _says(rows: dict[str, HealthFinding]) -> dict[str, tuple[str, str]]:
    return {key: (row.reason, row.details_json) for key, row in rows.items()}


async def test_the_text_follows_the_rank_and_the_id_stays(async_session, tmp_path) -> None:
    others = {f"src/f{i}.py": i for i in range(9)}
    repo = await _seed(async_session, tmp_path, {_IDLE: 20, **others})

    async def said() -> dict[str, tuple[str, str]]:
        return _says(await _found(async_session, repo, tmp_path, "prior_defect"))

    first = await said()
    assert len(first) == 1
    assert await said() == first

    await async_session.execute(
        update(GitMetadata).where(GitMetadata.file_path == "src/f8.py").values(prior_defect_count=30)
    )
    second = await said()
    assert second.keys() == first.keys()
    assert all(second[key][part] != first[key][part] for key in first for part in (0, 1))
    assert await said() == second

    # A detail that no detector writes any more goes.
    (key, (_, details)), *_ = second.items()
    old = json.dumps({**json.loads(details), "gone": 1})
    await async_session.execute(
        update(HealthFinding).where(HealthFinding.id == key).values(details_json=old)
    )
    assert await said() == second


async def _couple(session, **commits: int) -> None:
    """The idle file changed 10 times with each partner, which has this many commits."""
    partners = [
        {
            "file_path": f"src/{name}.py",
            "co_change_count": 10,
            "frequency": 10,
            "focused_frequency": 10,
            "self_commits": 40,
            "partner_commits": total,
            "structural": STRUCTURAL_UNEXPLAINED,
        }
        for name, total in commits.items()
    ]
    await session.execute(
        update(GitMetadata)
        .where(GitMetadata.file_path == _IDLE)
        .values(co_change_partners_json=json.dumps(partners))
    )


async def test_another_partner_is_another_finding(async_session, tmp_path) -> None:
    repo = await _seed(async_session, tmp_path, {_IDLE: 1, "src/b.py": 0, "src/c.py": 0})
    await _couple(async_session, b=12)
    ((key, held),) = (await _found(async_session, repo, tmp_path, "hidden_coupling")).items()
    held.status = "acknowledged"
    await async_session.flush()

    await _couple(async_session, c=12)
    rows = await _found(async_session, repo, tmp_path, "hidden_coupling")
    partners = {json.loads(row.details_json)["partner"]: row for row in rows.values()}
    assert partners["src/b.py"].id == key
    assert {path: row.status for path, row in partners.items()} == {
        "src/b.py": "acknowledged",
        "src/c.py": "open",
    }


async def test_one_of_two_findings_of_a_marker_moves(async_session, tmp_path) -> None:
    repo = await _seed(async_session, tmp_path, {_IDLE: 1, "src/b.py": 0, "src/c.py": 0})
    await _couple(async_session, b=12, c=13)
    first = _says(await _found(async_session, repo, tmp_path, "hidden_coupling"))
    assert len(first) == 2

    await _couple(async_session, b=12, c=14)
    second = _says(await _found(async_session, repo, tmp_path, "hidden_coupling"))
    assert second.keys() == first.keys()
    moved = [json.loads(second[key][1]) for key in first if second[key] != first[key]]
    assert [(m["partner"], m["partner_commits"]) for m in moved] == [("src/c.py", 14)]


def _judged(rows: dict[str, HealthFinding]) -> dict[str, tuple[str, float, str]]:
    return {
        json.loads(row.details_json)["partner"]: (row.severity, row.health_impact, row.reason)
        for row in rows.values()
    }


async def test_a_severity_that_moves_among_equal_ones_is_stored(async_session, tmp_path) -> None:
    """High, high, medium to high, medium, medium: the same severities, on other findings."""
    paths = {_IDLE: 1, "src/b.py": 0, "src/c.py": 0, "src/d.py": 0}
    repo = await _seed(async_session, tmp_path, paths)
    await _couple(async_session, b=13, c=14, d=18)
    first = _judged(await _found(async_session, repo, tmp_path, "hidden_coupling"))
    assert [first[f"src/{n}.py"][0] for n in "bcd"] == ["high", "high", "medium"]

    await _couple(async_session, b=13, c=16, d=18)
    updated = _judged(await _found(async_session, repo, tmp_path, "hidden_coupling"))
    assert [updated[f"src/{n}.py"][0] for n in "bcd"] == ["high", "medium", "medium"]

    # As a store without any finding of the file judges it.
    await async_session.execute(delete(HealthFinding).where(HealthFinding.file_path == _IDLE))
    assert _judged(await _found(async_session, repo, tmp_path, "hidden_coupling")) == updated


def test_a_finding_that_stands_twice_does_not_stand_for_another() -> None:
    def coupling(partner: str) -> HealthFindingData:
        return HealthFindingData(
            biomarker_type="hidden_coupling", severity=Severity.HIGH, file_path=_IDLE,
            function_name=None, line_start=None, line_end=None, details={"partner": partner},
            health_impact=0.5, reason=partner,
        )  # fmt: skip

    b, c = coupling("src/b.py"), coupling("src/c.py")
    markers = frozenset({"hidden_coupling"})
    assert _moved_says(SimpleNamespace(findings=[b, c, c]), [b, b, c], markers) is None
    assert _moved_says(SimpleNamespace(findings=[c, b, b]), [b, b, c], markers) == []
