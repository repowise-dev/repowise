"""Provider management endpoints — list, activate, manage API keys."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import socket
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request

from repowise.core.persistence import crud
from repowise.core.persistence.database import get_session
from repowise.core.providers.llm.resolve import (
    base_url_trusted,
    resolve_api_key,
    validate_base_url,
)
from repowise.core.providers.llm.specs import PROVIDER_SPECS
from repowise.server.deps import (
    request_principal,
    resolve_session_factory,
    scoped_repo_id,
    verify_api_key,
)
from repowise.server.provider_config import (
    PROVIDER_CATALOG,
    _redact_key,
    list_provider_status,
    resolve_for_repo,
    set_active_provider,
    set_api_key,
)
from repowise.server.provider_models import list_provider_models
from repowise.server.schemas import (
    ProviderModelsResponse,
    ProviderStatusResponse,
    ProviderValidationResponse,
    SetActiveProviderRequest,
    SetApiKeyRequest,
)
from repowise.server.services import setup_status

logger = logging.getLogger(__name__)

_BLOCKED_METADATA_HOSTS = frozenset({"metadata.google.internal", "metadata.goog", "metadata"})
_AWS_IPV6_IMDS = ipaddress.IPv6Address("fd00:ec2::254")
_ALLOW_PRIVATE_BASE_URL_ENV = "REPOWISE_ALLOW_PRIVATE_BASE_URL"

router = APIRouter(
    prefix="/api/providers",
    tags=["providers"],
    dependencies=[Depends(verify_api_key)],
)


def _is_local_caller(request: Request) -> bool:
    principal = request_principal(request)
    return principal is not None and principal.kind == "local"


def _allow_private_base_url() -> bool:
    return os.environ.get(_ALLOW_PRIVATE_BASE_URL_ENV, "").strip().lower() in ("1", "true", "yes")


def _check_ip_target(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    allow_loopback: bool,
    allow_private: bool,
) -> None:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if (
        ip == _AWS_IPV6_IMDS
        or ip.is_link_local
        or ip.is_unspecified
        or ip.is_multicast
        or ip.is_reserved
    ):
        raise ValueError(f"Base URL resolves to a blocked address ({ip}).")
    if ip.is_loopback:
        if not allow_loopback:
            raise ValueError("Base URL points to a loopback address.")
        return
    if (ip.is_private or not ip.is_global) and not allow_private:
        raise ValueError(f"Base URL resolves to a private address ({ip}).")


def _check_base_url_target(url: str, *, allow_loopback: bool, allow_private: bool) -> None:
    """Reject base URLs pointing at metadata, link-local, or disallowed internal hosts."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("Base URL must name a host.")
    if host in _BLOCKED_METADATA_HOSTS:
        raise ValueError("Base URL points to a blocked metadata host.")
    if host == "localhost" or host.endswith(".localhost"):
        if not allow_loopback:
            raise ValueError("Base URL points to a loopback address.")
        return
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        _check_ip_target(ip, allow_loopback=allow_loopback, allow_private=allow_private)
        return
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return
    for info in infos:
        addr = str(info[4][0])
        _check_ip_target(
            ipaddress.ip_address(addr),
            allow_loopback=allow_loopback,
            allow_private=allow_private,
        )


async def _enforce_base_url_ssrf(request: Request, url: str) -> None:
    allow_private = _allow_private_base_url()
    allow_loopback = _is_local_caller(request) or allow_private
    await asyncio.to_thread(
        _check_base_url_target,
        url,
        allow_loopback=allow_loopback,
        allow_private=allow_private,
    )


async def _enforce_body_repo_scope(request: Request, body_repo_id: str | None) -> None:
    """Verify a JSON body's repo_id matches a repo-scoped credential."""
    scoped = scoped_repo_id(request)
    if scoped is None:
        return
    if not body_repo_id:
        raise HTTPException(status_code=403, detail="Repository is outside this credential's scope")
    if body_repo_id == scoped:
        return
    try:
        factory = resolve_session_factory(request.app.state, body_repo_id)
        async with get_session(factory) as session:
            repo = await crud.get_repository(session, body_repo_id)
    except Exception:
        repo = None
    if repo is None or repo.name != scoped:
        raise HTTPException(status_code=403, detail="Repository is outside this credential's scope")


def _same_url(a: str | None, b: str | None) -> bool:
    return (a or "").rstrip("/") == (b or "").rstrip("/")


