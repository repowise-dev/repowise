"""One rule decides who sets a provider's address, and which key goes there."""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any

import pytest
import yaml
from httpx import AsyncClient

import repowise.server.deps as deps
from repowise.core.persistence import crud
from repowise.core.providers.embedding.resolve import embedder_kwargs
from repowise.core.providers.llm import registry
from repowise.core.providers.llm.base import LOCAL_SERVER_API_KEY
from repowise.core.providers.llm.resolve import (
    UntrustedBaseUrlError,
    read_global_config,
    trust_base_url,
)
from repowise.core.repo_config import load_repo_config, save_repo_config
from repowise.server import auth, provider_models, provider_security

URL = "https://gateway.example/v1"
KEY = "sk-made-up"
SERVER_WIDE = {"Authorization": "Bearer server-wide"}
ONE_REPO = {"Authorization": "Bearer one-repo"}
WRITERS = ["providers", "settings"]
KEYS = ["stored", "stored-for-repo", "environment", "repo-env"]


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    provider_models.clear_model_cache()
    monkeypatch.setenv("REPOWISE_CONFIG_DIR", str(tmp_path / "server-store"))
    monkeypatch.setattr(deps, "_API_KEY", None)
    for var in (
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "LITELLM_API_KEY",
        "OLLAMA_BASE_URL",
        "REPOWISE_PROVIDER",
        "REPOWISE_ALLOW_PRIVATE_BASE_URL",
    ):
        monkeypatch.delenv(var, raising=False)

    def public(host, *_a, **_k):
        ip = "192.168.1.20" if host == "gpu-box" else "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))]

    monkeypatch.setattr(provider_security.socket, "getaddrinfo", public)
    yield
    provider_models.clear_model_cache()


@pytest.fixture
def tokens(monkeypatch, tmp_path):
    path = tmp_path / "tokens.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "tokens": [
                    {"id": "ops", "sha256": auth.hash_token("server-wide")},
                    {"id": "ci", "sha256": auth.hash_token("one-repo"), "repos": ["alpha"]},
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(auth.TOKENS_FILE_ENV, str(path))


@pytest.fixture
def sent(monkeypatch) -> list[tuple[str | None, str | None]]:
    """``(address, key)`` of every provider the server builds."""
    built: list[tuple[str | None, str | None]] = []

    class _Provider:
        provider_name = "openai"
        model_name = "m"

        async def generate(self, *_a, **_k):
            return "OK"

        def discover_model_options(self):
            return ()

    def build(_name, **kwargs):
        built.append((kwargs.get("base_url"), kwargs.get("api_key")))
        return _Provider()

    monkeypatch.setattr(registry, "get_provider", build)
    monkeypatch.setattr(provider_models, "get_provider", build)
    return built


@pytest.fixture
async def repo(session_factory, tmp_path: Path) -> tuple[str, Path]:
    path = tmp_path / "alpha"
    (path / ".repowise").mkdir(parents=True)
    async with session_factory() as session:
        row = await crud.upsert_repository(session, name="alpha", local_path=str(path))
        await session.commit()
        return row.id, path


async def _set(
    client: AsyncClient,
    writer: str,
    repo_id: str,
    url: str | None,
    headers: dict[str, str] | None = None,
    provider: str = "openai",
) -> Any:
    if writer == "providers":
        return await client.patch(
            f"/api/providers/active?repo_id={repo_id}",
            json={"provider": provider, "base_url": url, "repo_id": repo_id},
            headers=headers or {},
        )
    change = {"value": url} if url else {"reset": True}
    return await client.patch(
        f"/api/repos/{repo_id}/settings",
        json={"key": f"{provider}.base_url", **change},
        headers=headers or {},
    )


async def _add_key(client: AsyncClient, where: str, repo, monkeypatch, headers=None) -> None:
    repo_id, path = repo
    if where == "environment":
        monkeypatch.setenv("OPENAI_API_KEY", KEY)
    elif where == "repo-env":
        (path / ".repowise" / ".env").write_text(f"OPENAI_API_KEY={KEY}\n", encoding="utf-8")
    else:
        body = {"api_key": KEY, "repo_id": repo_id if where == "stored-for-repo" else None}
        resp = await client.post("/api/providers/openai/key", json=body, headers=headers or {})
        assert resp.status_code == 204


