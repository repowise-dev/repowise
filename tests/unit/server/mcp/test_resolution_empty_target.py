"""Regression tests for empty get_context targets (issue #8896)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from repowise.server.mcp_server.tool_context.resolution import TargetQuery, resolve_target


class _DummySession:
    async def execute(self, *args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("no lookup should run for an empty target")


def _query(target: str) -> TargetQuery:
    return TargetQuery(
        session=_DummySession(),
        repository=SimpleNamespace(id="repo-1"),
        target=target,
        include=None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["", "  ", "\t\n"])
async def test_empty_target_returns_error_without_lookup(target: str) -> None:
    result = await resolve_target(_query(target))
    assert isinstance(result, dict)
    assert "error" in result
    assert "non-empty name is required" in result["error"]
    assert result["target"] == target


@pytest.mark.asyncio
async def test_empty_target_does_not_affect_other_targets(monkeypatch) -> None:
    # The guard is per-target: a real target still goes through the ladder.
    # Stub the ladder so this test does not need a database session.
    async def _fake_resolver(q: TargetQuery):
        return {"target": q.target, "type": "file"}

    monkeypatch.setattr(
        "repowise.server.mcp_server.tool_context.resolution._RESOLVERS",
        (_fake_resolver,),
    )
    result = await resolve_target(_query("src/app.py"))
    assert isinstance(result, dict)
    assert result.get("target") == "src/app.py"
    assert "non-empty name is required" not in result.get("error", "")
