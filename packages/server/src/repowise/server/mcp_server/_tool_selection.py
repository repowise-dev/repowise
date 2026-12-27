"""Server side of MCP tool selection: gather inputs, apply the result.

The pure rules live in :mod:`repowise.core.registry.tool_selection`. This
module reads their inputs from disk (the ``mcp.tools`` config override,
workspace mode, :class:`AvailabilityFacts`) and applies the resolved set to
the FastMCP instance.

The registry attaches *every* tool to the FastMCP instance the first time a
caller asks for the full surface (``mcp_server.ensure_full_surface``). A server
that boots through :func:`apply_tool_selection` attaches only the tools its
selection can enable (``candidate_tools``), so a narrowed profile imports
fewer tool modules. :func:`apply_tool_selection` then trims that set once, at boot, by removing the
deselected tools from the FastMCP tool manager, so raw MCP clients see the
surface as it stood when the server started. Each MCP session then sees that
set narrowed to its client's default profile (:func:`session_tool_names`) when
the configuration names no profile; tools outside it stay callable. Chat calls
:func:`selected_tool_entries` instead, which re-resolves on every turn. There
is no per-call cost, and the only schema edit is :func:`single_repo_schemas`.
"""

from __future__ import annotations

import inspect
import json
import logging
from collections.abc import Callable, Iterable, Sequence
from contextvars import ContextVar
from typing import Any

from repowise.core.registry import ToolEntry, mcp_tool_registry
from repowise.core.registry.tool_selection import (
    ALL,
    ALWAYS_LOAD_TOOLS,
    DEFERRED_SCHEMA_CLIENTS,
    PROFILES,
    AvailabilityFacts,
    candidate_tools,
    default_profile,
    is_delta,
    normalize_override,
    resolve_enabled_tools,
    split_profile,
)

_log = logging.getLogger("repowise.mcp")

# Snapshot of every tool registered on the server, captured once after the
# registry applies them and before any selection trims the live set. Selection
# rebuilds the advertised set from this snapshot, so it is idempotent and can
# re-add a tool a previous call removed (the FastMCP manager only supports
# removal, not re-registration).
_full_surface: dict[str, Any] | None = None
_selected_surface: tuple[bool, frozenset[str]] | None = None
# The inputs the boot selection resolved from, so each session can resolve its
# client's default from the same override, mode and facts.
_boot_inputs: tuple[bool, str | Sequence[str] | None, AvailabilityFacts] | None = None
# Tools whose tools/list entry carries the always-load hint (``mcp.always_load``),
# read once at boot like the surface. Empty leaves every entry untouched.
_always_load: frozenset[str] = frozenset()

#: Per-tool ``_meta`` key Claude Code reads to keep a tool's schema loaded
#: instead of deferring it behind tool search.
ALWAYS_LOAD_META_KEY = "anthropic/alwaysLoad"


def _ensure_registered() -> None:
    """Make sure every tool module has been imported before reading the registry.

    Tool modules import lazily (see ``mcp_server/__init__``), so the registry is
    empty until something asks for the full surface. Both public entry points
    here read ``mcp_tool_registry.entries()``, and both are imported directly by
    callers that never touch the server instance — the dashboard's ``/mcp``
    routes among them — so neither can assume registration already happened.
    """
    from repowise.server.mcp_server import ensure_full_surface

    ensure_full_surface()


def snapshot_full_surface(mcp: Any) -> None:
    """Record the complete registered tool set so selection can rebuild from it.

    Called once by ``ensure_full_surface``, right after the registry attaches
    every tool. Safe to call again; the first non-empty snapshot wins so a later
    call (after the set has been trimmed) cannot shrink the source of truth.
    """
    global _full_surface
    if _full_surface is not None:
        return
    manager = getattr(mcp, "_tool_manager", None)
    registered = getattr(manager, "_tools", None)
    if registered:
        _full_surface = dict(registered)


def extend_full_surface(definition: Any, entries: Iterable[ToolEntry]) -> None:
    """Add to the snapshot each of *entries* it lacks, built by *definition*.

    For a narrowed boot completed later (``mcp_server.ensure_full_surface``):
    the snapshot is what descriptions and chat read, so it gains the rest of
    the catalog, while the server's own tool list stays as it booted.
    """
    global _full_surface
    surface = _full_surface if _full_surface is not None else {}
    for entry in entries:
        # The server keeps the first tool registered under a name.
        if entry.name not in surface:
            surface[entry.name] = definition(entry)
    _full_surface = surface