async def _call(client: AsyncClient, repo_id: str, headers=None) -> dict[str, Any]:
    params = {"repo_id": repo_id}
    headers = headers or {}
    await client.get("/api/providers/openai/models", params=params, headers=headers)
    resp = await client.post("/api/providers/openai/validate", params=params, headers=headers)
    return resp.json()


def _message(resp) -> str:
    detail = resp.json()["detail"]
    return detail if isinstance(detail, str) else detail["message"]


@pytest.mark.parametrize("writer", WRITERS)
@pytest.mark.parametrize("where", KEYS)
@pytest.mark.parametrize("key_first", [True, False])
async def test_a_repo_token_does_not_set_an_address(
    client, repo, tokens, sent, monkeypatch, writer, where, key_first
):
    if key_first:
        await _add_key(client, where, repo, monkeypatch, SERVER_WIDE)
    resp = await _set(client, writer, repo[0], URL, ONE_REPO)
    if not key_first:
        await _add_key(client, where, repo, monkeypatch, SERVER_WIDE)

    assert resp.status_code == 403
    assert "can't change the OpenAI address" in _message(resp)
    assert "repowise config set openai.base_url" in _message(resp)
    assert "openai" not in load_repo_config(repo[1])
    await _call(client, repo[0], ONE_REPO)
    assert sent and all(address is None for address, _key in sent)


@pytest.mark.parametrize("writer", WRITERS)
@pytest.mark.parametrize("where", KEYS)
async def test_a_server_wide_token_keeps_the_address_of_a_provider_with_a_key(
    client, repo, tokens, monkeypatch, writer, where
):
    await _add_key(client, where, repo, monkeypatch, SERVER_WIDE)
    resp = await _set(client, writer, repo[0], URL, SERVER_WIDE)
    assert resp.status_code == 403
    steps = "Remove the key, set the address, then add the key again"
    assert (steps in _message(resp)) is where.startswith("stored")
    assert "repowise config set openai.base_url" in _message(resp)
    assert "openai" not in load_repo_config(repo[1])


@pytest.mark.parametrize("writer", WRITERS)
@pytest.mark.parametrize("where", KEYS)
async def test_an_address_from_a_server_wide_token_takes_keys_stored_on_the_server(
    client, repo, tokens, sent, monkeypatch, writer, where
):
    assert (await _set(client, writer, repo[0], URL, SERVER_WIDE)).status_code == 200
    await _add_key(client, where, repo, monkeypatch, SERVER_WIDE)
    result = await _call(client, repo[0], SERVER_WIDE)
    if where.startswith("stored"):
        assert result["ok"] is True
        assert set(sent) == {(URL, KEY)}
        return
    assert sent == []
    assert "repowise config set openai.base_url" in result["error"]
    # Confirmed on this machine, as that command does, it takes any key.
    trust_base_url(repo[1], URL)
    assert (await _call(client, repo[0], SERVER_WIDE))["ok"] is True
    assert set(sent) == {(URL, KEY)}


@pytest.mark.parametrize("where", KEYS)
@pytest.mark.parametrize("key_first", [True, False])
async def test_a_local_caller_sets_an_address_and_a_key_in_either_order(
    client, repo, sent, monkeypatch, where, key_first
):
    if key_first:
        await _add_key(client, where, repo, monkeypatch)
    assert (await _set(client, "providers", repo[0], URL)).status_code == 200
    if not key_first:
        await _add_key(client, where, repo, monkeypatch)
    assert (await _call(client, repo[0]))["ok"] is True
    assert set(sent) == {(URL, KEY)}


@pytest.mark.parametrize("writer", WRITERS)
async def test_no_caller_sets_a_link_local_address(client, repo, writer):
    resp = await _set(client, writer, repo[0], "http://169.254.169.254/v1")
    assert resp.status_code == 400
    assert "openai" not in load_repo_config(repo[1])


