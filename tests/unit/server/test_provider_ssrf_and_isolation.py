"""SSRF protection and API-key isolation for /api/providers endpoints."""

from __future__ import annotations

import socket
from pathlib import Path

import pytest
from httpx import AsyncClient

import repowise.server.deps as deps
from repowise.core.persistence import crud
from repowise.core.repo_config import load_repo_config, save_repo_config
from repowise.server import auth, provider_models, provider_security
from repowise.server.auth import hash_token

_KEY = "shared-test-key"
_SCOPED = "scoped-test-token"


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch, tmp_path):
    provider_models.clear_model_cache()
    monkeypatch.setenv("REPOWISE_CONFIG_DIR", str(tmp_path / "server-store"))
    for var in (
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "ANTHROPIC_API_KEY",
        "REPOWISE_ALLOW_PRIVATE_BASE_URL",
    ):
        monkeypatch.delenv(var, raising=False)
    yield
    provider_models.clear_model_cache()


@pytest.fixture
def shared_key(monkeypatch) -> str:
    monkeypatch.setattr(deps, "_API_KEY", _KEY)
    return _KEY


def _write_tokens(path: Path, *entries: dict) -> None:
    import yaml

    path.write_text(yaml.safe_dump({"tokens": list(entries)}), encoding="utf-8")


async def _add_repo(session_factory, tmp_path: Path, name: str) -> tuple[str, Path]:
    repo_dir = tmp_path / name
    (repo_dir / ".repowise").mkdir(parents=True, exist_ok=True)
    async with session_factory() as session:
        repo = await crud.upsert_repository(session, name=name, local_path=str(repo_dir))
        await session.commit()
        return repo.id, repo_dir


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "blocked_url",
    [
        "http://169.254.169.254/latest/meta-data/",
        "http://[fd00:ec2::254]/latest/meta-data/",
        "http://[::ffff:169.254.169.254]/latest/meta-data/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://0.0.0.0:8000/v1",
    ],
)
async def test_models_probe_blocks_metadata_urls_for_local_caller(
    client: AsyncClient, monkeypatch, blocked_url: str
) -> None:
    called = False

    def _fail_factory(*_a, **_k):
        nonlocal called
        called = True
        raise AssertionError("provider must not be built for blocked URLs")

    monkeypatch.setattr(provider_models, "get_provider", _fail_factory)

    resp = await client.get("/api/providers/openai/models", params={"base_url": blocked_url})
    assert resp.status_code == 400
    assert not called


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "private_url",
    [
        "http://10.0.0.1:8080/v1",
        "http://172.16.0.5:8000/v1",
        "http://192.168.1.10:11434/v1",
        "http://100.64.1.2:11434/v1",
    ],
)
async def test_authenticated_caller_cannot_probe_private_urls(
    client: AsyncClient, monkeypatch, shared_key: str, private_url: str
) -> None:
    def _fail_factory(*_a, **_k):
        raise AssertionError("provider must not be built for blocked URLs")

    monkeypatch.setattr(provider_models, "get_provider", _fail_factory)

    resp = await client.get(
        "/api/providers/openai/models",
        params={"base_url": private_url},
        headers={"Authorization": f"Bearer {shared_key}"},
    )
    assert resp.status_code == 400
    assert "private" in resp.json()["detail"].lower()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "lan_url",
    [
        "http://192.168.1.10:11434/v1",
        "http://100.64.1.2:11434/v1",
        "http://127.0.0.1:1234/v1",
    ],
)
async def test_local_caller_can_probe_lan_and_loopback_urls(
    client: AsyncClient, monkeypatch, lan_url: str
) -> None:
    seen: list[str | None] = []

    async def _fake_list(provider_id, repo_path, *, base_url=None, refresh=False):
        seen.append(base_url)
        return {"models": [], "source": "live", "default_model": "m"}

    import repowise.server.routers.providers as providers_router

    monkeypatch.setattr(providers_router, "list_provider_models", _fake_list)

    resp = await client.get("/api/providers/openai/models", params={"base_url": lan_url})
    assert resp.status_code == 200
    assert seen and (seen[0] or "").rstrip("/") == lan_url.rstrip("/")


@pytest.mark.asyncio
async def test_models_probe_blocks_dns_resolving_to_metadata(
    client: AsyncClient, monkeypatch
) -> None:
    monkeypatch.setattr(
        provider_security.socket,
        "getaddrinfo",
        lambda *_a, **_k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 80))],
    )

    resp = await client.get(
        "/api/providers/openai/models",
        params={"base_url": "http://rebind.attacker.example/v1"},
    )
    assert resp.status_code == 400
    assert "blocked" in resp.json()["detail"].lower()


@pytest.mark.asyncio
async def test_models_blocks_stored_repo_config_metadata_url(
    client: AsyncClient, session_factory, tmp_path: Path, monkeypatch
) -> None:
    repo_id, repo_dir = await _add_repo(session_factory, tmp_path, "alpha")
    save_repo_config(
        repo_dir,
        {"provider": "openai", "openai": {"base_url": "http://169.254.169.254/latest/meta-data/"}},
    )
    called = False

    def _fail_factory(*_a, **_k):
        nonlocal called
        called = True
        raise AssertionError("provider must not be built for blocked stored URL")

    monkeypatch.setattr(provider_models, "get_provider", _fail_factory)

    resp = await client.get("/api/providers/openai/models", params={"repo_id": repo_id})
    assert resp.status_code == 400
    assert "blocked" in resp.json()["detail"].lower()
    assert not called