def _read_repo_config(repo_path: str | None) -> dict[str, Any] | None:
    """``.repowise/config.yaml`` as a mapping; None when unreadable or no repo.

    A file that cannot be read or parsed logs a warning naming it, so a user
    whose ``mcp.tools`` or ``mcp.always_load`` did nothing can see why. Any
    other error is a bug and propagates.
    """
    if not repo_path:
        return None
    from repowise.core.repo_config import RepoConfigError, load_repo_config

    try:
        config = load_repo_config(repo_path)
    except (RepoConfigError, OSError) as exc:
        _log.warning("Ignoring the mcp settings in .repowise/config.yaml: %s", exc)
        return None
    return config


def _read_config_override(repo_path: str | None) -> str | Sequence[str] | None:
    """Read ``mcp.tools`` from ``.repowise/config.yaml`` if present."""
    config = _read_repo_config(repo_path)
    mcp_cfg = (config or {}).get("mcp") or {}
    return mcp_cfg.get("tools") if isinstance(mcp_cfg, dict) else None


def _read_always_load(repo_path: str | None) -> bool:
    """Read ``mcp.always_load`` from ``.repowise/config.yaml``; off when unreadable."""
    config = _read_repo_config(repo_path)
    if config is None:
        return False
    from repowise.core.settings import resolve

    resolved = resolve("mcp.always_load", config)
    if resolved.problem:
        _log.warning("Ignoring %s", resolved.problem)
    return bool(resolved.value)


def _is_workspace(repo_path: str | None) -> bool:
    """Whether the server serves *repo_path* in workspace mode.

    The rule the lifespan serves by (``_detect_workspace``, plus
    ``--no-workspace``), so the listed surface never offers workspace-only
    tools to a server that answers as a single repo.
    """
    if not repo_path:
        return False
    from repowise.server.mcp_server import _state

    if _state._force_single_repo:
        return False
    try:
        from repowise.server.mcp_server._server import _detect_workspace

        return _detect_workspace(repo_path)[0] is not None
    except Exception:
        _log.debug("Workspace detection failed during tool selection", exc_info=True)
        return False


def _availability_facts(repo_path: str | None) -> AvailabilityFacts:
    """Facts that ``available_when`` predicates read for *repo_path*.

    Chat calls this every turn, so it must stay cheap: no database queries.
    No registered tool gates on a fact yet, so there is nothing to compute;
    when one does, add its fact here from a cheap source (config, a file on
    disk) and extend :class:`AvailabilityFacts` to carry it.
    """
    return AvailabilityFacts()


def apply_tool_selection(
    mcp: Any,
    *,
    repo_path: str | None,
    override: str | Sequence[str] | None = None,
    defer: bool = False,
) -> set[str]:
    """Trim *mcp*'s registered tools to the resolved surface.

    Resolves the enabled set from the registry metadata, the workspace mode of
    ``repo_path``, and ``override`` (which falls back to the ``mcp.tools`` config
    block when not given on the CLI), then removes every registered tool that is
    not enabled. Returns the enabled set. Safe to call once per server boot.
    *defer* is ``ensure_surface``'s.
    """
    if override is None:
        override = _read_config_override(repo_path)

    is_workspace = _is_workspace(repo_path)
    # Import only the tools this selection can enable; the rest load if
    # something later asks for the whole catalog.
    from repowise.server.mcp_server import ensure_surface

    ensure_surface(candidate_tools(override, is_workspace=is_workspace), defer=defer)
    facts = _availability_facts(repo_path)
    enabled = resolve_enabled_tools(
        mcp_tool_registry.entries(),
        is_workspace=is_workspace,
        override=override,
        facts=facts,
    )
    global _selected_surface, _boot_inputs, _always_load
    _selected_surface = (is_workspace, frozenset(enabled))
    _boot_inputs = (is_workspace, override, facts)
    _always_load = ALWAYS_LOAD_TOOLS if _read_always_load(repo_path) else frozenset()

    manager = getattr(mcp, "_tool_manager", None)
    registered = getattr(manager, "_tools", None)
    if registered is None:
        return enabled

    # Rebuild from the full snapshot when available so selection is idempotent
    # and can restore a tool a prior call trimmed; otherwise fall back to
    # in-place removal of the currently-registered set.
    #
    # Sorted, because registration order is the order the tool modules were
    # imported in, and that is no longer fixed: tool modules import lazily, so
    # whichever consumer forces the surface first decides it (an HTTP app has
    # already pulled tool_risk in through routers/git.py; a stdio server has
    # not). The advertised order is what an agent reads top-down, so it should
    # not depend on the entry point. Name order is arbitrary but stable, and it
    # still puts get_answer first.
    source = _full_surface if _full_surface is not None else dict(registered)
    registered.clear()
    for name in sorted(source):
        if name in enabled:
            registered[name] = source[name]

    return enabled


