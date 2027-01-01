"""``repowise agents`` — wire repowise into the agents on this machine.

A noun group, following ``repowise hook``, rather than a top-level verb that
would compete with ``init`` for meaning. ``init`` is still the front door and
still sets agents up as part of a first run; this group is for the cases that
come after it — adding an agent you installed later, removing one, refreshing
a config after an upgrade, or printing a snippet for a host repowise does not
write files for at all.

Two contracts worth reading before editing:

**``--format json`` is on every subcommand, including the ones that write.**
``doctor`` made json incompatible with ``--repair``, which is right for a
diagnostic and wrong here: the whole point of a wiring command is that an agent
can run it and read back what changed. ``WriteResult``'s action enum is already
that payload, so there is nothing to invent.

**One payload, two renderers.** Every subcommand builds a dict and then either
prints a table *from that dict* or emits it. Never a second projection assembled
for the table alone. A trimmed projection has two silent failure modes — a key
dropped, and a key kept that nothing prints — and only the first is visible to a
test that checks the projection by itself.
"""

from __future__ import annotations

import contextlib
import sys
from pathlib import Path
from typing import Any

import click

from repowise.cli.agent_targets.registry import default_selection, describe_agents
from repowise.cli.agent_targets.types import FileAction
from repowise.cli.helpers import console, resolve_command_target
from repowise.cli.output import emit_json, format_option, notice_console

#: ``--target`` accepts these alongside a comma-separated list of ids.
_TARGET_KEYWORDS = "auto, all, none"


# ---------------------------------------------------------------------------
# Shared resolution
# ---------------------------------------------------------------------------


def _repo_path(path: str | None, fmt: str) -> Path:
    """The repo these subcommands act on.

    Single-repo only, deliberately. ``agents add --workspace`` would have to
    decide whether a user-scope MCP registration means the workspace root or
    each member repo, and there is exactly one global ``repowise`` entry to
    point somewhere. Workspace support is worth having when someone asks for it
    with a concrete answer to that question.
    """
    target = resolve_command_target(path=path, workspace_flag=False, no_workspace_flag=True)
    target.notice(notice_console(fmt), command="agents")
    assert target.repo_path is not None
    return target.repo_path


def _scopes_for(target: Any, scope: str) -> list[Any]:
    """Which scopes to act on for *target*, honouring what it supports."""
    from repowise.cli.agent_targets.types import Scope

    wanted = [Scope.PROJECT, Scope.USER] if scope == "both" else [Scope(scope)]
    return [s for s in wanted if target.supports_scope(s)]


def _resolve_targets(target_flag: str, repo_path: Path) -> list[Any]:
    from repowise.cli.agent_targets.registry import resolve_target_flag

    try:
        return resolve_target_flag(target_flag, repo_path)
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc


def _can_prompt(target_flag: str | None, yes: bool) -> bool:
    """The interactive gate: a TTY **and** no ``--target``, never a TTY alone.

    An explicit ``--target`` is already an answer to the question the prompt
    asks, so asking again is at best noise and at worst a block. And an agent
    driving this under a pty reports a TTY it cannot answer from, which is why
    ``isatty`` is the last condition rather than the only one — the prompt
    itself treats EOF as "not interactive" and falls through to the defaults.
    """
    if target_flag is not None or yes:
        return False
    try:
        return sys.stdin.isatty()
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Payload construction — the single source both renderers read
# ---------------------------------------------------------------------------


