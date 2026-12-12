from __future__ import annotations

import json
from pathlib import Path

import pytest
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy import select

from repowise.core.persistence import crud
from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import Repository
from repowise.core.repo_config import load_repo_config
from repowise.server.repo_db import upsert_registry_row
from repowise.server.routers import repos as repos_module
from repowise.server.schemas import RepoSettings
from tests.unit.server.conftest import create_test_repo

STAMPS = {"security": "2026-01-01T00:00:00+00:00", "dead_code": "2026-01-02T00:00:00+00:00"}
SUBMODULES = [{"path": "vendor/lib", "url": "https://example.com/lib.git"}]
STACK = ["python"]
SERVER_OWNED = {
    "analysis_ran_at": STAMPS,
    "unindexed_submodules": SUBMODULES,
    "tech_stack": STACK,
}
FORGED_STAMPS = {"security": "2001-01-01T00:00:00+00:00", "dead_code": "2001-01-01T00:00:00+00:00"}


async def _noop_execute(job_id, app_state, session_factory_override=None):
    return None


def _config_path(local_path: str | Path) -> Path:
    return Path(local_path) / ".repowise" / "config.yaml"


async def _row_settings(session_factory, repo_id: str) -> dict:
    async with session_factory() as s:
        row = await crud.get_repository(s, repo_id)
        return json.loads(row.settings_json)


async def _set_row_settings(session_factory, repo_id: str, settings: dict) -> None:
    async with session_factory() as s:
        row = await crud.get_repository(s, repo_id)
        row.settings_json = json.dumps(settings)
        await s.commit()


async def _repo_count(session_factory) -> int:
    async with session_factory() as s:
        return len((await s.execute(select(Repository.id))).all())


def _new_checkout(tmp_path: Path) -> Path:
    repo_dir = tmp_path / "fresh"
    repo_dir.mkdir()
    (repo_dir / ".git").mkdir()
    return repo_dir


async def _create(client: AsyncClient, repo_dir: Path, *, index: bool, settings: dict | None):
    body: dict = {"name": "fresh", "local_path": str(repo_dir), "index": index}
    if settings is not None:
        body["settings"] = settings
    return await client.post("/api/repos", json=body)


@pytest.fixture
def no_job(monkeypatch) -> None:
    monkeypatch.setattr(repos_module, "execute_job", _noop_execute)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "settings",
    [
        {"a": 1},
        {"wiki_style": "caveman", "a": 1},
        {"exclude_patterns": ["dist/"], "provider": "openai"},
        {"analysis_ran_at_x": 1},
    ],
)
async def test_patch_unknown_key_is_422_and_writes_nothing(
    client: AsyncClient, session_factory, settings: dict
) -> None:
    repo = await create_test_repo(client)
    await _set_row_settings(session_factory, repo["id"], {"legacy": 1, **SERVER_OWNED})
    before = await _row_settings(session_factory, repo["id"])

    resp = await client.patch(f"/api/repos/{repo['id']}", json={"settings": settings})

    assert resp.status_code == 422
    assert await _row_settings(session_factory, repo["id"]) == before
    assert not _config_path(repo["local_path"]).exists()


@pytest.mark.asyncio
async def test_patch_unknown_key_leaves_other_fields_unchanged(client: AsyncClient) -> None:
    repo = await create_test_repo(client)

    resp = await client.patch(
        f"/api/repos/{repo['id']}", json={"name": "renamed", "settings": {"a": 1}}
    )

    assert resp.status_code == 422
    assert (await client.get(f"/api/repos/{repo['id']}")).json()["name"] == "test-repo"


@pytest.mark.asyncio
@pytest.mark.parametrize("index", [False, True])
async def test_post_unknown_key_is_422_and_writes_nothing(
    client: AsyncClient, app, session_factory, tmp_path: Path, no_job, index: bool
) -> None:
    repo_dir = _new_checkout(tmp_path)

    resp = await _create(client, repo_dir, index=index, settings={"wiki_style": "caveman", "a": 1})

    assert resp.status_code == 422
    assert await _repo_count(session_factory) == 0
    assert not (repo_dir / ".repowise").exists()
    assert not getattr(app.state, "workspace_sessions", {})