def session_tool_names(client: str) -> frozenset[str] | None:
    """The tools one MCP session lists, for the agent slug of its client.

    The boot selection resolves with no client, which is the standard profile
    and a superset of every client default, so a session's set is that
    resolution redone for its client and kept inside what boot registered.
    ``None`` before any boot selection (nothing to narrow).
    """
    if _boot_inputs is None or _selected_surface is None:
        return None
    is_workspace, override, facts = _boot_inputs
    names = resolve_enabled_tools(
        mcp_tool_registry.entries(),
        is_workspace=is_workspace,
        override=override,
        facts=facts,
        client=client,
    )
    return frozenset(names) & _selected_surface[1]


#: Whether the session the running tool call serves lists a tool, the same
#: test its ``tools/list`` applied (``call_tool`` sets it); None outside an
#: MCP session: the CLI, a host serving the tools itself, tests.
call_listing: ContextVar[Callable[[str], bool] | None] = ContextVar(
    "repowise_mcp_call_listing", default=None
)


def tool_listed(name: str) -> bool:
    """Whether the session of the running call lists the tool *name*.

    A response names another tool only where the agent can call it: a hint to
    a tool its profile or credential leaves out (get_risk on the core profile)
    sends it to a call it cannot make. True outside a session.
    """
    listing = call_listing.get()
    return listing is None or listing(name)


def client_tool_names(
    repo_path: str | None, client: str, *, override: Sequence[str] | None = None
) -> set[str]:
    """The tools a server started for *repo_path* lists to *client*, an agent slug.

    For setup output, outside any running server: the same inputs the boot
    selection reads (``mcp.tools``, workspace mode, facts), resolved for one
    client, which is what :func:`session_tool_names` serves it. A per-entry
    ``repowise mcp --tools`` pin is not seen here. *override* replaces the
    configured ``mcp.tools``, so a caller can resolve a profile without its
    deltas.
    """
    _ensure_registered()
    return resolve_enabled_tools(
        mcp_tool_registry.entries(),
        is_workspace=_is_workspace(repo_path),
        override=_read_config_override(repo_path) if override is None else override,
        facts=_availability_facts(repo_path),
        client=client,
    )


def mark_always_loaded(tools: list[Any]) -> list[Any]:
    """*tools* (``mcp.types.Tool``) with the always-load hint on those configured.

    Only tools in the list are marked, so a tool the session does not serve is
    never touched; with the setting off the list comes back as given.
    """
    if not _always_load:
        return tools
    return [
        t.model_copy(update={"meta": {**(t.meta or {}), ALWAYS_LOAD_META_KEY: True}})
        if t.name in _always_load
        else t
        for t in tools
    ]


#: What a single-repo server lists for a ``repo`` argument whose description
#: offers ``"all"``: one repository has nothing to fan out over.
SINGLE_REPO_REPO_DESCRIPTION = "Usually omitted."


def without_repo_all(tool: Any) -> Any:
    """*tool* (``mcp.types.Tool``) with no ``repo="all"`` offer in its schema."""
    props = tool.inputSchema.get("properties") or {}
    repo = props.get("repo")
    if not isinstance(repo, dict) or '"all"' not in (repo.get("description") or ""):
        return tool
    repo = {**repo, "description": SINGLE_REPO_REPO_DESCRIPTION}
    schema = {**tool.inputSchema, "properties": {**props, "repo": repo}}
    return tool.model_copy(update={"inputSchema": schema})


def single_repo_schemas(tools: list[Any]) -> list[Any]:
    """*tools* without the ``repo="all"`` offer when this server serves one repository.

    A workspace server, or one with no boot selection, gets the list as given.
    """
    if _selected_surface is None or _selected_surface[0]:
        return tools
    return [without_repo_all(tool) for tool in tools]