def _write_payload(
    action: str,
    repo_path: Path,
    targets: list[Any],
    scope: str,
    *,
    remove: bool,
    refresh_only: bool = False,
) -> dict:
    """Run the installs (or uninstalls) and return the record of what happened.

    Built here, at the site that holds the ``WriteResult``, rather than
    re-derived by a renderer.

    ``skips`` records every scope that was deliberately left alone and why —
    per scope, not per agent, because all three reasons are scope-shaped:

    * A **host-managed install already present**. The duplicate this prevents is
      the *user-scope* one: the plugin registers an MCP server and hooks for the
      whole machine. It says nothing about the repo-shared ``.mcp.json``, which
      is a committed file other contributors' checkouts read and which the
      plugin does not write. Standing down for the whole target suppressed that
      file too, so a plugin user's ``agents add`` wrote nothing at all.
    * ``REPOWISE_SKIP_EDITOR_SETUP``, which is about the global config only.
    * ``refresh``, which must not create a registration that did not exist. A
      target wired project-scope only must not have its user-scope config
      written, or ``doctor --repair`` buys a global config write with a local
      detection.
    """
    from repowise.cli.agent_targets.registry import removing
    from repowise.cli.editor_setup import is_editor_setup_disabled

    user_scope_disabled = is_editor_setup_disabled()

    # Declared for the whole batch, before the first uninstall runs. A file two
    # agents share is kept on behalf of an agent that is staying, never on
    # behalf of one this same command is also removing -- which otherwise
    # deadlocks `--target=all` on AGENTS.md and tells the user to remove an
    # agent they just removed.
    with removing(t.id for t in targets) if remove else contextlib.nullcontext():
        agents = _run_writes(
            targets,
            repo_path,
            scope,
            remove=remove,
            refresh_only=refresh_only,
            user_scope_disabled=user_scope_disabled,
        )

    changed = any(
        f["action"] in ("created", "updated", "removed")
        for agent in agents
        for write in agent["writes"].values()
        for f in write["files"]
    )
    return {
        "action": action,
        "repo": str(repo_path),
        "scope": scope,
        "changed": changed,
        "agents": agents,
    }


def _run_writes(
    targets: list[Any],
    repo_path: Path,
    scope: str,
    *,
    remove: bool,
    refresh_only: bool,
    user_scope_disabled: bool,
) -> list[dict]:
    """The per-target loop of :func:`_write_payload`. See its docstring."""
    from repowise.cli.agent_targets.registry import select_install_method
    from repowise.cli.agent_targets.types import FileAction, InstallOptions, Scope

    agents: list[dict] = []
    for target in targets:
        registrations = list(target.detect(repo_path))
        wired_scopes = {r.scope for r in registrations}
        # Which scopes a host already covers, read off the registrations rather
        # than assumed to be the user one. Claude Code's detection genuinely
        # models a project-scoped plugin, and hard-coding USER put the skip on
        # the wrong scope in both directions for that machine: a duplicate
        # write where the plugin does cover, and a skip with a false reason
        # where it does not.
        host_scopes = {
            r.scope
            for r in registrations
            for method in target.methods
            if method.id == r.method and method.managed_by == "host"
        }
        method = None if remove else select_install_method(target, [])

        entry: dict = {
            "id": target.id,
            "display_name": target.display_name,
            "method": method.id if method is not None else None,
            "skips": {},
            "writes": {},
        }

        for target_scope in _scopes_for(target, scope):
            reason = None
            if target_scope is Scope.USER and user_scope_disabled:
                reason = "REPOWISE_SKIP_EDITOR_SETUP is set"
            elif not remove and target_scope in host_scopes:
                reason = "a host-managed install already covers this scope"
            elif refresh_only and target_scope not in wired_scopes:
                reason = "nothing wired here, and refresh adds nothing"
            if reason is not None:
                entry["skips"][target_scope.value] = reason
                continue

            if remove:
                result = target.uninstall(target_scope, repo_path=repo_path)
            else:
                # `add` is the explicit way to move a user-level entry that
                # serves another repo; `refresh` (and doctor --repair) keep it.
                options = InstallOptions(retarget=not refresh_only)
                result = target.install(target_scope, options, repo_path=repo_path)
                wrote = any(
                    f.action in (FileAction.CREATED, FileAction.UPDATED) for f in result.files
                )
                if host_scopes and wrote:
                    # Writing a scope the host does not cover is right — the
                    # repo file is for other contributors' checkouts — but this
                    # machine now loads repowise from both, so say so instead of
                    # quietly handing them the duplicate the skip above avoids.
                    # Gated on a write, not ``changed``: a retired entry is a
                    # change too, and after it nothing loads from both.
                    result.note(
                        f"{target.display_name} also has a host-managed install, so this "
                        "machine will load repowise from both. The file is written for "
                        "contributors who do not have the plugin."
                    )
            entry["writes"][target_scope.value] = result.as_dict()
        agents.append(entry)

    return agents


