"""AI editor setup orchestration for repowise init.

The indexing command should not know the details of each editor's config files,
global settings, or managed instruction files. This module keeps that product
setup layer behind an integration interface; concrete editor integrations live
in ``repowise.cli.editor_integrations`` and the config writes they drive live in
``repowise.cli.agent_targets``.

The interface itself is no longer declared here. It is
:class:`~repowise.cli.agent_targets.types.InstallLifecycle`, next to the
:class:`~repowise.cli.agent_targets.types.AgentTarget` descriptor whose surface
it is a subset of — one home for integration protocols rather than two that
drift.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from repowise.cli.agent_targets.types import InstallLifecycle
from repowise.core.settings.model import flag

# When set (truthy), `repowise init` skips registering MCP servers / hooks in
# the user's *global* editor config (~/.claude/settings.json, Claude Desktop).
# Intended for headless / CI / benchmark indexing, where indexing many repos —
# or transient git worktrees — must not mutate the developer's global config or
# repoint the single global "repowise" MCP entry at a path that will be deleted.
# `init --no-editor-setup` is the interactive spelling of the same switch.
_SKIP_EDITOR_SETUP_ENV = "REPOWISE_SKIP_EDITOR_SETUP"


def is_editor_setup_disabled(no_editor_setup: bool = False) -> bool:
    """Whether global editor registration should be skipped for this run.

    Disabled when ``init --no-editor-setup`` was passed *or* the
    ``REPOWISE_SKIP_EDITOR_SETUP`` env var is set to anything but an explicit
    off value. The flag never re-enables what the env var turned off. It is
    per-run and never persisted to config, so a later ``init`` without it
    registers normally.

    Named with the ``is_`` prefix to stay distinct from
    :attr:`EditorSetupOutcome.editor_setup_disabled`, which records the same
    fact for one finished run.
    """
    if no_editor_setup:
        return True
    return os.environ.get(_SKIP_EDITOR_SETUP_ENV, "").strip().lower() not in (
        "",
        "0",
        "false",
        "no",
    )


@dataclass(frozen=True)
class EditorSetupOutcome:
    """What editor setup actually ended up doing, for the completion panel.

    Snapshotted once at the authoritative moment — after client registration
    and the interactive hook offers have run — so the "what's next" panel can
    react to reality instead of guessing. Every field is a plain fact the panel
    turns into a suggestion (or stays quiet about).
    """

    #: repowise registered a Claude Code MCP entry this run (init always does,
    #: unless setup was skipped for a headless/CI run or by --no-editor-setup).
    claude_code_connected: bool = False
    #: the git post-commit auto-sync hook is present for this repo.
    autosync_hook_installed: bool = False
    #: the Claude Code distill command-rewrite hook is present (user-level).
    rewrite_hook_installed: bool = False
    #: the run could prompt (a TTY, not ``--yes``); when False the interactive
    #: hook offers were skipped, so the panel is the only place to surface them.
    interactive: bool = False
    #: no prior index existed before this run (first-time onboarding).
    first_index: bool = True
    #: editor setup was turned off for this run — via --no-editor-setup or the
    #: REPOWISE_SKIP_EDITOR_SETUP env var (CI/benchmark) — so nothing was wired up.
    editor_setup_disabled: bool = False
    #: ``{"id", "name", **surface}`` for each wired agent: the MCP tools its
    #: local server lists (see :mod:`repowise.cli.agent_targets.tool_surface`).
    tool_surfaces: tuple[dict[str, Any], ...] = ()
    #: ``{"id", "name"}`` for each agent that loads its MCP config only at
    #: startup and had it written or moved this run: restart these.
    restart_hosts: tuple[dict[str, str], ...] = ()
    #: ``{"id", "name"}`` for each agent installed here that repowise is not wired into.
    unconnected: tuple[dict[str, str], ...] = ()
    #: ids of the agents detected on this machine, or None when not probed. Config
    #: is written for Claude Code and VS Code either way; only these are named
    #: as connected.
    present: frozenset[str] | None = None


def wired_tool_surfaces(repo_path: Path, rows: list[dict] | None = None) -> tuple[dict[str, Any], ...]:
    """The tool surface of each agent ``init`` can wire that is wired to repowise now."""
    from repowise.cli.agent_targets.registry import describe_agents
    from repowise.cli.agent_targets.tool_surface import agent_tool_surface

    installable, _ = _installable_rows(describe_agents(repo_path) if rows is None else rows)
    out = []
    for row in installable:
        if not row["registrations"]:
            continue
        surface = agent_tool_surface(repo_path, row["id"])
        if surface is not None:
            out.append({"id": row["id"], "name": row["display_name"], **surface})
    return tuple(out)


def connect_command(agent_ids: Iterable[str]) -> str:
    """The one command that wires repowise into these agents without a prompt."""
    return f"repowise agents add --target={','.join(agent_ids)} --yes"


#: Claude Code's restart is decided by its own rule (a first index or a moved
#: global entry): its user config also changes for reasons of its own.
_OWN_RESTART_RULE = frozenset({"claude-code"})


def snapshot_agent_configs(repo_path: Path) -> dict[str, dict[str, bytes | None]]:
    """The bytes of each init-writable agent's config files, to diff after setup.

    Instruction files (``.md``) are left out: a regenerated stamp is not a
    reason to restart. A missing file reads as ``None``.
    """
    from repowise.cli.agent_targets.registry import describe_agents

    installable, _ = _installable_rows(describe_agents(repo_path))
    snapshot: dict[str, dict[str, bytes | None]] = {}
    for row in installable:
        if row["id"] in _OWN_RESTART_RULE:
            continue
        files: dict[str, bytes | None] = {}
        for paths in row["config_files"].values():
            for raw in paths:
                path = Path(raw)
                if path.suffix == ".md" or path.is_dir():
                    continue
                files[raw] = path.read_bytes() if path.is_file() else None
        snapshot[row["id"]] = files
    return snapshot


def _restart_hosts(
    rows: list[dict],
    before: dict[str, dict[str, bytes | None]] | None,
    *,
    claude_restart: bool,
) -> tuple[dict[str, str], ...]:
    """Wired agents whose MCP or hook config this run wrote or changed."""
    hosts = []
    for row in rows:
        if not row["registrations"]:
            continue
        if row["id"] in _OWN_RESTART_RULE:
            changed = claude_restart
        else:
            files = (before or {}).get(row["id"])
            changed = files is not None and any(
                (Path(raw).read_bytes() if Path(raw).is_file() else None) != old
                for raw, old in files.items()
            )
        if changed:
            hosts.append({"id": row["id"], "name": row["display_name"]})
    return tuple(hosts)


def detect_editor_setup_outcome(
    repo_path: Path,
    *,
    interactive: bool,
    first_index: bool,
    no_editor_setup: bool = False,
    configs_before: dict[str, dict[str, bytes | None]] | None = None,
    claude_repointed: bool = False,
) -> EditorSetupOutcome:
    """Read the ground-truth editor-setup state for the completion panel.

    Called after registration and the hook offers, so what it reads is final.
    *configs_before* is :func:`snapshot_agent_configs` from before setup ran;
    without it (the workspace path takes none) only Claude Code can be named
    for a restart. Another process editing an agent's config during the run
    also names that agent, which errs toward one restart too many.
    Every probe is defensive: a failure degrades to "not set up" rather than
    crashing ``init``. All but one are local file reads; the autosync probe
    spawns ``git rev-parse`` once, because ``core.hooksPath`` and worktrees make
    the hooks directory impossible to derive from the repo path alone.
    """
    disabled = is_editor_setup_disabled(no_editor_setup)

    autosync = False
    try:
        from repowise.cli.hooks import status as _hook_status

        autosync = _hook_status(repo_path).startswith("installed")
    except Exception:
        pass

    # The distill rewrite hook is per-agent. Treat it as present when any agent
    # surface has it (Claude Code always, Codex and Cursor only when detected), mirroring
    # `repowise hook rewrite status`, so a Codex-only user who set it up on
    # Codex is never nagged to install it again.
    rewrite = False
    try:
        from repowise.cli.agent_adapters.claude_code import ClaudeCodeAdapter
        from repowise.cli.agent_adapters.codex import CodexAdapter
        from repowise.cli.agent_adapters.cursor import CursorAdapter

        surfaces = [ClaudeCodeAdapter()]
        surfaces += [a for a in (CodexAdapter(), CursorAdapter()) if a.detect()]
        rewrite = any(surface.rewrite_hook_installed() for surface in surfaces)
    except Exception:
        pass

    tool_surfaces: tuple[dict[str, Any], ...] = ()
    restart_hosts: tuple[dict[str, str], ...] = ()
    unconnected: tuple[dict[str, str], ...] = ()
    present: frozenset[str] | None = None
    if not disabled:
        with contextlib.suppress(Exception):
            from repowise.cli.agent_targets.registry import describe_agents

            rows = describe_agents(repo_path)
            present = frozenset(row["id"] for row in rows if row["present"])
            tool_surfaces = wired_tool_surfaces(repo_path, rows)
            restart_hosts = _restart_hosts(
                rows, configs_before, claude_restart=first_index or claude_repointed
            )
            unconnected = tuple(
                {"id": row["id"], "name": row["display_name"]}
                for row in rows
                if row["present"] and not row["registrations"]
            )

    return EditorSetupOutcome(
        claude_code_connected=not disabled,
        autosync_hook_installed=autosync,
        rewrite_hook_installed=rewrite,
        interactive=interactive,
        first_index=first_index,
        editor_setup_disabled=disabled,
        tool_surfaces=tool_surfaces,
        restart_hosts=restart_hosts,
        unconnected=unconnected,
        present=present,
    )


@dataclass(frozen=True)
class EditorSetupOptions:
    """Options shared across editor setup integrations."""

    disabled_project_files: frozenset[str] = field(default_factory=frozenset)
    project_file_overrides: dict[str, bool] = field(default_factory=dict)
    integration_overrides: dict[str, bool] = field(default_factory=dict)

    def with_disabled_project_file(self, project_file_id: str) -> EditorSetupOptions:
        """Return options with one managed project file disabled."""

        return EditorSetupOptions(
            disabled_project_files=self.disabled_project_files | {project_file_id},
            project_file_overrides=dict(self.project_file_overrides),
            integration_overrides=dict(self.integration_overrides),
        )

    def with_integration_override(
        self,
        integration_id: str,
        enabled: bool,
    ) -> EditorSetupOptions:
        """Return options with one editor integration explicitly enabled or disabled."""

        return EditorSetupOptions(
            disabled_project_files=self.disabled_project_files,
            project_file_overrides=dict(self.project_file_overrides),
            integration_overrides={**self.integration_overrides, integration_id: enabled},
        )


def _resolve_integrations(
    integrations: tuple[InstallLifecycle, ...] | None,
) -> tuple[InstallLifecycle, ...]:
    if integrations is not None:
        return integrations
    from repowise.cli.editor_integrations.defaults import get_default_editor_integrations

    return get_default_editor_integrations()


def resolve_editor_setup_options(
    *,
    disabled_project_files: Iterable[str] | None = None,
    project_file_overrides: Mapping[str, bool] | None = None,
    integration_overrides: Mapping[str, bool] | None = None,
) -> EditorSetupOptions:
    """Build setup options from the CLI flags.

    Used to also give every integration a chance to prompt, through a
    ``configure_options`` hook. That is gone: the prompting is now one
    checklist (:func:`select_agents_interactively`) built from the registry
    rather than one hand-written question per agent, so the hook had no
    implementation left that did anything.
    """

    return EditorSetupOptions(
        disabled_project_files=frozenset(disabled_project_files or ()),
        project_file_overrides=dict(project_file_overrides or {}),
        integration_overrides=dict(integration_overrides or {}),
    )


def _resolve_configured_project_file_optouts(
    repo_path: Path,
    options: EditorSetupOptions,
) -> EditorSetupOptions:
    """Merge explicit ``editor_files: <id>: false`` values into *options*.

    The project-file preference belongs to the setup layer, not to an editor
    integration. Resolving it here gives every write path the same view and
    lets a newly registered target reuse the descriptor's ``project_file_id``
    without adding another config reader beside its writer.

    An explicit per-run project-file override remains stronger than the
    persisted preference. This preserves ``--agents`` / ``--no-agents`` as
    command-line overrides while still treating a missing key as "let the
    integration apply its own default" (notably, ``agents_md`` defaults off on
    the update path).
    """
    from repowise.cli.agent_targets.registry import all_targets
    from repowise.cli.helpers import load_config

    editor_files = load_config(repo_path).get("editor_files")
    if not isinstance(editor_files, Mapping):
        return options

    configured_disabled = {
        target.project_file_id
        for target in all_targets()
        if not flag(editor_files.get(target.project_file_id), True)
    }
    disabled_project_files = (
        options.disabled_project_files | frozenset(configured_disabled)
    ) - options.project_file_overrides.keys()
    if disabled_project_files == options.disabled_project_files:
        return options

    return EditorSetupOptions(
        disabled_project_files=frozenset(disabled_project_files),
        project_file_overrides=dict(options.project_file_overrides),
        integration_overrides=dict(options.integration_overrides),
    )


def _installable_rows(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """Split agent rows into those init can write and those it cannot."""
    installable = {integration.integration_id for integration in _resolve_integrations(None)}
    return (
        [row for row in rows if row["id"] in installable],
        [row for row in rows if row["id"] not in installable],
    )


def _ticked(rows: list[dict], options: EditorSetupOptions) -> set[str]:
    """Detection's default selection, with each flag override applied."""
    from repowise.cli.agent_targets.registry import default_selection

    ticked = default_selection(rows)
    for row in rows:
        flagged = options.integration_overrides.get(row["id"])
        if flagged is not None:
            ticked = (ticked | {row["id"]}) if flagged else (ticked - {row["id"]})
    return ticked