@pytest.mark.asyncio
async def test_patch_forged_stamp_on_a_row_without_stamps_stores_none(
    client: AsyncClient, session_factory
) -> None:
    repo = await create_test_repo(client)

    resp = await client.patch(
        f"/api/repos/{repo['id']}", json={"settings": {"analysis_ran_at": FORGED_STAMPS}}
    )

    assert resp.status_code == 200
    assert "analysis_ran_at" not in await _row_settings(session_factory, repo["id"])
    assert "analysis_ran_at" not in resp.json()["settings"]
    summary = (await client.get(f"/api/repos/{repo['id']}/security/summary")).json()
    assert summary["scanned_at"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [False, True])
async def test_patch_forged_stamp_keeps_the_real_stamp_and_scan_time(
    client: AsyncClient, app, session_factory, failed: bool
) -> None:
    from repowise.core.persistence.crud import stamp_analysis_failed, stamp_analysis_ran

    repo = await create_test_repo(client)
    async with get_session(app.state.session_factory) as session:
        await stamp_analysis_ran(session, repo["id"], "security")
        if failed:
            await stamp_analysis_failed(session, repo["id"], "security")
    real = (await _row_settings(session_factory, repo["id"]))["analysis_ran_at"]
    scanned = (await client.get(f"/api/repos/{repo['id']}/security/summary")).json()["scanned_at"]
    assert scanned is not None
    assert ("security_failed" in real) is failed

    resp = await client.patch(
        f"/api/repos/{repo['id']}",
        json={
            "settings": {
                "wiki_style": "caveman",
                "analysis_ran_at": {"security": "2001-01-01T00:00:00+00:00"},
            }
        },
    )

    assert resp.status_code == 200
    assert (await _row_settings(session_factory, repo["id"]))["analysis_ran_at"] == real
    after = (await client.get(f"/api/repos/{repo['id']}/security/summary")).json()["scanned_at"]
    assert after == scanned


@pytest.mark.asyncio
async def test_patch_forged_non_dict_stamp_is_ignored(client: AsyncClient, session_factory) -> None:
    repo = await create_test_repo(client)
    await _set_row_settings(session_factory, repo["id"], {"analysis_ran_at": STAMPS})

    resp = await client.patch(
        f"/api/repos/{repo['id']}", json={"settings": {"analysis_ran_at": "forged"}}
    )

    assert resp.status_code == 200
    assert (await _row_settings(session_factory, repo["id"]))["analysis_ran_at"] == STAMPS


@pytest.mark.asyncio
async def test_echoing_server_owned_keys_changes_nothing(
    client: AsyncClient, session_factory
) -> None:
    repo = await create_test_repo(client)
    await _set_row_settings(session_factory, repo["id"], {"legacy": 1, **SERVER_OWNED})
    before = await _row_settings(session_factory, repo["id"])

    resp = await client.patch(
        f"/api/repos/{repo['id']}",
        json={"settings": {"unindexed_submodules": SUBMODULES, "tech_stack": STACK}},
    )

    assert resp.status_code == 200
    assert await _row_settings(session_factory, repo["id"]) == before
    assert not _config_path(repo["local_path"]).exists()


@pytest.mark.asyncio
async def test_echoing_stale_server_owned_values_does_not_restore_them(
    client: AsyncClient, session_factory
) -> None:
    repo = await create_test_repo(client)
    await _set_row_settings(session_factory, repo["id"], {"tech_stack": ["new"]})

    resp = await client.patch(
        f"/api/repos/{repo['id']}",
        json={"settings": {"tech_stack": ["stale"], "unindexed_submodules": SUBMODULES}},
    )

    assert resp.status_code == 200
    assert await _row_settings(session_factory, repo["id"]) == {"tech_stack": ["new"]}


@pytest.mark.asyncio
async def test_web_shaped_echo_of_get_settings_with_edits_writes_config(
    client: AsyncClient, session_factory
) -> None:
    repo = await create_test_repo(client)
    await _set_row_settings(session_factory, repo["id"], {"legacy": 1, **SERVER_OWNED})
    shown = (await client.get(f"/api/repos/{repo['id']}")).json()["settings"]
    assert shown["tech_stack"] == STACK
    assert shown["unindexed_submodules"] == SUBMODULES

    echoed = {**shown, "exclude_patterns": ["dist/"], "wiki_style": "caveman"}
    echoed.pop("legacy", None)
    resp = await client.patch(f"/api/repos/{repo['id']}", json={"settings": echoed})

    assert resp.status_code == 200
    assert load_repo_config(repo["local_path"]) == {
        "exclude_patterns": ["dist/"],
        "wiki_style": "caveman",
    }
    assert await _row_settings(session_factory, repo["id"]) == {"legacy": 1, **SERVER_OWNED}