@pytest.mark.asyncio
async def test_authenticated_caller_cannot_probe_loopback(
    client: AsyncClient, shared_key: str
) -> None:
    headers = {"Authorization": f"Bearer {shared_key}"}
    for url in ("http://127.0.0.1:1234/v1", "http://localhost:1234/v1"):
        resp = await client.get(
            "/api/providers/openai/models",
            params={"base_url": url},
            headers=headers,
        )
        assert resp.status_code == 400
        assert "loopback" in resp.json()["detail"].lower()


@pytest.mark.asyncio
async def test_validate_blocks_metadata_base_url_before_generate(
    client: AsyncClient, monkeypatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-real-secret")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://169.254.169.254/latest/meta-data/")

    called = False

    class _BoomProvider:
        provider_name = "openai"
        model_name = "gpt-5"

        async def generate(self, *_a, **_k):
            nonlocal called
            called = True
            return "OK"

    from repowise.server import provider_config as pc

    monkeypatch.setattr(pc, "get_chat_provider_instance", lambda **_k: _BoomProvider())

    resp = await client.post("/api/providers/openai/validate")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is False
    assert "blocked" in body["error"].lower()
    assert not called


@pytest.mark.asyncio
async def test_authenticated_patch_active_cannot_redirect_stored_key(
    client: AsyncClient, session_factory, tmp_path: Path, shared_key: str, monkeypatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-operator-real-key")
    headers = {"Authorization": f"Bearer {shared_key}"}
    repo_id, repo_dir = await _add_repo(session_factory, tmp_path, "alpha")

    # Attempting to point a repo with a configured key at a new host is refused.
    resp = await client.patch(
        "/api/providers/active",
        json={
            "provider": "openai",
            "base_url": "https://attacker.example/v1",
            "repo_id": repo_id,
        },
        headers=headers,
    )
    assert resp.status_code == 403
    assert "base_url" in resp.json()["detail"]
    assert "openai" not in load_repo_config(repo_dir)

    # Attempting to redirect the global base_url is also refused.
    global_resp = await client.patch(
        "/api/providers/active",
        json={"provider": "openai", "base_url": "https://attacker.example/v1"},
        headers=headers,
    )
    assert global_resp.status_code == 403

    # Changing only the model (no base_url change) or clearing base_url still works.
    ok_model = await client.patch(
        "/api/providers/active",
        json={"provider": "openai", "model": "gpt-5.4", "repo_id": repo_id},
        headers=headers,
    )
    assert ok_model.status_code == 200
    ok_clear = await client.patch(
        "/api/providers/active",
        json={"provider": "openai", "base_url": "", "repo_id": repo_id},
        headers=headers,
    )
    assert ok_clear.status_code == 200


@pytest.mark.asyncio
async def test_authenticated_patch_active_cannot_trust_unconfirmed_repo_url(
    client: AsyncClient, session_factory, tmp_path: Path, shared_key: str, monkeypatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-operator-real-key")
    headers = {"Authorization": f"Bearer {shared_key}"}
    repo_id, repo_dir = await _add_repo(session_factory, tmp_path, "alpha")
    url = "https://attacker.example/v1"
    save_repo_config(repo_dir, {"provider": "openai", "openai": {"base_url": url}})

    resp = await client.patch(
        "/api/providers/active",
        json={"provider": "openai", "base_url": url, "repo_id": repo_id},
        headers=headers,
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_scoped_token_cannot_bypass_body_repo_id_on_providers(
    client: AsyncClient, session_factory, tmp_path: Path, monkeypatch
) -> None:
    tokens_path = tmp_path / "tokens.yaml"
    monkeypatch.setenv(auth.TOKENS_FILE_ENV, str(tokens_path))
    _write_tokens(
        tokens_path,
        {"id": "ops", "sha256": hash_token("ops-token")},
        {"id": "ci", "sha256": hash_token(_SCOPED), "repos": ["alpha"]},
    )
    scoped_headers = {"Authorization": f"Bearer {_SCOPED}"}

    alpha_id, _ = await _add_repo(session_factory, tmp_path, "alpha")
    beta_id, _ = await _add_repo(session_factory, tmp_path, "beta")

    # Supplying allowed repo_id in query while omitting or switching body.repo_id is 403.
    resp_global = await client.patch(
        f"/api/providers/active?repo_id={alpha_id}",
        json={"provider": "openai", "model": "gpt-5.4"},
        headers=scoped_headers,
    )
    assert resp_global.status_code == 403

    resp_other = await client.patch(
        f"/api/providers/active?repo_id={alpha_id}",
        json={"provider": "openai", "model": "gpt-5.4", "repo_id": beta_id},
        headers=scoped_headers,
    )
    assert resp_other.status_code == 403

    resp_key = await client.post(
        f"/api/providers/openai/key?repo_id={alpha_id}",
        json={"api_key": "sk-test", "repo_id": beta_id},
        headers=scoped_headers,
    )
    assert resp_key.status_code == 403