def selected_tool_names(*, is_workspace: bool) -> set[str]:
    """Return the surface selected for this running server, or its default."""
    _ensure_registered()
    if _selected_surface is not None and _selected_surface[0] == is_workspace:
        return set(_selected_surface[1])
    return resolve_enabled_tools(mcp_tool_registry.entries(), is_workspace=is_workspace)


#: What each tool cannot serve on a server with no source (the repository's
#: files) and with no git history. ``"unavailable": True`` is a tool that has
#: nothing to answer with; it replies with the reason instead.
_NEEDS_SOURCE: dict[str, dict[str, Any]] = {
    "get_context": {"includes": ["references", "references+", "skeleton", "skeleton+"]},
    "get_symbol": {"arguments": ["context_lines", "depth"]},
}
_NEEDS_GIT: dict[str, dict[str, Any]] = {
    "get_change_risk": {"unavailable": True},
    "get_why": {"includes": ["history"]},
}


def capability_gaps(ctx: Any) -> dict[str, dict[str, Any]]:
    """``{tool: {"arguments", "includes"}}`` that *ctx* (a ``RepoContext``) cannot serve.

    Empty for a context with a checkout and git. A server that embeds the
    tools over a store alone reads its gaps here instead of keeping its own.
    """
    gaps: dict[str, dict[str, Any]] = {}
    tables = ([_NEEDS_SOURCE] if ctx.source is None else []) + ([] if ctx.git else [_NEEDS_GIT])
    for table in tables:
        for tool, gap in table.items():
            row = gaps.setdefault(tool, {"arguments": [], "includes": []})
            row["arguments"] = sorted({*row["arguments"], *gap.get("arguments", ())})
            row["includes"] = sorted({*row["includes"], *gap.get("includes", ())})
            if gap.get("unavailable"):
                row["unavailable"] = True
    return gaps


def selected_tool_entries(repo_path: str | None) -> list[ToolEntry]:
    """Return the configured MCP entries available to one repository.

    This is the shared selection seam for external MCP clients and in-product
    chat. It deliberately resolves from the live registry on every request so
    neither surface can grow a second catalog or retain a stale config view,
    and so ``available_when`` predicates are re-evaluated every chat turn.
    """
    _ensure_registered()
    entries = mcp_tool_registry.entries()
    enabled = resolve_enabled_tools(
        entries,
        is_workspace=_is_workspace(repo_path),
        override=_read_config_override(repo_path),
        facts=_availability_facts(repo_path),
    )
    return [
        entry
        for entry in sorted(entries, key=lambda item: (item.surface_order, item.name))
        if entry.name in enabled
    ]


def get_registered_tool(name: str) -> Any | None:
    """Return FastMCP's generated tool contract for a registry entry."""
    _ensure_registered()
    return (_full_surface or {}).get(name)


def _tool_description(name: str, fn: Any | None = None) -> str:
    """One-line description for a tool, from its registered FastMCP schema."""
    tool = (_full_surface or {}).get(name)
    desc = getattr(tool, "description", "") or ""
    if not desc and fn is not None:
        desc = inspect.getdoc(fn) or ""
    return desc.strip().split("\n", 1)[0].strip()


def registry_tool_rows(entries: Iterable[ToolEntry] | None = None) -> list[dict[str, Any]]:
    """Mode-independent tool catalog derived only from registry metadata."""
    _ensure_registered()
    catalog = list(entries) if entries is not None else mcp_tool_registry.entries()
    single_default = resolve_enabled_tools(catalog, is_workspace=False)
    workspace_default = resolve_enabled_tools(catalog, is_workspace=True)
    return [
        {
            "name": entry.name,
            "description": _tool_description(entry.name, entry.fn),
            "tier": entry.tier,
            "default_single_repo": entry.name in single_default,
            "default_workspace": entry.name in workspace_default,
            "eligible_single_repo": not entry.requires_workspace,
            "eligible_workspace": True,
            "requires_workspace": entry.requires_workspace,
            "recipes": [
                {
                    "name": recipe.name,
                    "call": recipe.call,
                    "requires": list(recipe.requires),
                }
                for recipe in entry.recipes
            ],
            "artifact_type": entry.artifact_type,
            "presentation": entry.presentation,
            "safety": entry.safety,
            "evidence_basis": entry.evidence_basis,
        }
        for entry in sorted(catalog, key=lambda item: (item.surface_order, item.name))
    ]