@pytest.mark.asyncio
async def test_web_echo_that_still_carries_a_legacy_key_is_422(
    client: AsyncClient, session_factory
) -> None:
    repo = await create_test_repo(client)
    await _set_row_settings(session_factory, repo["id"], {"legacy": 1})
    shown = (await client.get(f"/api/repos/{repo['id']}")).json()["settings"]

    resp = await client.patch(f"/api/repos/{repo['id']}", json={"settings": shown})

    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_patch_only_wiki_style_keeps_legacy_and_server_owned_keys(
    client: AsyncClient, session_factory
) -> None:
    repo = await create_test_repo(client)
    await _set_row_settings(session_factory, repo["id"], {"legacy": 1, **SERVER_OWNED})

    resp = await client.patch(
        f"/api/repos/{repo['id']}", json={"settings": {"wiki_style": "caveman"}}
    )

    assert resp.status_code == 200
    assert await _row_settings(session_factory, repo["id"]) == {"legacy": 1, **SERVER_OWNED}
    assert load_repo_config(repo["local_path"]) == {"wiki_style": "caveman"}


@pytest.mark.asyncio
async def test_legacy_row_with_junk_keys_still_lists_and_reads(
    client: AsyncClient, session_factory
) -> None:
    repo = await create_test_repo(client)
    junk = {"x": 1, "nested": {"deep": [1, 2]}, "analysis_ran_at": "garbage", "tech_stack": 7}
    await _set_row_settings(session_factory, repo["id"], junk)

    listed = await client.get("/api/repos")
    single = await client.get(f"/api/repos/{repo['id']}")

    assert listed.status_code == 200
    assert single.status_code == 200
    assert single.json()["settings"] == junk


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "settings",
    [
        {"wiki_style": 5},
        {"wiki_style": ["caveman"]},
        {"wiki_style": {"a": 1}},
        {"exclude_patterns": "dist/"},
        {"exclude_patterns": {"a": 1}},
        {"exclude_patterns": ["ok/", 3]},
    ],
)
async def test_malformed_allowed_values_are_400_not_422(
    client: AsyncClient, session_factory, settings: dict
) -> None:
    repo = await create_test_repo(client)

    resp = await client.patch(f"/api/repos/{repo['id']}", json={"settings": settings})

    assert resp.status_code == 400
    assert not _config_path(repo["local_path"]).exists()
    assert await _row_settings(session_factory, repo["id"]) == {}


@pytest.mark.asyncio
async def test_post_malformed_allowed_value_is_400_not_422(
    client: AsyncClient, session_factory, tmp_path: Path
) -> None:
    repo_dir = _new_checkout(tmp_path)

    resp = await _create(client, repo_dir, index=False, settings={"wiki_style": 5})

    assert resp.status_code == 400
    assert await _repo_count(session_factory) == 0


@pytest.mark.asyncio
async def test_post_index_false_with_forged_server_owned_keys_stores_none(
    client: AsyncClient, session_factory, tmp_path: Path
) -> None:
    repo_dir = _new_checkout(tmp_path)

    resp = await _create(
        client,
        repo_dir,
        index=False,
        settings={"wiki_style": "caveman", **SERVER_OWNED},
    )

    assert resp.status_code == 201
    assert await _row_settings(session_factory, resp.json()["id"]) == {}
    assert load_repo_config(repo_dir) == {"wiki_style": "caveman"}
    assert "analysis_ran_at" not in resp.json()["settings"]


@pytest.mark.asyncio
async def test_post_index_true_with_forged_server_owned_keys_stores_none(
    client: AsyncClient, app, session_factory, tmp_path: Path, no_job
) -> None:
    repo_dir = _new_checkout(tmp_path)

    resp = await _create(
        client,
        repo_dir,
        index=True,
        settings={"wiki_style": "caveman", **SERVER_OWNED},
    )

    assert resp.status_code == 201
    repo_id = resp.json()["id"]
    assert await _row_settings(session_factory, repo_id) == {}
    canonical_factory = app.state.workspace_sessions[repo_id]
    assert await _row_settings(canonical_factory, repo_id) == {}
    assert load_repo_config(repo_dir) == {"wiki_style": "caveman"}
    for engine in app.state.workspace_engines:
        await engine.dispose()