# ---------------------------------------------------------------------------
# Renderers
# ---------------------------------------------------------------------------


def _render_list(payload: dict) -> None:
    from rich.table import Table

    table = Table(title="Agent integrations")
    table.add_column("Agent", style="cyan")
    table.add_column("Tier")
    table.add_column("Status")
    table.add_column("Wired")

    for row in payload["agents"]:
        registrations = row["registrations"]
        if registrations:
            status = "[green]configured[/green]"
            if len(registrations) > 1:
                status = f"[yellow]configured x{len(registrations)}[/yellow]"
        elif row["present"]:
            status = "[dim]installed, not configured[/dim]"
        else:
            status = "[dim]not detected[/dim]"
        wired = ", ".join(f"{r['method']}/{r['scope']}" for r in registrations) or "-"
        table.add_row(row["id"], row["tier"], status, wired)

    console.print(table)
    if any(len(row["registrations"]) > 1 for row in payload["agents"]):
        console.print(
            "[dim]An agent wired more than once loads repowise more than once. "
            "See [bold]repowise doctor[/bold].[/dim]"
        )
    console.print("[dim]Add or remove with [bold]repowise agents add --target=<id>[/bold].[/dim]")


def _render_writes(payload: dict) -> None:
    from rich.table import Table

    verb = "Removed" if payload["action"] == "remove" else "Wired"
    table = Table(title=f"{verb} agent integrations")
    table.add_column("Agent", style="cyan")
    table.add_column("Scope")
    table.add_column("Action")
    table.add_column("File")

    for agent in payload["agents"]:
        for scope, write in agent["writes"].items():
            for entry in write["files"]:
                # The reason rides on the row rather than in the notes block
                # below the table. A bare "kept" is indistinguishable from a
                # bug: the user asked for a file to go, it is still there, and
                # the row says nothing about whether that was deliberate. Only
                # three targets ever emitted a note, so for the other three the
                # answer was invisible.
                file_cell = entry["path"]
                if entry.get("reason"):
                    file_cell = f"{entry['path']}\n[dim]{entry['reason']}[/dim]"
                elif entry["action"] == FileAction.KEPT.value:
                    file_cell = f"{entry['path']}\n[dim]no reason recorded[/dim]"
                table.add_row(agent["id"], scope, entry["action"], file_cell)
        # Every skip gets its own row. Folding them into one "skipped" line
        # per agent hid the reason whenever a second scope had written
        # something, which is the common case rather than the edge one.
        for scope, reason in agent["skips"].items():
            table.add_row(agent["id"], scope, "[dim]skipped[/dim]", f"[dim]{reason}[/dim]")
        if not agent["writes"] and not agent["skips"]:
            table.add_row(agent["id"], "-", "[dim]nothing to do[/dim]", "no config at this scope")

    console.print(table)
    # The same note can come back from more than one scope for one target
    # (Kiro's MCP reminder is emitted by both the project and user install).
    # It is one thing left for the user to do, so print it once; different
    # notes all print, in the order they came.
    printed: set[str] = set()
    for agent in payload["agents"]:
        for write in agent["writes"].values():
            for note in write["notes"]:
                if note in printed:
                    continue
                printed.add(note)
                console.print(f"  [yellow]{note}[/yellow]")
    if not payload["changed"]:
        console.print("[dim]Everything was already up to date.[/dim]")


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


@click.group("agents", invoke_without_command=True)
@format_option(help="Output format. json reports what changed, including for writes.")
@click.pass_context
def agents_group(ctx: click.Context, fmt: str) -> None:
    """List and manage the agent integrations repowise can wire up.

    With no subcommand, lists every known agent for the current repo: its
    support tier, whether it looks installed, and every place it is currently
    wired to repowise.

    The group takes no path argument, unlike its subcommands. A group with an
    optional positional cannot tell a repo path from a subcommand name — Click
    binds ``repowise agents add`` with ``add`` as the path and then reports no
    such command. The listing runs against the current directory; every
    subcommand takes an explicit path.
    """
    if ctx.invoked_subcommand is not None:
        return

    repo_path = _repo_path(None, fmt)
    payload = {"repo": str(repo_path), "agents": describe_agents(repo_path)}
    if fmt == "json":
        emit_json(payload)
        return
    _render_list(payload)