def _planned_ids(rows: list[dict], options: EditorSetupOptions) -> set[str]:
    """The agents init will write config for, or that are already wired.

    Not detection: Claude Code and VS Code are written whether or not they
    are found here, so they count unless the checklist turned them off. An
    opt-in integration (Codex) writes nothing on a plain run, so it counts
    only with its flag or checklist override.
    """
    opt_in = {
        integration.integration_id
        for integration in _resolve_integrations(None)
        if getattr(integration, "opt_in", False)
    }
    planned = set()
    for row in rows:
        override = options.integration_overrides.get(row["id"])
        if row["id"] in opt_in:
            if override is True or (override is None and row["registrations"]):
                planned.add(row["id"])
        elif override is not False:
            planned.add(row["id"])
    return planned


def planned_agents(repo_path: Path, options: EditorSetupOptions) -> tuple[str, ...]:
    """Display names of the agents init connects with *options*, without asking."""
    from repowise.cli.agent_targets.registry import describe_agents

    rows, _ = _installable_rows(describe_agents(repo_path))
    planned = _planned_ids(rows, options)
    return tuple(row["display_name"] for row in rows if row["id"] in planned)


def unplanned_agents(repo_path: Path, options: EditorSetupOptions) -> tuple[dict[str, str], ...]:
    """``{"id", "name"}`` for each agent detected here that init leaves unconnected."""
    from repowise.cli.agent_targets.registry import describe_agents

    all_rows = describe_agents(repo_path)
    rows, _ = _installable_rows(all_rows)
    planned = _planned_ids(rows, options)
    return tuple(
        {"id": row["id"], "name": row["display_name"]}
        for row in all_rows
        if row["id"] not in planned and row["present"] and not row["registrations"]
    )