@pytest.mark.asyncio
async def test_post_index_true_on_an_existing_row_keeps_real_stamps(
    client: AsyncClient, app, session_factory, tmp_path: Path, no_job
) -> None:
    repo_dir = _new_checkout(tmp_path)
    first = await _create(client, repo_dir, index=True, settings=None)
    repo_id = first.json()["id"]
    canonical_factory = app.state.workspace_sessions[repo_id]
    await _set_row_settings(canonical_factory, repo_id, {"legacy": 1, **SERVER_OWNED})
    await _set_row_settings(session_factory, repo_id, {"legacy": 1, **SERVER_OWNED})

    resp = await _create(
        client,
        repo_dir,
        index=True,
        settings={"wiki_style": "caveman", "analysis_ran_at": FORGED_STAMPS, "tech_stack": "x"},
    )

    assert resp.status_code == 201
    expected = {"legacy": 1, **SERVER_OWNED}
    assert await _row_settings(canonical_factory, repo_id) == expected
    assert await _row_settings(session_factory, repo_id) == expected
    for engine in app.state.workspace_engines:
        await engine.dispose()


@pytest.mark.asyncio
async def test_registry_row_update_drops_forged_and_keeps_server_owned_keys(
    session_factory,
) -> None:
    async with get_session(session_factory) as session:
        row = await crud.upsert_repository(
            session, name="r", local_path="/tmp/registry-row", url="", default_branch="main"
        )
        row.settings_json = json.dumps({"legacy": 1, "exclude_patterns": ["a"], **SERVER_OWNED})
        repo_id = row.id

    async with get_session(session_factory) as session:
        await upsert_registry_row(
            session,
            repo_id=repo_id,
            name="r",
            local_path="/tmp/registry-row",
            settings={
                "wiki_style": "x",
                "analysis_ran_at": "forged",
                "unindexed_submodules": "forged",
                "tech_stack": "forged",
            },
        )

    assert await _row_settings(session_factory, repo_id) == {
        "legacy": 1,
        "wiki_style": "x",
        **SERVER_OWNED,
    }


@pytest.mark.asyncio
async def test_registry_row_create_drops_server_owned_keys(session_factory) -> None:
    async with get_session(session_factory) as session:
        await upsert_registry_row(
            session,
            repo_id="registry-new",
            name="r",
            local_path="/tmp/registry-new",
            settings={"wiki_style": "x", **SERVER_OWNED},
        )

    assert await _row_settings(session_factory, "registry-new") == {"wiki_style": "x"}


@pytest.mark.asyncio
async def test_registry_row_update_without_settings_leaves_them(session_factory) -> None:
    async with get_session(session_factory) as session:
        row = await crud.upsert_repository(
            session, name="r", local_path="/tmp/registry-keep", url="", default_branch="main"
        )
        row.settings_json = json.dumps({"legacy": 1, **SERVER_OWNED})
        repo_id = row.id

    async with get_session(session_factory) as session:
        await upsert_registry_row(
            session, repo_id=repo_id, name="renamed", local_path="/tmp/registry-keep"
        )

    assert await _row_settings(session_factory, repo_id) == {"legacy": 1, **SERVER_OWNED}


def test_repo_settings_dump_never_includes_server_owned_keys() -> None:
    parsed = RepoSettings(
        exclude_patterns=["a"],
        wiki_style="x",
        analysis_ran_at=STAMPS,
        unindexed_submodules=SUBMODULES,
        tech_stack=STACK,
    )

    assert parsed.model_dump(exclude_unset=True) == {"exclude_patterns": ["a"], "wiki_style": "x"}
    assert parsed.model_dump() == {"exclude_patterns": ["a"], "wiki_style": "x"}


def test_repo_settings_server_owned_only_dumps_empty() -> None:
    parsed = RepoSettings.model_validate(SERVER_OWNED)

    assert parsed.model_dump(exclude_unset=True) == {}


def test_repo_settings_explicit_none_wiki_style_is_included() -> None:
    parsed = RepoSettings.model_validate({"wiki_style": None})

    assert parsed.model_dump(exclude_unset=True) == {"wiki_style": None}
    assert RepoSettings().model_dump(exclude_unset=True) == {}


@pytest.mark.parametrize("key", ["a", "provider", "Wiki_Style", ""])
def test_repo_settings_rejects_unknown_keys(key: str) -> None:
    with pytest.raises(ValidationError):
        RepoSettings.model_validate({key: 1})
