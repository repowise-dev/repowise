"""Incremental health keeps file classifications aligned with the current graph."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from repowise.core.persistence.crud import refresh_health_classifications, upsert_repository
from repowise.core.persistence.models import GraphNode, HealthFileMetric
from repowise.core.pipeline.incremental.health import persist_partial_health
from repowise.core.pipeline.incremental.persist_index import persist_health, persist_nodes


async def test_graph_persist_refreshes_health_without_a_report(
    async_session, tmp_path, monkeypatch
):
    repo = await upsert_repository(async_session, name="no-report", local_path=str(tmp_path))
    async_session.add(
        GraphNode(
            repository_id=repo.id,
            node_id="checks/test_pay.py",
            node_type="file",
            language="python",
            is_test=False,
        )
    )
    async_session.add(
        HealthFileMetric(
            repository_id=repo.id,
            file_path="checks/test_pay.py",
            is_test=True,
            code_origin="test",
        )
    )
    await async_session.flush()
    monkeypatch.setattr("repowise.core.pipeline.persist.persist_graph_nodes", AsyncMock())
    ctx = SimpleNamespace(
        session=async_session,
        repo_id=repo.id,
        graph_builder=object(),
        timings=None,
        partial_health_report=None,
        repo_path=tmp_path,
    )

    await persist_nodes(ctx)

    row = (
        await async_session.execute(
            select(HealthFileMetric.is_test, HealthFileMetric.code_origin).where(
                HealthFileMetric.repository_id == repo.id
            )
        )
    ).one()
    assert tuple(row) == (False, "production")


@pytest.mark.parametrize("via_update", [False, True])
@pytest.mark.parametrize("changed", [False, True])
async def test_unchanged_health_rows_follow_graph(async_session, tmp_path, via_update, changed):
    (tmp_path / "script.go").write_text("//go:build ignore\n\npackage main\n\nfunc main() {}\n")
    repo = await upsert_repository(async_session, name="classification", local_path=str(tmp_path))
    other = await upsert_repository(async_session, name="other", local_path=str(tmp_path / "other"))
    rows = [
        ("checks/test_pay.py", True, "test", False, "production"),
        ("spec/payment.py", False, "production", True, "test"),
        ("gen/client.py", True, "generated", False, "generated"),
        ("vendor/ext.py", False, "vendored", True, "vendored"),
        ("script.go", True, "test", False, "tooling"),
        ("legacy.py", None, None, True, "test"),
        ("checks/strange.py", False, "test", False, "production"),
        ("unindexed.py", True, "test", None, "test"),
    ]
    for path, old_test, origin, graph_test, _ in rows:
        async_session.add(
            HealthFileMetric(
                repository_id=repo.id,
                file_path=path,
                is_test=old_test,
                code_origin=origin,
                score=7.5,
            )
        )
        if graph_test is not None:
            async_session.add(
                GraphNode(
                    repository_id=repo.id,
                    node_id=path,
                    node_type="file",
                    language="python",
                    is_test=graph_test,
                )
            )
    async_session.add(
        HealthFileMetric(
            repository_id=other.id,
            file_path="spec/payment.py",
            is_test=False,
            code_origin="production",
        )
    )
    await async_session.flush()

    report = SimpleNamespace(
        metrics=[],
        findings=[],
        refactoring_suggestions=[],
        function_blame_rows=[],
        authoritative_paths={"unrelated.py"} if changed else set(),
        performance_authoritative_paths=set(),
    )
    if via_update:
        ctx = SimpleNamespace(
            session=async_session,
            repo_id=repo.id,
            partial_health_report=report,
            repo_path=tmp_path,
            timings=None,
            health_written=False,
            queue_owed=False,
        )
        await persist_health(ctx)
        assert ctx.health_written
    else:
        await persist_partial_health(async_session, repo.id, report, tmp_path)

    actual = dict(
        (path, (flag, origin, score))
        for path, flag, origin, score in (
            await async_session.execute(
                select(
                    HealthFileMetric.file_path,
                    HealthFileMetric.is_test,
                    HealthFileMetric.code_origin,
                    HealthFileMetric.score,
                ).where(HealthFileMetric.repository_id == repo.id)
            )
        ).all()
    )
    for path, old_test, _, graph_test, expected_origin in rows:
        assert actual[path] == (
            old_test if graph_test is None else graph_test,
            expected_origin,
            7.5,
        )
    other_row = (
        await async_session.execute(
            select(HealthFileMetric.is_test, HealthFileMetric.code_origin).where(
                HealthFileMetric.repository_id == other.id
            )
        )
    ).one()
    assert tuple(other_row) == (False, "production")
    assert await refresh_health_classifications(async_session, repo.id, repo_root=tmp_path) == 0