def _enforce_key_isolation(
    request: Request,
    provider_id: str,
    new_url: str,
    repo_id: str | None,
    repo_path: str | None,
) -> None:
    """Refuse redirecting a configured provider key to a new host over authenticated API."""
    if _is_local_caller(request) or provider_id not in PROVIDER_SPECS:
        return
    selection = resolve_for_repo(repo_id, repo_path, provider_override=provider_id)
    already_trusted = _same_url(new_url, selection.base_url) and (
        selection.base_url_source != "config.yaml" or base_url_trusted(repo_path, new_url)
    )
    if already_trusted:
        return
    existing_key, _ = resolve_api_key(provider_id, repo_path)
    needs_key = bool(PROVIDER_SPECS[provider_id].api_key_envs)
    if existing_key or (repo_id is None and needs_key):
        raise HTTPException(
            status_code=403,
            detail=(
                "Changing base_url while an API key is configured is not allowed over "
                "authenticated API. Remove the stored key first or configure base_url "
                "directly on the host."
            ),
        )


async def _repo_path_for(request: Request, repo_id: str | None) -> str | None:
    """Best-effort lookup of a repo's on-disk path from its id.

    Lets the providers endpoint report the active provider/model that *this*
    repo's chat will actually use. Returns ``None`` (server-global resolution)
    when no ``repo_id`` is given or the repo can't be found.

    Routes by ``repo_id`` directly (not the request's path/query), so it reaches
    a workspace repo's own ``wiki.db`` even when ``repo_id`` arrived in the body
    (the ``POST .../key`` case). The primary DB does not hold the canonical row
    for a non-primary workspace repo, so a request-scoped lookup would miss it.
    """
    if not repo_id:
        return None
    try:
        factory = resolve_session_factory(request.app.state, repo_id)
        async with get_session(factory) as session:
            repo = await crud.get_repository(session, repo_id)
            return repo.local_path if repo else None
    except Exception:
        # Best-effort: fall back to server-global resolution rather than 500.
        return None


@router.get("", response_model=ProviderStatusResponse)
async def get_providers(request: Request, repo_id: str | None = None, detect: bool = False):
    """List all providers with their status and active selection.

    Pass ``?repo_id=`` so the active selection reflects that repo's own
    ``.repowise/config.yaml`` (and any per-repo UI override) instead of the
    server-global default. ``?detect=true`` also asks each agent CLI whether
    it is signed in (a short subprocess each), so it runs off the event loop.
    """
    repo_path = await _repo_path_for(request, repo_id)
    if detect:
        status, route = await asyncio.gather(
            asyncio.to_thread(
                list_provider_status, repo_id=repo_id, repo_path=repo_path, detect=True
            ),
            _plan_route(request, repo_id, repo_path),
        )
        return {**status, "plan_route": route}
    return list_provider_status(repo_id=repo_id, repo_path=repo_path)


# Model calls ``generate`` makes, per repo, counted once per process: the count
# loads the stored graph, seconds on a very large repo. It only times a route
# while the repo has no model, and the first page ``generate`` writes saves the
# provider, which ends the route, so a count cannot outlive what it sized.
_generate_calls: dict[str, int] = {}


async def _plan_route(request: Request, repo_id: str | None, repo_path: str | None) -> dict | None:
    """The plan-billed sign-in the keyless upgrade line names, timed by ``generate``'s calls.

    Same rule and count as the MCP reply, ``status`` and ``doctor``; the time
    is left out when the calls cannot be counted.
    """
    if not repo_id or not repo_path:
        return None
    from repowise.core.generation.scope import generate_model_calls
    from repowise.core.providers.llm.subscription import detect_free_route, route_minutes

    try:
        route = await asyncio.to_thread(detect_free_route, repo_path)
    except Exception:
        # The line is extra: a failed probe must not fail the provider list.
        logger.debug("providers: plan route probe failed for %s", repo_id, exc_info=True)
        return None
    if route is None:
        return None
    try:
        calls = _generate_calls.get(repo_id)
        if calls is None:
            factory = resolve_session_factory(request.app.state, repo_id)
            async with get_session(factory) as session:
                calls = await generate_model_calls(session, repo_id, repo_path)
            _generate_calls[repo_id] = calls
        route = route_minutes(route, calls)
    except Exception:
        logger.debug("providers: could not count generate's calls for %s", repo_id, exc_info=True)
    return {"provider": route.provider, "cli_name": route.cli_name, "minutes": route.minutes}