@agents_group.command("add")
@click.argument("path", required=False, default=None)
@click.option(
    "--target",
    "target_flag",
    default=None,
    help=f"Comma-separated agent ids, or one of: {_TARGET_KEYWORDS}. Prompts when omitted.",
)
@click.option(
    "--scope",
    type=click.Choice(["project", "user", "both"]),
    default="both",
    help="Where to write: repo-local config, per-machine config, or both.",
)
@click.option("--yes", "-y", is_flag=True, default=False, help="Never prompt.")
@click.option(
    "--hosted",
    is_flag=True,
    default=False,
    help="Connect the hosted Repowise server for this repo instead of the local one: "
    "a URL entry each client signs in to with OAuth, no key. --scope is ignored.",
)
@click.option(
    "--repo",
    "hosted_repo",
    default=None,
    metavar="OWNER/NAME",
    help="The repo on repowise.dev, with --hosted. Default: this checkout's GitHub origin.",
)
@click.option(
    "--tools",
    "tools",
    default=None,
    metavar="VALUE",
    help="Which MCP tools the local server lists, saved as this repo's mcp.tools "
    "(same as 'repowise config set mcp.tools'): core, lean, standard or all, "
    "optionally followed by +name or -name. Unset: Claude Code lists standard, "
    "other clients core.",
)
@format_option(help="Output format. json reports every file and what happened to it.")
def agents_add(
    path: str | None,
    target_flag: str | None,
    scope: str,
    yes: bool,
    hosted: bool,
    hosted_repo: str | None,
    tools: str | None,
    fmt: str,
) -> None:
    """Wire one or more agents up to this repo.

    ``--target=auto`` picks everything already detected. With no ``--target``
    on a terminal you get a checklist with the installed agents pre-ticked.
    At user scope this is the one command that moves a per-machine entry
    serving another repo (Claude Desktop's) to this one; ``init`` never does.

    ``--hosted`` writes the hosted server (``https://api.repowise.dev/mcp/
    <owner>/<name>``) for each chosen client that takes a remote entry. It is
    named ``repowise``, or ``repowise-hosted`` when a local ``repowise``
    server is already there, which it never overwrites. Each agent's row
    names the step left for a person (restart, sign in).
    """
    if hosted_repo is not None and not hosted:
        raise click.UsageError("--repo needs --hosted.")
    if tools is not None and hosted:
        raise click.UsageError("--tools sets the local server's tools; it does not apply to --hosted.")
    repo_path = _repo_path(path, fmt)
    if hosted:
        payload = _hosted_payload(repo_path, target_flag, hosted_repo, yes, fmt)
    else:
        if tools is not None:
            _save_tools(repo_path, tools)
        targets = _select_targets_for_add(repo_path, target_flag, yes, fmt)
        payload = _write_payload("add", repo_path, targets, scope, remove=False)
        _note_tool_surface(payload, repo_path)
        _note_hand_off(payload, repo_path)
    if fmt == "json":
        emit_json(payload)
        return
    from rich.markup import escape

    from repowise.cli.agent_targets.tool_surface import always_load_text

    _render_writes(payload)
    for agent in payload["agents"]:
        if agent.get("next_step"):
            console.print(f"  [cyan]{agent['display_name']}:[/cyan] {agent['next_step']}")
        if agent.get("tools"):
            console.print(f"  [cyan]{agent['display_name']}:[/cyan] {escape(agent['tools'])}")
        always = always_load_text(agent["tool_surface"]) if agent.get("tool_surface") else None
        if always:
            console.print(f"  [cyan]{agent['display_name']}:[/cyan] {escape(always)}")
    if payload.get("tools_hint"):
        console.print(f"  [dim]{escape(payload['tools_hint'])}[/dim]")
    _render_hand_off(payload)


