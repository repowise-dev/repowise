"""The workspace member a repo-less MCP call answers about.

One shared HTTP daemon serves clients from many member repos. A call without
``repo`` answers about, in order: the member the streamable HTTP server URL's
``?repo=`` names, the member the client's MCP roots name, else the configured
default, and then ``_meta.default_repo_note`` says so on a shared HTTP daemon.
A stdio server is launched per client, so its default is already the client's
member; roots still win there, with no note.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import weakref
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from urllib.request import url2pathname

from repowise.core.git_head import CheckoutMatch
from repowise.core.workspace.registry import caller_alias
from repowise.server.mcp_server import _checkout, _state

_log = logging.getLogger("repowise.mcp")

# The first repo-less call of a session waits this long for a client that never answers.
_ROOTS_TIMEOUT_S = 2.0


@dataclass(frozen=True)
class Binding:
    """Who a repo-less call answers about.

    ``alias`` None is the configured default. ``checkout`` is the caller's other
    git worktree of the member, None for the member's own checkout. ``reason``
    says why the answer may not be the caller's repo; it is set only where a
    note helps (a shared daemon serving several members).
    """

    alias: str | None
    checkout: Path | None = None
    reason: str | None = None


_BINDING: ContextVar[Binding | None] = ContextVar("_repowise_caller_binding", default=None)


def current() -> Binding | None:
    return _BINDING.get()


def bind(binding: Binding | None) -> tuple[Any, Any]:
    """Bind the call's binding and the registry's caller alias; returns the tokens to unbind."""
    return _BINDING.set(binding), caller_alias.set(binding.alias if binding is not None else None)


def unbind(tokens: tuple[Any, Any]) -> None:
    _BINDING.reset(tokens[0])
    caller_alias.reset(tokens[1])


# The members the client's roots fall in, in root order; or why the client gave none.
_Roots = dict[str, CheckoutMatch] | str


# The list_changed handler gets no session, so a change re-asks every session:
# an entry cached under an older generation is a miss.
_generation = 0
_session_roots: weakref.WeakKeyDictionary[Any, tuple[int, _Roots]] = weakref.WeakKeyDictionary()


async def roots_changed(_notification: Any) -> None:
    global _generation
    _generation += 1


async def caller_binding(
    request_context: Any, registry: Any, readable: Callable[[str], bool] | None = None
) -> Binding:
    """The binding for the tool call in *request_context*.

    *readable*, when given, says whether the caller may read an alias; a root
    in a repo it may not read is skipped. Raises ``ToolError`` for a ``?repo=``
    that names no member, or one it may not read: a server URL mistake must not
    quietly answer about another repo.
    """
    from mcp.server.fastmcp.exceptions import ToolError  # lazy: _meta imports this module

    request = request_context.request
    value = getattr(request, "query_params", {}).get("repo")
    if value:
        alias, checkout = None, None
        matched = registry.match_checkout(value)
        if matched is not None:
            alias, match = matched
            checkout = None if match.same_checkout else match.checkout
        else:
            # RuntimeError: a symlink loop before 3.13; its text must not reach the client.
            with contextlib.suppress(OSError, RuntimeError, ValueError):
                alias = registry.resolve_repo_param(value)
        if isinstance(alias, list):
            raise ToolError("Fix the server URL's ?repo=: it must name one repo, not 'all'.")
        # No alias list, and one answer for unknown and unreadable: neither may
        # show a scoped credential which repos exist.
        if alias is None or (readable is not None and not readable(alias)):
            raise ToolError(
                f"Fix the server URL's ?repo=: '{value}' is not a repo you can read in the "
                "server's .repowise-workspace.yaml."
            )
        return Binding(alias, checkout)
    session = request_context.session
    generation = _generation
    cached = _session_roots.get(session)
    if cached is not None and cached[0] == generation:
        roots = cached[1]
    else:
        roots, settled = await _client_roots(session, request_context.request_id, registry)
        # Stored under the generation it started in, so a change during the ask still misses.
        # A failed ask is not stored: the next call asks again.
        if settled:
            _session_roots[session] = (generation, roots)
    # stdio has no request, and its default is already the member it was launched for.
    shared = request is not None and len(registry.get_all_aliases()) > 1
    # Filtered per call, not cached: the credential's scope may change within a session.
    return _pick(roots, readable, shared, registry)


async def _client_roots(session: Any, request_id: Any, registry: Any) -> tuple[_Roots, bool]:
    """The members the client's roots name, and False when the client did not answer."""
    from mcp.shared.message import ServerMessageMetadata
    from mcp.types import (
        ClientCapabilities,
        ListRootsRequest,
        ListRootsResult,
        RootsCapability,
        ServerRequest,
    )

    # A stateless HTTP session (and protocol 2026-07-28) has no client params, so this is False.
    if not session.check_client_capability(ClientCapabilities(roots=RootsCapability())):
        return "the client declares no MCP roots", True
    try:
        # Tied to the tool call, so streamable HTTP sends it on that call's
        # stream; session.list_roots() would need the client's optional GET stream.
        ask = session.send_request(
            ServerRequest(ListRootsRequest()),
            ListRootsResult,
            metadata=ServerMessageMetadata(related_request_id=request_id),
        )
        result = await asyncio.wait_for(ask, _ROOTS_TIMEOUT_S)
    except Exception:
        _log.debug("repowise MCP: could not read client roots", exc_info=True)
        return "the client did not answer roots/list", False
    members: dict[str, CheckoutMatch] = {}
    for root in result.roots:
        # The MCP schema makes every root a file:// URI. VS Code sends a drive as
        # c%3A, which Windows' url2pathname only reads as a drive undecoded.
        uri_path = urlparse(str(root.uri)).path.replace("%3A", ":").replace("%3a", ":")
        try:
            path = url2pathname(uri_path)
        except OSError:  # e.g. Windows' "Bad URL" for file:///a:b:c
            continue
        matched = registry.match_checkout(path)
        if matched is not None:
            members.setdefault(matched[0], matched[1])
    return members, True


