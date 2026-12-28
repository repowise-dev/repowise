"""Who may set a provider's address, and which hosts it may name."""

from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from typing import Any, NoReturn
from urllib.parse import urlparse

from fastapi import HTTPException, Request

from repowise.core.providers.llm.resolve import (
    UNSET,
    guard_base_url,
    resolve_api_key,
    sdk_credential_var,
    stored_key,
    validate_base_url,
)
from repowise.core.providers.llm.specs import PROVIDER_SPECS
from repowise.server.auth import Action, authorize_repo, checks_repo_access, get_authorizer
from repowise.server.deps import request_principal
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


def _same_url(a: str | None, b: str | None) -> bool:
    return (a or "").rstrip("/") == (b or "").rstrip("/")


def _is_server_wide(request: Request) -> bool:
    """Whether the caller's credential may change what every repository shares."""
    principal = request_principal(request)
    if principal is None or principal.repo_scope is not None:
        return False
    authorizer = get_authorizer()
    return not checks_repo_access(principal, authorizer) or authorize_repo(
        principal, (), Action.WRITE, authorizer
    )


def _in_use(provider_id: str, url: str, repo_id: str | None, repo_path: str | None) -> bool:
    """Whether *url* is what requests to *provider_id* already go to."""
    selection = resolve_for_repo(repo_id, repo_path, provider_override=provider_id)
    source = selection.base_url_source
    if not selection.base_url or not _same_url(url, selection.base_url):
        return False
    key, _ = resolve_api_key(provider_id, repo_path, base_url_source=source)
    try:
        guard_base_url(provider_id, selection.base_url, source, repo_path, key)
    except ValueError:
        return False
    return True


def _key_reason(provider_id: str, repo_path: str | None) -> str | None:
    """Why the key *provider_id* has keeps its address as it is, ``None`` without one."""
    label = PROVIDER_SPECS[provider_id].label
    key, source = resolve_api_key(provider_id, repo_path)
    source = source or ""
    if key and key == stored_key(provider_id) and not source.startswith("env:"):
        return (
            f"{label} already has an API key, so its address (base_url) can't be changed "
            "from here. Remove the key, set the address, then add the key again."
        )
    where = source.removeprefix("env:") if key else sdk_credential_var(provider_id)
    if not where:
        return None
    return f"{label} uses the key in {where}, so its address (base_url) can't be changed from here."


def _refuse_address(provider_id: str, repo_id: str | None, reason: str) -> NoReturn:
    spec = PROVIDER_SPECS[provider_id]
    if spec.base_url_envs:
        how = (
            f"set {spec.base_url_envs[0]} where the server starts"
            if repo_id is None
            else f"run `repowise config set {provider_id}.base_url <url>` in the repository"
        )
        reason = f"{reason} On the machine the server runs on, {how}."
    raise HTTPException(403, reason)


async def checked_base_url(
    request: Request,
    provider_id: str,
    url: str | None,
    repo_id: str | None,
    repo_path: str | None,
) -> Any:
    """The address to save for *provider_id*, by the one rule for every route that sets one.

    A caller on this machine may set any address its own network reaches. A
    server-wide credential may while the provider has no key, and a
    repository-scoped one may not. Clearing the address is open to all.
    ``None`` clears it, and ``UNSET`` means it is in use already, so there is
    nothing to save. Raises ``ValueError`` for an address nobody here may use
    and a 403 for a caller who may not set it. Which key then goes there is
    decided when a request is built (``guard_base_url``).
    """
    validated = validate_base_url(url)
    if validated is None:
        return None
    await enforce_base_url_ssrf(request, validated)
    if is_local_caller(request) or provider_id not in PROVIDER_SPECS:
        return validated
    if _in_use(provider_id, validated, repo_id, repo_path):
        return UNSET
    spec = PROVIDER_SPECS[provider_id]
    if not _is_server_wide(request):
        _refuse_address(
            provider_id,
            repo_id,
            f"This token covers single repositories, so it can't change the {spec.label} "
            "address (base_url). A token for the whole server can.",
        )
    if repo_id is None and spec.api_key_envs:
        _refuse_address(
            provider_id,
            repo_id,
            f"The {spec.label} address (base_url) every repository shares can't be changed from here.",
        )
    if reason := _key_reason(provider_id, repo_path):
        _refuse_address(provider_id, repo_id, reason)
    return validated