def _render_hand_off(payload: dict) -> None:
    """The restart and the first question, worded as ``init``'s finish panel words them."""
    from repowise.cli.ui.finish_panel import ask_lines, line, restart_text

    restart = [host["name"] for host in payload.get("restart_hosts") or ()]
    if restart:
        console.print()
        console.print(line(restart_text(restart)))
    for row in ask_lines(payload.get("first_prompt") or ""):
        console.print(row)


#: What a write did that a running agent has not loaded yet.
_WROTE = frozenset({"created", "updated"})


def _note_hand_off(payload: dict, repo_path: Path) -> None:
    """``restart_hosts`` and ``first_prompt``, the fields ``init --progress json`` carries.

    An agent restarts when its config loads the server and this run wrote that
    config (an instruction file alone needs none, as in ``init``); the
    question is there once any agent chosen here loads it, freshly or already.
    """
    from repowise.cli.commands.next_cmd import _connected_agents
    from repowise.core.agent_prompts import first_prompt

    def files(agent: dict) -> list[dict]:
        return [f for write in agent["writes"].values() for f in write["files"]]

    # Wired = its config now loads the repowise server (a hook alone is not a connection).
    loads = set(_connected_agents(repo_path))
    wired = [a for a in payload["agents"] if a["display_name"] in loads]
    payload["restart_hosts"] = [
        {"id": a["id"], "name": a["display_name"]}
        for a in wired
        if any(f["action"] in _WROTE and not f["path"].endswith(".md") for f in files(a))
    ]
    payload["first_prompt"] = (
        first_prompt(repo_path.name, hotspot=_hotspot(repo_path)) if wired else None
    )


def _hotspot(repo_path: Path) -> str | None:
    """The file ``init``'s first question names; ``None`` without an index that has one."""
    from repowise.cli._helpers.db import repo_index_session
    from repowise.cli.helpers import run_async

    async def read() -> str | None:
        from repowise.core.persistence.crud.history import busiest_hotspot

        async with repo_index_session(repo_path, reconcile=False) as opened:
            return await busiest_hotspot(*opened) if opened else None

    try:
        return run_async(read())
    except Exception:  # the tour question needs no index
        return None


def _save_tools(repo_path: Path, value: str) -> None:
    """Save ``--tools`` as the repo's ``mcp.tools``, validated like ``config set``."""
    from repowise.core.settings import registry
    from repowise.core.settings.writers import parse_text, set_value

    try:
        set_value(repo_path, "mcp.tools", parse_text(registry.get("mcp.tools"), value))
    except ValueError as exc:
        raise click.BadParameter(str(exc), param_hint="--tools") from None


def _note_tool_surface(payload: dict, repo_path: Path) -> None:
    """Say which MCP tools each wired agent's local server lists, and how to change it.

    ``tools`` is the human line, ``tool_surface`` the same facts as keys.
    """
    from repowise.cli.agent_targets.tool_surface import (
        agent_tool_surface,
        change_hint,
        surface_text,
    )

    for agent in payload["agents"]:
        surface = agent_tool_surface(repo_path, agent.get("id", ""))
        if surface is None:
            return
        agent["tool_surface"] = surface
        agent["tools"] = surface_text(surface)
        payload["tools_hint"] = change_hint(surface)


def _hosted_url(repo_path: Path, hosted_repo: str | None) -> tuple[str, str]:
    """``(owner/name, MCP URL)`` from ``--repo``, else from the GitHub origin."""
    from repowise.cli.platform.publish import MCP_URL, parse_repo_slug, read_remote

    if hosted_repo is not None:
        parsed = parse_repo_slug(hosted_repo)
        if parsed is None:
            raise click.UsageError(f"--repo must be owner/name, got {hosted_repo!r}.")
    else:
        parsed = read_remote(repo_path)
        if parsed is None:
            raise click.UsageError(
                "This checkout has no GitHub 'origin' remote. Pass --repo owner/name."
            )
    owner, name = parsed
    return f"{owner}/{name}", MCP_URL.format(owner=owner, name=name)