def _worktree(alias: str, match: CheckoutMatch, registry: Any) -> Path | None:
    """*match*'s worktree of *alias*, None for the member's own checkout.

    Matched again per call: a cached worktree may since be removed, or another repo's.
    """
    if match.same_checkout:
        return None
    again = registry.match_checkout(str(match.checkout))
    if again is None or again[0] != alias or again[1].same_checkout:
        return None
    return again[1].checkout


def _pick(
    roots: _Roots, readable: Callable[[str], bool] | None, shared: bool, registry: Any
) -> Binding:
    """The first readable member *roots* name, else the default with the reason."""
    if isinstance(roots, str):
        reason = roots
    else:
        members = [alias for alias in roots if readable is None or readable(alias)]
        if members:
            reason = None
            if shared and len(members) > 1:
                reason = f"the client roots span {', '.join(members)} and the first was used"
            return Binding(members[0], _worktree(members[0], roots[members[0]], registry), reason)
        # One reason for no member and no readable one: a scoped credential must
        # not learn which of its roots are workspace repos.
        reason = "no client root is inside a workspace repo you can read"
    return Binding(None, reason=reason if shared else None)


def repo_less_repo() -> str | None:
    """The ``repo`` a repo-less call resolves: the caller's worktree, else None (the default)."""
    binding = _BINDING.get()
    # The worktree path is served like an explicit repo=<that path>.
    return str(binding.checkout) if binding is not None and binding.checkout is not None else None


def default_repo_note_meta() -> dict[str, str]:
    """``default_repo_note`` when this call answered a repo-less call by fallback."""
    binding = _BINDING.get()
    registry = _state._registry
    if binding is None or binding.reason is None or registry is None:
        return {}
    if not _checkout.default_used():
        return {}
    return {
        "default_repo_note": (
            f"Answered about '{registry.get_default_alias()}' because {binding.reason}. "
            "For another repo pass repo=<alias>, or add ?repo=<alias> to the "
            "streamable HTTP server URL."
        )
    }