def planned_project_files(repo_path: Path, options: EditorSetupOptions) -> tuple[str, ...]:
    """Root-relative files :func:`write_editor_project_files` may write with *options*.

    A superset, as ``describe_paths`` is. The Claude Code setup also runs the
    CLAUDE.md generator, which no target describes.
    """
    from repowise.cli.agent_targets.registry import get_target
    from repowise.cli.agent_targets.targets.claude_code import ID as CLAUDE_CODE
    from repowise.cli.agent_targets.types import Scope
    from repowise.cli.uninstall.generated_files import generated_blocks

    resolved = _resolve_configured_project_file_optouts(repo_path, options)
    paths: list[str] = []
    for integration in _resolve_integrations(None):
        if integration.project_file_id in resolved.disabled_project_files:
            continue
        target = get_target(integration.integration_id)
        described = target.describe_paths(Scope.PROJECT, repo_path=repo_path) if target else []
        for raw in described:
            try:
                paths.append(Path(raw).relative_to(repo_path).as_posix())
            except ValueError:
                continue
        if integration.integration_id == CLAUDE_CODE:
            paths.extend(b.relative_path for b in generated_blocks() if b.id == "claude-md")
    return tuple(dict.fromkeys(paths))


def select_agents_interactively(
    console_obj: Any,
    repo_path: Path,
    options: EditorSetupOptions,
) -> EditorSetupOptions:
    """Ask once which agents to set up, and fold the answer into *options*.

    Replaces the three sequential yes/no prompts each integration used to own
    — one per agent, in registry order, each hand-written. Two things were wrong
    with that shape and only one of them was cosmetic. The cosmetic one: Codex
    defaulted to *no* while its two neighbours defaulted to yes, so holding
    Enter through the sequence silently inverted in the middle, and the code
    apologised for it in a dim line. The structural one: a fourth agent meant a
    fourth prompt, written by hand, in a fourth module.

    Now the checklist is built from the registry and pre-ticked from detection,
    so an agent is offered because it is installed rather than because someone
    remembered to write a question for it.

    The mapping back onto options carries no per-agent knowledge: an unticked
    agent has its own ``project_file_id`` disabled and its integration id
    overridden off, both of which the descriptor supplies. A ticked one is
    overridden on. An id already carrying an explicit override (a CLI flag such
    as ``--codex``) is shown pre-ticked to match the flag, so accepting the
    checklist re-applies what the flag already said.
    """
    from repowise.cli.agent_targets.registry import describe_agents
    from repowise.cli.ui.agent_selection import AgentChoice, interactive_agent_select

    # Offer only what this command can act on. The checklist is built from the
    # agent registry and the writing is done by the setup integrations, and
    # those are two lists: an agent can be registered (so it gets a matrix row,
    # a ``--target`` id and a ``doctor`` row) without ``init`` having a writer
    # for it. Showing the rest turns a ticked box into a silent no-op, which
    # reads as success because every agent that *was* written prints a line.
    #
    # ``repowise agents add --target=<id>`` is the command for those, and the
    # line below names it rather than leaving them invisible.
    rows, deferred = _installable_rows(describe_agents(repo_path))
    for row in deferred:
        if row["present"] or row["registrations"]:
            console_obj.print(
                f"  [dim]{row['display_name']} detected. Set it up with "
                f"[bold]repowise agents add --target={row['id']}[/bold][/dim]"
            )

    ticked = _ticked(rows, options)

    chosen = interactive_agent_select(
        console_obj,
        [
            AgentChoice(
                id=row["id"],
                display_name=row["display_name"],
                detail=(
                    "already wired"
                    if row["registrations"]
                    else ("installed" if row["present"] else "not detected")
                ),
                enabled=row["id"] in ticked,
            )
            for row in rows
        ],
    )
    if chosen is None:
        # stdin claimed a terminal and then returned EOF. Keep the defaults.
        return options

    for row in rows:
        enabled = row["id"] in chosen
        options = options.with_integration_override(row["id"], enabled)
        if not enabled:
            options = options.with_disabled_project_file(row["project_file_id"])
    return options