def _select_hosted_targets(
    repo_path: Path, target_flag: str | None, yes: bool, fmt: str
) -> list[Any]:
    """``--target`` for ``--hosted``, where ``auto`` means installed or wired clients.

    Plain ``auto`` means wired, which is the wrong question here: a hosted
    user may have no local wiring at all. So ``auto`` (and no ``--target``)
    picks the default selection among the clients that take a hosted entry.
    """
    from repowise.cli.agent_targets.registry import get_target

    if target_flag is not None and target_flag.strip().lower() != "auto":
        return _resolve_targets(target_flag, repo_path)
    rows = [
        row
        for row in describe_agents(repo_path)
        if (target := get_target(row["id"])) is not None and target.hosted is not None
    ]
    chosen = default_selection(rows) & {row["id"] for row in rows}
    if _can_prompt(target_flag, yes) and fmt != "json":
        answered = _prompt_for_agents(rows, chosen)
        if answered is not None:
            chosen = answered
    return [t for row in rows if row["id"] in chosen and (t := get_target(row["id"]))]


def _hosted_payload(
    repo_path: Path, target_flag: str | None, hosted_repo: str | None, yes: bool, fmt: str
) -> dict:
    """Write the hosted entry for each chosen client; the record of what happened.

    Same shape as :func:`_write_payload`, so one renderer serves both, plus
    the hosted repo and URL, and per agent the server name used and the step
    left for a person.
    """
    from repowise.cli.agent_targets.types import InstallOptions, Scope
    from repowise.cli.editor_setup import is_editor_setup_disabled

    full_name, url = _hosted_url(repo_path, hosted_repo)
    targets = _select_hosted_targets(repo_path, target_flag, yes, fmt)
    user_scope_disabled = is_editor_setup_disabled()
    options = InstallOptions(hosted_url=url)

    agents: list[dict] = []
    for target in targets:
        support = target.hosted
        entry: dict = {
            "id": target.id,
            "display_name": target.display_name,
            "method": "hosted",
            "server_name": None,
            "next_step": None,
            "skips": {},
            "writes": {},
        }
        if support is None:
            entry["skips"]["hosted"] = (
                f"no remote entry repowise writes for this client; add {url} by hand"
            )
        elif support.scope is Scope.USER and user_scope_disabled:
            entry["skips"][support.scope.value] = "REPOWISE_SKIP_EDITOR_SETUP is set"
        else:
            result = target.install(support.scope, options, repo_path=repo_path)
            entry["writes"][support.scope.value] = result.as_dict()
            if result.server_name is not None:
                entry["server_name"] = result.server_name
                entry["next_step"] = support.next_step.format(name=result.server_name)
        agents.append(entry)

    changed = any(
        f["action"] in ("created", "updated")
        for agent in agents
        for write in agent["writes"].values()
        for f in write["files"]
    )
    return {
        "action": "add",
        "hosted": True,
        "repo": str(repo_path),
        "hosted_repo": full_name,
        "url": url,
        "changed": changed,
        "agents": agents,
    }


def _select_targets_for_add(
    repo_path: Path,
    target_flag: str | None,
    yes: bool,
    fmt: str,
) -> list[Any]:
    """Resolve ``--target``, or ask, or fall back to what is detected."""
    from repowise.cli.agent_targets.registry import get_target

    if target_flag is not None:
        return _resolve_targets(target_flag, repo_path)

    rows = describe_agents(repo_path)
    chosen = default_selection(rows)

    if _can_prompt(target_flag, yes) and fmt != "json":
        answered = _prompt_for_agents(rows, chosen)
        if answered is not None:
            chosen = answered

    return [t for t in (get_target(agent_id) for agent_id in chosen) if t is not None]


def _prompt_for_agents(rows: list[dict], chosen: set[str]) -> set[str] | None:
    from repowise.cli.ui.agent_selection import AgentChoice, interactive_agent_select

    return interactive_agent_select(
        console,
        [
            AgentChoice(
                id=row["id"],
                display_name=row["display_name"],
                detail=(
                    "already wired"
                    if row["registrations"]
                    else ("installed" if row["present"] else "not detected")
                ),
                enabled=row["id"] in chosen,
            )
            for row in rows
        ],
    )