def describe_tool_surface(repo_path: str | None) -> dict[str, Any]:
    """Describe the configurable tool surface for a repo (for the settings UI).

    Returns ``is_workspace``, the raw ``override`` currently in config, and one
    row per registered tool with its name, one-line description, and the flags a
    UI needs to render and edit the selection: ``default`` (in the curated
    default set for this mode), ``requires_workspace``, ``eligible`` (usable in
    this mode for this repo), and ``enabled`` (in the currently-resolved surface).
    """
    _ensure_registered()

    entries = mcp_tool_registry.entries()
    is_workspace = _is_workspace(repo_path)
    override = _read_config_override(repo_path)
    facts = _availability_facts(repo_path)

    def resolve(value: str | Sequence[str] | None) -> set[str]:
        return resolve_enabled_tools(
            entries, is_workspace=is_workspace, override=value, facts=facts
        )

    default_surface = resolve(None)
    enabled = resolve(override)
    # "all" is exactly the usable set: right mode and predicate satisfied.
    eligible = resolve(ALL)

    rows = registry_tool_rows(entries)
    tools = [
        {
            **row,
            "default": row["name"] in default_surface,
            "eligible": row["name"] in eligible,
            "enabled": row["name"] in enabled,
            "schema_tokens": schema_tokens(row["name"]),
        }
        for row in rows
    ]
    return {
        "is_workspace": is_workspace,
        "override": list(override) if isinstance(override, (list, tuple)) else override,
        "profile": split_profile(normalize_override(override))[0],
        "profiles": {name: sorted(resolve(name)) for name in PROFILES},
        "tools": tools,
        "command": _config_command(override),
    }


def _config_command(override: str | Sequence[str] | None) -> str:
    """The ``repowise config`` command that leaves ``mcp.tools`` at *override*."""
    from repowise.core.settings.views import set_command

    tokens = normalize_override(override)
    return set_command("mcp.tools", tokens) if tokens else "repowise config reset mcp.tools"


def client_tool_surface(repo_path: str | None, client: str) -> dict[str, Any]:
    """What one client lists for a repo: its profile, tool names and always-load state.

    *client* is an agent slug (``claude_code``). ``profile`` is ``None`` when
    ``mcp.tools`` is an exact list of names; ``always_load`` is ``None`` for a
    client that loads every schema up front, where the setting does nothing.
    """
    _ensure_registered()
    override = _read_config_override(repo_path)
    tokens = normalize_override(override)
    named, rest = split_profile(tokens)
    names = resolve_enabled_tools(
        mcp_tool_registry.entries(),
        is_workspace=_is_workspace(repo_path),
        override=override,
        facts=_availability_facts(repo_path),
        client=client,
    )
    # A list of unknown names is not in force: the client's default is.
    exact = named is None and not is_delta(rest) and set(names) <= set(rest)
    return {
        "profile": None if exact else named or default_profile(client),
        "tools": sorted(names),
        "always_load": (
            _read_always_load(repo_path) if client in DEFERRED_SCHEMA_CLIENTS else None
        ),
    }


def schema_tokens(name: str) -> int:
    """About how many tokens a client that loads schemas up front pays for *name*.

    The compact JSON of what ``tools/list`` sends for it, at four characters a
    token: an estimate for comparing tools, not a tokenizer count.
    """
    tool = (_full_surface or {}).get(name)
    if tool is None:
        return 0
    listed = {
        "name": tool.name,
        "description": tool.description,
        "inputSchema": tool.parameters,
    }
    return len(json.dumps(listed, separators=(",", ":"))) // 4


def set_tool_override(repo_path: str, tools: str | list[str] | None) -> None:
    """Persist the ``mcp.tools`` override into ``.repowise/config.yaml``.

    A running server keeps the surface it started with; the change applies
    when it next starts. A falsy/empty ``tools`` clears the override (the repo falls back to the
    default surface); the ``mcp`` block is removed when it becomes empty so the
    file stays clean. Other config keys are preserved.
    """
    from repowise.core.repo_config import load_repo_config, save_repo_config

    config = load_repo_config(repo_path)
    mcp_cfg = config.get("mcp")
    if not isinstance(mcp_cfg, dict):
        mcp_cfg = {}

    if tools:
        mcp_cfg["tools"] = tools
    else:
        mcp_cfg.pop("tools", None)

    if mcp_cfg:
        config["mcp"] = mcp_cfg
    else:
        config.pop("mcp", None)

    save_repo_config(repo_path, config)