def write_editor_project_files(
    console_obj: Any,
    repo_path: Path,
    *,
    options: EditorSetupOptions | None = None,
    disabled_project_files: Iterable[str] | None = None,
    integrations: tuple[InstallLifecycle, ...] | None = None,
    no_editor_setup: bool = False,
) -> list[Path]:
    """Write project-local editor files. Returns the paths written.

    **``--no-editor-setup`` now covers this too.** It used to gate only
    :func:`register_editor_clients`, the *global* half — so a user who read the
    flag as "leave my repo alone" still got ``.mcp.json``, ``.claude/CLAUDE.md``
    and two ``.vscode`` files written into their working tree, and there was no
    combination of flags that indexed a repo without writing into it (VS Code
    had no opt-out flag at all). The flag's own help text admitted the gap
    rather than closing it. Now one switch means one thing.

    ``.repowise/mcp.json`` is written either way, and is the one deliberate
    exception. It lives in the directory the index already occupies, no editor
    reads it unless pointed at it, and it is what ``repowise mcp .`` prints —
    the escape hatch this flag's own message sends people to. Skipping it would
    mean opting out of editor setup also opted out of ever opting back in.

    The return value is the manifest the completion panel prints. It is
    collected from the integrations rather than hardcoded so the list cannot
    drift from the writes: an integration that stops writing a file stops
    reporting it in the same edit.
    """

    from repowise.cli.mcp_config import save_mcp_config

    save_mcp_config(repo_path)
    resolved_options = options or EditorSetupOptions(
        disabled_project_files=frozenset(disabled_project_files or ()),
    )

    if is_editor_setup_disabled(no_editor_setup):
        _persist_project_file_optouts(repo_path, resolved_options)
        # Only the flag is remembered: the env var describes the machine, not the repo.
        if no_editor_setup:
            _remember_editor_setup(repo_path, enabled=False)
        return []

    _remember_editor_setup(repo_path, enabled=True)
    resolved_options = _resolve_configured_project_file_optouts(repo_path, resolved_options)

    written: list[Path] = []
    for integration in _resolve_integrations(integrations):
        # ``or []`` rather than a required return: an integration that has
        # nothing to report is not a broken one, and this keeps the protocol
        # widening backwards-compatible for any out-of-tree implementation.
        written.extend(
            integration.write_project_files(console_obj, repo_path, resolved_options) or []
        )
    return written


