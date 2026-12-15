"""The work queue and its plane share one build per state of the findings.

Both routes rank every finding of the repository; the Findings tab asks for
the two together, so they read once. A change that moves no index stamp (a
status change, a bulk judgement, an exclude rule) still shows at once.
"""

from __future__ import annotations

import asyncio

import yaml
from sqlalchemy import delete, select, update

from repowise.core.persistence.models import HealthFinding
from repowise.server.routers.code_health import refactoring_routes

from .test_health_work_queue_controls import _finding, _metric, _queue, _repo


def _count_builds(monkeypatch) -> list[int]:
    calls: list[int] = []
    real = refactoring_routes._build_targets

    async def counted(*args, **kwargs):
        calls.append(1)
        return await real(*args, **kwargs)

    monkeypatch.setattr(refactoring_routes, "_build_targets", counted)
    return calls


async def _seed(client, session, tmp_path) -> str:
    return await _repo(
        client,
        session,
        tmp_path,
        [_metric("a.py", 4.0), _metric("b.py", 5.0)],
        [_finding("a.py", impact=3.0), _finding("b.py", impact=1.0)],
    )


async def test_the_queue_and_the_plane_build_once(client, session, tmp_path, monkeypatch) -> None:
    repo_id = await _seed(client, session, tmp_path)
    builds = _count_builds(monkeypatch)

    queue, plane = await asyncio.gather(
        _queue(client, repo_id),
        client.get(f"/api/repos/{repo_id}/health/impact-effort"),
    )

    assert queue["total"] == plane.json()["total"] == 2
    assert len(builds) == 1
    # Paging sorts a copy: the next ask reads the same rows in the same order.
    assert await _queue(client, repo_id, "sort=score") == await _queue(
        client, repo_id, "sort=score"
    )
    assert len(builds) == 1


async def test_a_status_change_shows_at_once(client, session, tmp_path) -> None:
    repo_id = await _seed(client, session, tmp_path)
    assert (await _queue(client, repo_id))["total"] == 2

    finding = (
        await session.execute(select(HealthFinding).where(HealthFinding.file_path == "b.py"))
    ).scalar_one()
    response = await client.patch(
        f"/api/repos/{repo_id}/health/findings/{finding.id}", json={"status": "false_positive"}
    )
    assert response.status_code == 200, response.text

    assert [t["file_path"] for t in (await _queue(client, repo_id))["targets"]] == ["a.py"]


async def test_a_bulk_update_by_key_moves_the_state(client, session, tmp_path) -> None:
    """The judgement writers update rows by primary key in bulk; ``onupdate``
    still sets ``updated_at``, so the next read rebuilds."""
    repo_id = await _seed(client, session, tmp_path)
    before = (await _queue(client, repo_id))["targets"]

    ids = (await session.execute(select(HealthFinding.id))).scalars().all()
    await session.execute(update(HealthFinding), [{"id": i, "health_impact": 0.5} for i in ids])
    await session.commit()

    after = (await _queue(client, repo_id))["targets"]
    assert [t["total_impact"] for t in before] == [3.0, 1.0]
    assert [t["total_impact"] for t in after] == [0.5, 0.5]


async def test_an_exclude_rule_shows_at_once(client, session, tmp_path) -> None:
    repo_id = await _seed(client, session, tmp_path)
    assert (await _queue(client, repo_id))["total"] == 2

    repo = (await client.get(f"/api/repos/{repo_id}")).json()
    config = tmp_path.joinpath(repo["local_path"], ".repowise", "config.yaml")
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(yaml.safe_dump({"exclude_patterns": ["b.py"]}), encoding="utf-8")

    assert [t["file_path"] for t in (await _queue(client, repo_id))["targets"]] == ["a.py"]


async def test_a_deleted_finding_shows_at_once(client, session, tmp_path) -> None:
    repo_id = await _seed(client, session, tmp_path)
    assert (await _queue(client, repo_id))["total"] == 2

    await session.execute(delete(HealthFinding).where(HealthFinding.file_path == "b.py"))
    await session.commit()

    assert [t["file_path"] for t in (await _queue(client, repo_id))["targets"]] == ["a.py"]


async def test_a_hotspot_filter_reads_live(client, session, tmp_path, monkeypatch) -> None:
    """Git metadata decides it, and no part of the key follows git metadata."""
    repo_id = await _seed(client, session, tmp_path)
    builds = _count_builds(monkeypatch)

    await _queue(client, repo_id, "only_hotspots=true")
    await _queue(client, repo_id, "only_hotspots=true")

    assert len(builds) == 2


async def test_a_build_that_saw_a_write_is_not_kept(client, session, tmp_path, monkeypatch) -> None:
    """A triage landing while the targets are built: that answer serves its own
    request and the next one builds again."""
    repo_id = await _seed(client, session, tmp_path)
    real = refactoring_routes._build_targets
    builds: list[int] = []

    async def racing(s, rid, q, history):
        built = await real(s, rid, q, history)
        if not builds:
            await s.execute(
                update(HealthFinding)
                .where(HealthFinding.file_path == "b.py")
                .values(status="false_positive")
            )
        builds.append(1)
        return built

    monkeypatch.setattr(refactoring_routes, "_build_targets", racing)
    assert (await _queue(client, repo_id))["total"] == 2
    assert (await _queue(client, repo_id))["total"] == 1
    assert len(builds) == 2


async def test_two_triages_inside_one_second_both_show(client, session, tmp_path) -> None:
    """A status change between two closed states moves neither count; the
    sub-second sum of the rows' times still moves the key."""
    repo_id = await _seed(client, session, tmp_path)
    await session.execute(
        update(HealthFinding).where(HealthFinding.file_path == "b.py").values(status="acknowledged")
    )
    await session.commit()
    assert [
        t["file_path"] for t in (await _queue(client, repo_id, "status=acknowledged"))["targets"]
    ] == ["b.py"]

    await session.execute(
        update(HealthFinding).where(HealthFinding.file_path == "b.py").values(status="resolved")
    )
    await session.commit()
    assert (await _queue(client, repo_id, "status=acknowledged"))["targets"] == []
