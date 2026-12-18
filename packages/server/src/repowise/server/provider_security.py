"""SSRF, key-isolation, and repo-scope guards for /api/providers endpoints."""

from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from urllib.parse import urlparse

from fastapi import HTTPException, Request

from repowise.core.persistence import crud
from repowise.core.persistence.database import get_session
from repowise.core.providers.llm.resolve import base_url_trusted, resolve_api_key
from repowise.core.providers.llm.specs import PROVIDER_SPECS
from repowise.server.deps import (
    repo_identifiers,
    request_principal,
    resolve_session_factory,
    scoped_repo_id,
)
from repowise.server.provider_config import resolve_for_repo

_BLOCKED_METADATA_HOSTS = frozenset({"metadata.google.internal", "metadata.goog", "metadata"})
_AWS_IPV6_IMDS = ipaddress.IPv6Address("fd00:ec2::254")
_ALLOW_PRIVATE_BASE_URL_ENV = "REPOWISE_ALLOW_PRIVATE_BASE_URL"


def is_local_caller(request: Request) -> bool:
    principal = request_principal(request)
    return principal is not None and principal.kind == "local"


def _allow_private_base_url() -> bool:
    return os.environ.get(_ALLOW_PRIVATE_BASE_URL_ENV, "").strip().lower() in (
        "1",
        "on",
        "true",
        "yes",
    )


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
        _check_ip_target(
            ipaddress.ip_address(str(info[4][0])),
            allow_loopback=allow_loopback,
            allow_private=allow_private,
        )


async def enforce_base_url_ssrf(request: Request, url: str) -> None:
    """Block SSRF targets for provider base URLs according to caller trust.

    A local caller (no credential configured, loopback peer) may point a
    provider at loopback or LAN/tailnet hosts such as a self-hosted Ollama.
    Authenticated callers need ``REPOWISE_ALLOW_PRIVATE_BASE_URL``. Metadata,
    link-local and IPv4-mapped metadata targets stay blocked for everyone.
    """
    allow_private = _allow_private_base_url() or is_local_caller(request)
    allow_loopback = allow_private
    await asyncio.to_thread(
        _check_base_url_target,
        url,
        allow_loopback=allow_loopback,
        allow_private=allow_private,
    )


def refuse_scoped_server_write(request: Request) -> None:
    """403 for a repo-scoped credential on a write that every repository shares."""
    principal = request_principal(request)
    if principal is not None and principal.repo_scope is not None:
        raise HTTPException(
            status_code=403,
            detail="This changes a setting every repository on the server uses, "
            "which a repository-scoped credential may not do",
        )


async def enforce_body_repo_scope(request: Request, body_repo_id: str | None) -> None:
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
            known_as = await repo_identifiers(session, repo) if repo is not None else ()
    except Exception:
        known_as = ()
    if scoped not in known_as:
        raise HTTPException(status_code=403, detail="Repository is outside this credential's scope")


def _same_url(a: str | None, b: str | None) -> bool:
    return (a or "").rstrip("/") == (b or "").rstrip("/")


def enforce_key_isolation(
    request: Request,
    provider_id: str,
    new_url: str,
    repo_id: str | None,
    repo_path: str | None,
) -> None:
    """Refuse redirecting a configured provider key to a new host over authenticated API."""
    if is_local_caller(request) or provider_id not in PROVIDER_SPECS:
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