#: ``config.yaml`` key ``init --no-editor-setup`` sets to false. ``update`` reads it
#: and leaves the editor files alone; a later ``init`` with editor setup turns it on.
_EDITOR_SETUP_KEY = "editor_setup"


def _editor_setup_declined(repo_path: Path) -> bool:
    from repowise.cli.helpers import load_config

    return not flag(load_config(repo_path).get(_EDITOR_SETUP_KEY), True)


def _remember_editor_setup(repo_path: Path, *, enabled: bool) -> None:
    """Record the repo's editor-setup choice, writing config only when it changes."""
    from repowise.cli.helpers import save_config_partial

    if _editor_setup_declined(repo_path) != enabled:
        return
    save_config_partial(repo_path, **{_EDITOR_SETUP_KEY: enabled})


def _persist_project_file_optouts(repo_path: Path, options: EditorSetupOptions) -> None:
    """Record ``--no-claude-md`` / ``--no-agents-md`` even when nothing is written.

    Those flags mean "never generate this file", not "skip it this once", and
    the only thing that ever wrote them to ``config.yaml`` was the generator
    itself on its way to declining. Skipping the integrations therefore also
    skipped the memory of the opt-out, so ``init --no-editor-setup
    --no-claude-md`` wrote nothing now and then let the next ``repowise update``
    generate the file the user had just refused.

    A preference is not a write, so it survives the switch that turns writes
    off. This mirrors the carve-out ``--no-distill-hook`` already has, for the
    same reason.
    """
    from repowise.cli.editor_files import set_editor_file_enabled

    for file_id in sorted(options.disabled_project_files):
        set_editor_file_enabled(repo_path, file_id, False)
    for file_id, enabled in sorted(options.project_file_overrides.items()):
        set_editor_file_enabled(repo_path, file_id, enabled)


