"""The two risk tools surface a shallow index only when Git confirmed it."""

import pytest

from repowise.core.persistence.crud import update_repo_git_totals


@pytest.mark.asyncio
@pytest.mark.parametrize("shallow", [True, False, None])
async def test_risk_metadata_uses_the_indexed_history(pr_checkout, session, shallow):
    from repowise.server.mcp_server import get_change_risk, get_risk

    await update_repo_git_totals(session, pr_checkout, shallow=shallow)
    risk = await get_risk(["src/auth/service.py"])
    change = await get_change_risk("HEAD", baseline=0)
    for result in (risk, change):
        assert "error" not in result
        if shallow:
            assert result["_meta"]["shallow"] is True
        else:
            assert "shallow" not in result.get("_meta", {})