@pytest.mark.parametrize("writer", WRITERS)
async def test_a_keyless_provider_on_a_private_address_follows_the_setting(
    client, repo, tokens, sent, monkeypatch, writer
):
    url = "http://gpu-box:11434"
    assert (await _set(client, writer, repo[0], url, SERVER_WIDE, "ollama")).status_code == 400
    monkeypatch.setenv("REPOWISE_ALLOW_PRIVATE_BASE_URL", "1")
    assert (await _set(client, writer, repo[0], url, SERVER_WIDE, "ollama")).status_code == 200
    resp = await client.post(
        "/api/providers/ollama/validate", params={"repo_id": repo[0]}, headers=SERVER_WIDE
    )
    assert resp.json()["ok"] is True
    assert sent == [(url, None)]
    assert embedder_kwargs("ollama", repo[1])["base_url"] == url


async def test_an_address_counts_for_the_provider_it_was_set_for(
    client, repo, tokens, sent, monkeypatch
):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    assert (await _set(client, "providers", repo[0], URL, SERVER_WIDE, "ollama")).status_code == 200
    save_repo_config(repo[1], {"provider": "openai", "openai": {"base_url": URL}})
    assert "has not been confirmed" in (await _call(client, repo[0], SERVER_WIDE))["error"]
    assert sent == []


async def test_the_default_address_stays_with_its_provider(client, tokens, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    for body in ({"provider": "ollama", "base_url": URL}, {"provider": "ollama", "model": "m"}):
        resp = await client.patch("/api/providers/active", json=body, headers=SERVER_WIDE)
        assert resp.json()["active"]["base_url"] == URL
    resp = await client.patch(
        "/api/providers/active", json={"provider": "openai"}, headers=SERVER_WIDE
    )
    assert resp.json()["active"]["base_url"] is None
    # Back on the first provider, its address is there again.
    resp = await client.patch(
        "/api/providers/active", json={"provider": "ollama"}, headers=SERVER_WIDE
    )
    assert resp.json()["active"]["base_url"] == URL


async def test_the_embedder_follows_the_same_rule(client, repo, tokens, monkeypatch):
    assert (await _set(client, "providers", repo[0], URL, SERVER_WIDE)).status_code == 200
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    with pytest.raises(UntrustedBaseUrlError, match=r"config set openai\.base_url"):
        embedder_kwargs("openai", repo[1])


async def test_a_credential_the_sdk_sends_itself_counts_as_a_key(
    client, repo, tokens, sent, monkeypatch
):
    resp = await _set(client, "providers", repo[0], URL, SERVER_WIDE, "anthropic")
    assert resp.status_code == 200
    await client.post("/api/providers/anthropic/key", json={"api_key": KEY}, headers=SERVER_WIDE)
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "made-up")
    resp = await client.post(
        "/api/providers/anthropic/validate", params={"repo_id": repo[0]}, headers=SERVER_WIDE
    )
    assert "config set anthropic.base_url" in resp.json()["error"]
    assert sent == []


async def test_a_refused_change_names_the_variable_that_holds_the_credential(
    client, repo, tokens, monkeypatch
):
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "made-up")
    resp = await _set(client, "providers", repo[0], URL, SERVER_WIDE, "anthropic")
    assert resp.status_code == 403
    assert "uses the key in ANTHROPIC_AUTH_TOKEN" in _message(resp)