def register_editor_clients(
    console_obj: Any,
    repo_path: Path,
    *,
    no_editor_setup: bool = False,
    integrations: tuple[InstallLifecycle, ...] | None = None,
) -> list[Path]:
    """Register editor clients with repowise MCP and hooks where supported; the files written."""

    if is_editor_setup_disabled(no_editor_setup):
        return []
    written: list[Path] = []
    for integration in _resolve_integrations(integrations):
        written.extend(integration.register_client(console_obj, repo_path) or [])
    return written


def refresh_editor_project_files(
    console_obj: Any,
    repo_path: Path,
    *,
    options: EditorSetupOptions | None = None,
    integrations: tuple[InstallLifecycle, ...] | None = None,
    heal_hooks: bool = True,
) -> None:
    """Refresh editor-managed project files without rewriting common MCP config.

    Also re-pins an installed git post-commit hook that no live install owns
    (``hooks.heal``), unless *heal_hooks* is off. A repo initialised with
    ``--no-editor-setup`` gets nothing written.
    """
    if _editor_setup_declined(repo_path):
        return
    resolved_options = options or EditorSetupOptions()
    resolved_options = _resolve_configured_project_file_optouts(repo_path, resolved_options)
    for integration in _resolve_integrations(integrations):
        integration.refresh_project_files(console_obj, repo_path, resolved_options)
    if not heal_hooks:
        return
    from repowise.cli.hooks import heal

    with contextlib.suppress(Exception):
        heal(repo_path)