@agents_group.command("remove")
@click.argument("path", required=False, default=None)
@click.option(
    "--target",
    "target_flag",
    required=True,
    help=f"Comma-separated agent ids, or one of: {_TARGET_KEYWORDS}.",
)
@click.option(
    "--scope",
    type=click.Choice(["project", "user", "both"]),
    default="both",
    help="Where to remove from.",
)
@format_option(help="Output format. json reports every file and what happened to it.")
def agents_remove(path: str | None, target_flag: str, scope: str, fmt: str) -> None:
    """Remove repowise from one or more agents.

    ``--target`` is required rather than defaulted: "remove what you detect" is
    a plausible reading of ``auto`` and a bad default for a destructive verb.
    """
    repo_path = _repo_path(path, fmt)
    targets = _resolve_targets(target_flag, repo_path)
    payload = _write_payload("remove", repo_path, targets, scope, remove=True)
    if fmt == "json":
        emit_json(payload)
        return
    _render_writes(payload)


@agents_group.command("refresh")
@click.argument("path", required=False, default=None)
@click.option(
    "--scope",
    type=click.Choice(["project", "user", "both"]),
    default="both",
    help="Which scope to refresh.",
)
@format_option(help="Output format. json reports every file and what happened to it.")
def agents_refresh(path: str | None, scope: str, fmt: str) -> None:
    """Rewrite the configs of agents that are already wired up.

    Never adds an agent. This is what to run after upgrading repowise, or after
    moving the repo: it repoints what exists and leaves everything else alone,
    which is what makes it safe for ``doctor --repair`` to call.
    """
    repo_path = _repo_path(path, fmt)
    payload = refresh_wired_agents(repo_path, scope=scope)
    if fmt == "json":
        emit_json(payload)
        return
    if not payload["agents"]:
        console.print("[dim]No agent is wired up yet. Run [bold]repowise agents add[/bold].[/dim]")
        return
    _render_writes(payload)


def refresh_wired_agents(repo_path: Path, *, scope: str = "both") -> dict:
    """Rewrite every already-wired agent's config. The body of ``agents refresh``.

    Public because ``doctor --repair`` routes here rather than reimplementing
    it or shelling out to the CLI. Adds nothing, and means it at the *scope*
    level: a target wired only in the repo does not get its per-machine config
    written as a side effect of being refreshed.
    """
    from repowise.cli.agent_targets.registry import get_target

    wired = [
        target
        for row in describe_agents(repo_path)
        if row["registrations"] and (target := get_target(row["id"])) is not None
    ]
    return _write_payload("refresh", repo_path, wired, scope, remove=False, refresh_only=True)


@agents_group.command("print-config")
@click.argument("target_id")
@click.argument("path", required=False, default=None)
@click.option(
    "--scope",
    type=click.Choice(["project", "user"]),
    default="project",
    help="Which scope's snippet to print.",
)
@format_option(help="Output format. table prints the bare snippet, ready to paste.")
def agents_print_config(target_id: str, path: str | None, scope: str, fmt: str) -> None:
    """Print the config snippet for an agent, writing nothing.

    This is the whole of the paste-config tier: an agent nobody has asked us to
    support properly is still served by a snippet and a docs line, at no
    maintenance cost.
    """
    from repowise.cli.agent_targets.registry import get_target, list_target_ids
    from repowise.cli.agent_targets.types import Scope

    target = get_target(target_id)
    if target is None:
        raise click.UsageError(
            f"Unknown agent id: {target_id}. Known: {', '.join(list_target_ids())}."
        )

    repo_path = _repo_path(path, fmt)
    snippet = target.print_config(Scope(scope), repo_path=repo_path)
    payload = {
        "target": target.id,
        "scope": scope,
        "repo": str(repo_path),
        "config": snippet,
        "docs_url": target.docs_url,
    }
    if fmt == "json":
        emit_json(payload)
        return
    # Bare, so it pipes into a file or a clipboard without a table around it.
    click.echo(payload["config"])