@router.patch("/active", response_model=ProviderStatusResponse)
async def set_active(body: SetActiveProviderRequest, request: Request):
    """Set the active provider, model and base URL.

    With ``repo_id`` the choice is written to that repo's
    ``.repowise/config.yaml``, which the CLI reads too; without it, the
    server-wide default is set. ``base_url`` left out of the body keeps the
    current endpoint; ``""`` or ``null`` clears it.
    """
    await _enforce_body_repo_scope(request, body.repo_id)
    repo_path = await _repo_path_for(request, body.repo_id)
    if body.repo_id and repo_path is None:
        raise HTTPException(404, f"Repository {body.repo_id} has no local checkout.")
    extra: dict[str, str | None] = {}
    if "base_url" in body.model_fields_set:
        try:
            validated_url = validate_base_url(body.base_url)
            if validated_url is not None:
                await _enforce_base_url_ssrf(request, validated_url)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if validated_url is not None:
            _enforce_key_isolation(request, body.provider, validated_url, body.repo_id, repo_path)
        extra["base_url"] = validated_url
    try:
        set_active_provider(
            body.provider, body.model, repo_id=body.repo_id, repo_path=repo_path, **extra
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    setup_status.invalidate(body.repo_id)
    return list_provider_status(repo_id=body.repo_id, repo_path=repo_path)


@router.post("/{provider_id}/key", status_code=204)
async def add_provider_key(provider_id: str, body: SetApiKeyRequest, request: Request):
    """Store an API key for a provider.

    With ``repo_id`` in the body, the key is also written to that repo's
    ``.repowise/.env`` so a subsequent CLI run in the repo uses it.
    """
    await _enforce_body_repo_scope(request, body.repo_id)
    repo_path = await _repo_path_for(request, body.repo_id)
    try:
        set_api_key(provider_id, body.api_key, repo_path=repo_path)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    # A key stored on this server serves every repo, so every Setup answer goes.
    setup_status.invalidate()


@router.delete("/{provider_id}/key", status_code=204)
async def remove_provider_key(
    provider_id: str,
    request: Request,
    repo_id: str | None = None,
):
    """Remove a provider's API key.

    With ``?repo_id=``, the key is also cleared from that repo's
    ``.repowise/.env`` (the mirror written when it was added).
    """
    repo_path = await _repo_path_for(request, repo_id)
    try:
        set_api_key(provider_id, None, repo_path=repo_path)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    setup_status.invalidate()


@router.post("/{provider_id}/validate", response_model=ProviderValidationResponse)
async def validate_provider(
    provider_id: str,
    request: Request,
    repo_id: str | None = None,
):
    """Live smoke test for a single provider's configured key.

    Instantiates *this* provider (not the active one) with the key resolved for
    the repo and does a tiny ``generate`` round-trip — the same probe the CLI
    and pre-index preflight use, scoped to one provider so the settings UI can
    confirm a key it just added actually works. A keyless provider (Ollama,
    mock) still exercises reachability. Returns ``{ok, provider, model, error}``
    rather than raising, so the UI renders a clean error state.
    """
    repo_path = await _repo_path_for(request, repo_id)

    provider_name: str | None = None
    model_name: str | None = None
    llm_client = None
    try:
        selection = resolve_for_repo(repo_id, repo_path, provider_override=provider_id)
        if selection.base_url:
            await _enforce_base_url_ssrf(request, selection.base_url)

        from repowise.server.provider_config import get_chat_provider_instance

        llm_client = get_chat_provider_instance(
            repo_path=repo_path, repo_id=repo_id, provider_override=provider_id
        )
        provider_name = getattr(llm_client, "provider_name", None)
        model_name = getattr(llm_client, "model_name", None)
    except Exception as exc:
        return {"ok": False, "provider": provider_id, "model": None, "error": _redact_key(str(exc))}

    try:
        await llm_client.generate("You are a test.", "Reply with OK.", max_tokens=50)
    except Exception as exc:
        return {
            "ok": False,
            "provider": provider_name,
            "model": model_name,
            "error": _redact_key(str(exc)),
        }

    return {"ok": True, "provider": provider_name, "model": model_name, "error": None}


@router.get("/{provider_id}/models", response_model=ProviderModelsResponse)
async def get_provider_models(
    provider_id: str,
    request: Request,
    repo_id: str | None = None,
    base_url: str | None = None,
    refresh: bool = False,
):
    """Models the provider offers, listed live where it can.

    Uses the key and endpoint resolved for ``repo_id``. ``base_url`` tests an
    endpoint before it is saved (the "Test connection" button); the stored key
    is never sent to a URL it was not saved for. On any failure the built-in
    list comes back with ``source: "catalog"`` and ``error`` saying why.
    """
    if provider_id not in {p["id"] for p in PROVIDER_CATALOG}:
        raise HTTPException(404, f"Unknown provider: {provider_id}")
    try:
        probe_url = validate_base_url(base_url)
        if probe_url is not None:
            await _enforce_base_url_ssrf(request, probe_url)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    repo_path = await _repo_path_for(request, repo_id)
    return await list_provider_models(provider_id, repo_path, base_url=probe_url, refresh=refresh)