def refresh_agent_files(repo_path: Path, console_obj: Any) -> None:
    """Re-render the managed CLAUDE.md / AGENTS.md sections now, best-effort,
    after a write that changes what they say, instead of at the next update.

    Only a file that already carries repowise's section is refreshed: setup
    decides which agent files a repo has (none after ``init --no-editor-setup``),
    and a new untracked file would also make the tree read dirty.
    """
    try:
        from repowise.cli.editor_integrations.claude import ClaudeCodeSetup
        from repowise.cli.editor_integrations.codex import CodexSetup

        # The agent instruction files only: no editor config, no hooks. Each
        # refresh skips a file that has no repowise section.
        refresh_editor_project_files(
            console_obj, repo_path, integrations=(ClaudeCodeSetup(), CodexSetup()), heal_hooks=False
        )
    except Exception:  # the write is stored; a stale agent file never fails it
        import logging

        logging.getLogger(__name__).debug("agent file refresh skipped", exc_info=True)


def unresolved_hook_scripts(repo_path: Path | None = None) -> list[tuple[str, str]]:
    """``(script, where)`` for each repowise hook whose entry point would not be found.

    Covers Claude Code's user settings, its plugin, and with *repo_path* the
    repo's own Claude Code and Codex hook files. Those hooks exit quietly when
    their script is missing, so this is the only place that says so.
    """
    from repowise.cli.editor_integrations.claude_config import claude_code_hook_commands
    from repowise.cli.editor_integrations.codex_config import codex_project_hook_commands
    from repowise.cli.mcp_config import hook_script_resolves

    rows = claude_code_hook_commands(repo_path)
    if repo_path is not None:
        codex = f"{Path(repo_path).name}/.codex/hooks.json"
        rows += [(codex, c) for c in codex_project_hook_commands(repo_path)]
    missing: list[tuple[str, str]] = []
    for where, command in rows:
        script = "repowise-rewrite" if "repowise-rewrite" in command else "repowise-augment"
        if not hook_script_resolves(command, script) and (script, where) not in missing:
            missing.append((script, where))
    return missing


def unresolved_hooks_fix(missing: list[tuple[str, str]]) -> tuple[str | None, str | None]:
    """``(command, advice)`` that repair *missing*, as :func:`unresolved_hook_scripts` returns it.

    The command is one runnable line (doctor's ``fix``, the Setup page's copy
    button): ``repowise agents refresh`` repins the user-settings hooks. The
    plugin and repo-local hooks keep the bare name (a plugin ships without the
    CLI, and repo files may be committed), so for those the advice is to put
    the scripts on PATH, which no one command does on every platform.
    """
    from repowise.cli.editor_integrations.claude_config import CLAUDE_SETTINGS_LABEL
    from repowise.cli.mcp_config import resolve_repowise_command
    from repowise.cli.update_check import path_fix

    pinned = resolve_repowise_command("repowise-augment")
    if pinned == "repowise-augment":
        # This install has no scripts to point anything at.
        return None, "Reinstall repowise so repowise-augment is on PATH."
    in_settings = any(where == CLAUDE_SETTINGS_LABEL for _, where in missing)
    elsewhere = any(where != CLAUDE_SETTINGS_LABEL for _, where in missing)
    command = "repowise agents refresh" if in_settings else None
    # A uv tool or pipx install's own folder is private: path_fix names the
    # tool's command for it.
    advice = f"To fix, {path_fix('repowise-augment')}." if elsewhere else None
    return command, advice


def describe_unresolved_hooks(missing: list[tuple[str, str]]) -> str:
    """``repowise-augment (where, where), repowise-rewrite (where)``."""
    by_script: dict[str, list[str]] = {}
    for script, where in missing:
        by_script.setdefault(script, []).append(where)
    return ", ".join(f"{s} ({', '.join(w)})" for s, w in by_script.items())