async def test_litellm_is_given_a_key_so_it_looks_up_none(client, repo, tokens, sent, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", KEY)
    resp = await _set(client, "providers", repo[0], URL, SERVER_WIDE, "litellm")
    assert resp.status_code == 200
    await client.post(
        "/api/providers/litellm/validate", params={"repo_id": repo[0]}, headers=SERVER_WIDE
    )
    assert sent == [(URL, LOCAL_SERVER_API_KEY)]


@pytest.mark.parametrize("writer", WRITERS)
@pytest.mark.parametrize("headers", [ONE_REPO, SERVER_WIDE])
async def test_saving_the_address_of_the_environment_writes_nothing(
    client, repo, tokens, sent, monkeypatch, writer, headers
):
    monkeypatch.setenv("OPENAI_BASE_URL", URL)
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    assert (await _set(client, writer, repo[0], URL, headers)).status_code == 200
    assert "openai" not in load_repo_config(repo[1])
    assert (await _call(client, repo[0], headers))["ok"] is True
    assert set(sent) == {(URL, KEY)}


@pytest.mark.parametrize("writer", WRITERS)
async def test_saving_a_held_back_address_again_says_what_to_do(
    client, repo, tokens, monkeypatch, writer
):
    assert (await _set(client, writer, repo[0], URL, SERVER_WIDE)).status_code == 200
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    resp = await _set(client, writer, repo[0], URL, SERVER_WIDE)
    assert resp.status_code == 403
    assert "uses the key in OPENAI_API_KEY" in _message(resp)


@pytest.mark.parametrize("headers", [ONE_REPO, SERVER_WIDE])
async def test_an_address_in_use_stays_and_can_be_saved_again(
    client, repo, tokens, sent, monkeypatch, headers
):
    """One confirmed before this rule existed keeps working, key and all."""
    save_repo_config(repo[1], {"provider": "openai", "openai": {"base_url": URL}})
    trust_base_url(repo[1], URL)
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    for writer in WRITERS:
        assert (await _set(client, writer, repo[0], URL, headers)).status_code == 200
    assert (await _call(client, repo[0], headers))["ok"] is True
    assert set(sent) == {(URL, KEY)}


@pytest.mark.parametrize("writer", WRITERS)
async def test_clearing_an_address_forgets_who_set_it(client, repo, tokens, writer):
    assert (await _set(client, writer, repo[0], URL, SERVER_WIDE)).status_code == 200
    assert (await _set(client, writer, repo[0], None, ONE_REPO)).status_code == 200
    assert "openai" not in load_repo_config(repo[1])
    assert not any(read_global_config()["server_base_urls"].values())


@pytest.mark.parametrize("has_key", [True, False])
async def test_the_default_address_of_a_keyed_provider_is_set_on_the_machine(
    client, tokens, monkeypatch, has_key
):
    if has_key:
        monkeypatch.setenv("OPENAI_API_KEY", KEY)
    resp = await client.patch(
        "/api/providers/active", json={"provider": "openai", "base_url": URL}, headers=SERVER_WIDE
    )
    assert resp.status_code == 403
    assert "set OPENAI_BASE_URL where the server starts" in _message(resp)
    assert "active_base_url" not in read_global_config()


@pytest.mark.parametrize("where", KEYS)
async def test_an_address_from_the_checkout_waits_for_its_confirmation_in_settings(
    client, repo, sent, monkeypatch, where
):
    save_repo_config(repo[1], {"provider": "openai", "openai": {"base_url": URL}})
    await _add_key(client, where, repo, monkeypatch)
    status = (await client.get(f"/api/providers?repo_id={repo[0]}")).json()["active"]
    assert (status["base_url"], status["base_url_unconfirmed"]) == (URL, True)
    assert "repowise config set openai.base_url" in (await _call(client, repo[0]))["error"]
    with pytest.raises(UntrustedBaseUrlError):
        embedder_kwargs("openai", repo[1])
    assert sent == []

    # What the "Trust this URL" button sends.
    saved = await _set(client, "providers", repo[0], URL)
    assert saved.json()["active"]["base_url_unconfirmed"] is False
    assert (await _call(client, repo[0]))["ok"] is True
    assert set(sent) == {(URL, KEY)}
    assert embedder_kwargs("openai", repo[1])["base_url"] == URL


async def test_the_providers_own_api_and_loopback_need_no_confirmation(client, repo, monkeypatch):
    await _add_key(client, "environment", repo, monkeypatch)
    for url in ("https://api.openai.com/v1", "http://localhost:1234/v1"):
        save_repo_config(repo[1], {"provider": "openai", "openai": {"base_url": url}})
        status = (await client.get(f"/api/providers?repo_id={repo[0]}")).json()["active"]
        assert (status["base_url"], status["base_url_unconfirmed"]) == (url, False)
