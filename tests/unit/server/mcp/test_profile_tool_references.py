"""What a client is told names only tools its profile lists.

Cursor and other clients that load every schema get the core profile, so a
tool description or a response hint that sends them to get_risk or get_health
asks for a call they cannot make. A description may name a tool outside the
profile only as "<tool> if listed"; a response hint is dropped or rerouted
where its tool is not listed (``_tool_selection.tool_listed``).
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from repowise.core.registry import mcp_tool_registry
from repowise.core.registry.tool_selection import (
    CORE_TOOLS,
    LEAN_TOOLS,
    PROFILES,
    resolve_enabled_tools,
)
from repowise.server.mcp_server import _tool_selection, tool_definitions


def _all_tool_names() -> set[str]:
    tool_definitions([])  # registers every tool module
    return {entry.name for entry in mcp_tool_registry.entries()}


def _named_unlisted(text: str, served: set[str], names: set[str]) -> list[str]:
    """Tools in *text* outside *served* that are not named as "<tool> if listed"."""
    pattern = re.compile(r"\b(" + "|".join(sorted(names, key=len, reverse=True)) + r")\b")
    return [
        m.group(1)
        for m in pattern.finditer(text)
        if m.group(1) not in served and not re.match(r"(?:``|`)? if listed\b", text[m.end() :])
    ]


@pytest.mark.parametrize("no_checkout", [False, True], ids=["checkout", "no_checkout"])
@pytest.mark.parametrize("workspace", [False, True], ids=["single", "workspace"])
@pytest.mark.parametrize("profile", PROFILES)
def test_no_description_names_a_tool_its_profile_does_not_list(
    profile: str, workspace: bool, no_checkout: bool
) -> None:
    names = _all_tool_names()
    served = resolve_enabled_tools(
        mcp_tool_registry.entries(), is_workspace=workspace, override=[profile], facts=None
    )
    for tool in tool_definitions(served, workspace=workspace, no_checkout=no_checkout):
        text = tool["description"] + json.dumps(tool["inputSchema"])
        assert not _named_unlisted(text, set(served), names), (profile, tool["name"])


def test_the_conditional_wording_is_what_the_check_accepts() -> None:
    names = {"get_risk", "get_context"}
    assert _named_unlisted("either risk cue means get_risk.", {"get_context"}, names)
    assert not _named_unlisted("either risk cue means get_risk if listed.", {"get_context"}, names)
    assert not _named_unlisted("use ``get_risk`` if listed.", {"get_context"}, names)


@pytest.fixture
def listing():
    """Serve the rest of the test as a call from a session listed the names given."""
    tokens = []

    def _listing(names: frozenset[str]) -> None:
        tokens.append(_tool_selection.call_listing.set(lambda name: name in names))

    yield _listing
    for token in reversed(tokens):
        _tool_selection.call_listing.reset(token)


@pytest.fixture
def core_session(listing: Any) -> None:
    listing(CORE_TOOLS)


def test_every_tool_counts_as_listed_outside_a_session() -> None:
    assert _tool_selection.call_listing.get() is None
    assert _tool_selection.tool_listed("get_health")


def test_a_core_session_lists_only_the_core_tools(core_session: None) -> None:
    assert _tool_selection.tool_listed("get_context")
    assert not _tool_selection.tool_listed("get_risk")
    assert not _tool_selection.tool_listed("get_health")


def test_the_listing_reads_the_profile_then_the_credential(monkeypatch: Any) -> None:
    """The same test ``tools/list`` applies: a tool the credential may not run is not listed."""
    from repowise.server import auth
    from repowise.server.mcp_server import _http_auth, _server

    monkeypatch.setattr(_server._RepowiseMCP, "_client_slug", lambda self: "cursor")
    monkeypatch.setattr(_tool_selection, "session_tool_names", lambda _client: None)
    monkeypatch.setattr(auth, "get_authorizer", lambda: None)
    monkeypatch.setattr(_http_auth, "tool_allowed", lambda _p, name, _a=None: name != "get_why")
    listed = _server.mcp._listing(object())
    assert listed("get_answer")
    assert not listed("get_why")

    monkeypatch.setattr(_tool_selection, "session_tool_names", lambda _client: CORE_TOOLS)
    listed = _server.mcp._listing(None)
    assert listed("get_why")
    assert not listed("get_health")


@pytest.mark.asyncio
async def test_a_call_resets_its_listing_even_when_it_raises(monkeypatch: Any) -> None:
    from repowise.server.mcp_server import _server

    monkeypatch.setattr(_server._RepowiseMCP, "_client_slug", lambda self: "cursor")
    monkeypatch.setattr(_tool_selection, "session_tool_names", lambda _client: CORE_TOOLS)
    seen: list[bool] = []

    async def _authorized_call(self, principal, name, arguments, tool):
        seen.append(_tool_selection.tool_listed("get_risk"))
        raise RuntimeError("tool failed")

    monkeypatch.setattr(_server._RepowiseMCP, "_authorized_call", _authorized_call)
    with pytest.raises(RuntimeError):
        await _server.mcp.call_tool("get_context", {"targets": ["a.py"]})
    assert seen == [False]
    assert _tool_selection.call_listing.get() is None


def test_get_why_reroutes_a_risk_question_without_get_risk(core_session: None) -> None:
    from repowise.server.mcp_server._why_relevance import redirect_for

    assert redirect_for("is it safe to change the parser?")["try_instead"] == ["get_context"]


def test_get_why_keeps_get_risk_where_it_is_listed() -> None:
    from repowise.server.mcp_server._why_relevance import redirect_for

    assert redirect_for("is it safe to change the parser?")["try_instead"] == ["get_risk"]


def test_an_unknown_repo_is_not_sent_to_list_repos_it_cannot_call(core_session: None) -> None:
    from repowise.server.mcp_server._failure_shield import _shape_unknown_repo

    remedy = _shape_unknown_repo(LookupError("Repository not found: x"))["remedy"]
    assert "list_repos" not in remedy
    assert remedy == "Omit the 'repo' argument to use the default repository."


def test_a_workspace_session_is_sent_to_list_repos(listing: Any) -> None:
    from repowise.server.mcp_server._failure_shield import _shape_unknown_repo

    listing(CORE_TOOLS | {"list_repos"})
    remedy = _shape_unknown_repo(LookupError("Repository not found: x"))["remedy"]
    assert remedy.startswith("Call list_repos")


def test_get_answer_blocks_point_at_get_health_only_where_listed(core_session: None) -> None:
    from repowise.server.mcp_server.tool_answer import errors, measured

    assert "more" not in measured._block([])
    found = {"runs": []}
    assert "more" not in errors.errors_block(found, [], {})


def test_get_answer_blocks_keep_their_more_outside_a_session() -> None:
    from repowise.server.mcp_server.tool_answer import errors, measured

    assert measured._block([])["more"] == 'get_health(include=["performance"])'
    assert errors.errors_block({"runs": []}, [], {})["more"] == 'get_health(include=["errors"])'


def test_the_pr_directive_names_the_cli_where_get_change_risk_is_not_listed(
    listing: Any,
) -> None:
    from repowise.server.mcp_server.tool_risk.directives_pr import next_calls

    listing(LEAN_TOOLS)
    (diff,) = next_calls([])
    assert diff["mcp"] is None
    assert "tool" not in diff
    assert diff["cli"] == "repowise risk"


@pytest.mark.asyncio
async def test_a_call_runs_as_its_clients_session(tmp_path: Any, monkeypatch: Any) -> None:
    """A Cursor session's call reads the core profile its tools/list showed."""
    from mcp.shared.memory import create_connected_server_and_client_session
    from mcp.types import Implementation

    from repowise.server.mcp_server import _server, _state, create_mcp_server, mcp

    monkeypatch.setattr(_tool_selection, "_is_workspace", lambda _path: False)
    monkeypatch.setattr(_server, "_has_index", lambda *_a, **_k: True)
    for name, value in list(vars(_state).items()):
        if name.startswith("_") and not name.startswith("__") and not callable(value):
            monkeypatch.setattr(_state, name, value)
    monkeypatch.setattr(mcp._mcp_server, "instructions", mcp.instructions)
    monkeypatch.setattr(_server, "_client_instructions", _server._client_instructions)
    seen: dict[str, Any] = {}

    async def _authorized_call(self, principal, name, arguments, tool):
        seen["get_risk"] = _tool_selection.tool_listed("get_risk")
        seen["get_context"] = _tool_selection.tool_listed("get_context")
        return []

    monkeypatch.setattr(_server._RepowiseMCP, "_authorized_call", _authorized_call)
    try:
        server = create_mcp_server(str(tmp_path), tools=None)
        async with create_connected_server_and_client_session(
            server._mcp_server, client_info=Implementation(name="cursor-vscode", version="1")
        ) as session:
            await session.call_tool("get_context", {"targets": ["a.py"]})
    finally:
        if _tool_selection._full_surface is not None:
            mcp._tool_manager._tools = dict(_tool_selection._full_surface)
        _tool_selection._selected_surface = None
        _tool_selection._boot_inputs = None
    assert seen == {"get_risk": False, "get_context": True}


@pytest.mark.asyncio
async def test_a_module_card_points_at_get_health_only_where_listed(core_session: None) -> None:
    from repowise.server.mcp_server.tool_context.signals import _resolve_health

    out: dict[str, Any] = {}
    await _resolve_health(None, None, "src/auth", "module", out)  # type: ignore[arg-type]
    assert out == {"health": None}


def test_get_why_names_no_tool_the_session_lacks(listing: Any) -> None:
    from repowise.server.mcp_server._why_relevance import redirect_for

    listing(frozenset({"get_why"}))
    assert redirect_for("is it safe to change the parser?")["try_instead"] == []
