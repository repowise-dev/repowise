"""/api/repos/{repo_id}/actions: the response shape and the state round trip."""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import GitMetadata, SecurityFinding
from repowise.core.workspace.config import RepoEntry, WorkspaceConfig
from repowise.server.routers import actions, workspace
from repowise.server.schemas.actions import ActionsResponse
from tests.unit.server.conftest import create_test_repo


@pytest.fixture
async def actions_client(app, client: AsyncClient) -> AsyncClient:
    app.include_router(actions.router)
    return client


async def _seed_secret(session_factory, repo_id: str) -> None:
    async with get_session(session_factory) as session:
        session.add(
            SecurityFinding(
                repository_id=repo_id,
                file_path="src/settings.py",
                kind="stripe_key",
                severity="high",
                snippet='TOKEN = "sk_live_123"',
                line_number=4,
                commit_sha="",
            )
        )


@pytest.mark.anyio
async def test_get_returns_the_actions_shape(actions_client: AsyncClient, session_factory) -> None:
    repo = await create_test_repo(actions_client)
    await _seed_secret(session_factory, repo["id"])

    resp = await actions_client.get(f"/api/repos/{repo['id']}/actions")
    assert resp.status_code == 200
    body = ActionsResponse.model_validate(resp.json())
    assert set(body.horizons) == {"week", "quarter"}
    assert ", 1 of them now" in body.summary["quarter"]
    (secret,) = [a for a in body.horizons["quarter"].actions if a.rule == "live_secret"]
    assert secret.tier == "act_now"
    assert len(body.rules) == 25  # 13 stored rules and 12 live setup steps


@pytest.mark.anyio
async def test_put_state_hides_the_action(actions_client: AsyncClient, session_factory) -> None:
    repo = await create_test_repo(actions_client)
    await _seed_secret(session_factory, repo["id"])
    url = f"/api/repos/{repo['id']}/actions"
    secret = next(
        a
        for a in (await actions_client.get(url)).json()["horizons"]["quarter"]["actions"]
        if a["rule"] == "live_secret"
    )

    resp = await actions_client.put(
        f"{url}/{secret['id']}/state",
        json={"state": "dismissed", "fingerprint": secret["fingerprint"]},
    )
    assert resp.status_code == 200
    assert resp.json() == {"action_id": secret["id"], "state": "dismissed", "until": None}

    quarter = (await actions_client.get(url)).json()["horizons"]["quarter"]
    assert quarter["hidden"] == 1
    assert all(a["id"] != secret["id"] for a in quarter["actions"])

    snoozed = await actions_client.put(f"{url}/{secret['id']}/state", json={"state": "snoozed"})
    assert snoozed.json()["until"] is not None
    assert (await actions_client.get(url)).json()["horizons"]["quarter"]["hidden"] == 1

    cleared = await actions_client.put(f"{url}/{secret['id']}/state", json={"state": None})
    assert cleared.status_code == 200
    assert (await actions_client.get(url)).json()["horizons"]["quarter"]["hidden"] == 0


async def test_unknown_repository_is_404(actions_client: AsyncClient) -> None:
    assert (await actions_client.get("/api/repos/nope/actions")).status_code == 404
    resp = await actions_client.put(
        "/api/repos/nope/actions/act_0123456789abcdef/state", json={"state": "dismissed"}
    )
    assert resp.status_code == 404


async def test_overlong_action_id_is_rejected(actions_client: AsyncClient) -> None:
    repo = await create_test_repo(actions_client)
    resp = await actions_client.put(
        f"/api/repos/{repo['id']}/actions/{'x' * 40}/state", json={"state": "dismissed"}
    )
    assert resp.status_code == 422


@pytest.mark.anyio
async def test_prompt_is_core_rendering_of_the_listed_action(
    actions_client: AsyncClient, session_factory
) -> None:
    from repowise.core.agent_prompts import render_action

    repo = await create_test_repo(actions_client)
    await _seed_secret(session_factory, repo["id"])
    url = f"/api/repos/{repo['id']}/actions"
    secret = next(
        a
        for a in (await actions_client.get(url)).json()["horizons"]["quarter"]["actions"]
        if a["rule"] == "live_secret"
    )

    resp = await actions_client.get(f"{url}/{secret['id']}/prompt", params={"flavor": "cursor"})
    assert resp.status_code == 200
    assert resp.json() == {
        "flavor": "cursor",
        "text": render_action(secret, "cursor", repo["name"]),
    }
    assert f"## Action (`{repo['name']}`)" in resp.json()["text"]
    default = (await actions_client.get(f"{url}/{secret['id']}/prompt")).json()
    assert default["flavor"] == "generic"


@pytest.mark.anyio
async def test_prompt_rejects_bad_flavor_and_unknown_ids(actions_client: AsyncClient) -> None:
    repo = await create_test_repo(actions_client)
    url = f"/api/repos/{repo['id']}/actions/act_0123456789abcdef/prompt"
    assert (await actions_client.get(url, params={"flavor": "vim"})).status_code == 422
    assert (await actions_client.get(url)).status_code == 404
    missing_repo = "/api/repos/nope/actions/act_0123456789abcdef/prompt"
    assert (await actions_client.get(missing_repo)).status_code == 404


@pytest.mark.anyio
async def test_the_workspace_list_names_each_listed_files_owner(
    app, actions_client: AsyncClient, session_factory, monkeypatch, tmp_path
) -> None:
    repo = await create_test_repo(actions_client)
    await _seed_secret(session_factory, repo["id"])
    async with get_session(session_factory) as session:
        for path, owner in (("src/settings.py", "Ada"), ("src/other.py", "Bob")):
            session.add(
                GitMetadata(repository_id=repo["id"], file_path=path, primary_owner_name=owner)
            )
    app.include_router(workspace.router)
    app.state.workspace_config = WorkspaceConfig(repos=[RepoEntry(path="api", alias="api")])
    app.state.workspace_root = str(tmp_path)
    monkeypatch.setattr(workspace, "_member_stats", lambda *_: {"api": {"repo_id": repo["id"]}})

    [entry] = (await actions_client.get("/api/workspace/actions")).json()["repos"]
    assert entry["horizons"]["week"]["actions"][0]["target"]["path"] == "src/settings.py"
    assert entry["owners"] == {"src/settings.py": "Ada"}

    # A failed owner read costs the owners, not the steps.
    async def broken(*_args):
        raise RuntimeError("git_metadata")

    monkeypatch.setattr("repowise.core.persistence.crud.git.get_git_metadata_bulk", broken)
    [entry] = (await actions_client.get("/api/workspace/actions")).json()["repos"]
    assert entry["status"] == "available"
    assert entry["horizons"]["week"]["actions"]
    assert entry["owners"] == {}
