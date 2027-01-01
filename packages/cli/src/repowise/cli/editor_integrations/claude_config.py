"""Claude Desktop and Claude Code MCP config helpers."""

from __future__ import annotations

import contextlib
import json
import os
import sys
from pathlib import Path

from repowise.cli.agent_adapters.claude_code import SHELL_TOOL_MATCHER
from repowise.cli.mcp_config import (
    generate_mcp_config,
    hook_pinned_paths,
    hook_shell_command,
    load_existing_config,
    merge_mcp_entry,
    read_hooks_block,
    resolve_repowise_command,
    running_from_worktree,
)


def _claude_desktop_config_path() -> Path | None:
    """Return the Claude Desktop config path for this OS, or None if unsupported."""
    if sys.platform == "darwin":
        return (
            Path.home()
            / "Library"
            / "Application Support"
            / "Claude"
            / "claude_desktop_config.json"
        )
    if sys.platform == "win32":
        appdata = Path.home() / "AppData" / "Roaming"
        return appdata / "Claude" / "claude_desktop_config.json"
    # Linux / other: Claude Desktop not officially supported yet
    return None


def _claude_code_settings_path() -> Path:
    """Return the global Claude Code settings path (~/.claude/settings.json).

    Hooks and ``env`` live here. MCP servers do not: Claude Code ignores
    ``mcpServers`` in this file (see :func:`_claude_code_user_config_path`).
    """
    return _claude_config_dir() / "settings.json"


def _claude_code_user_config_path() -> Path:
    """Where Claude Code reads user-scope MCP servers: top-level ``mcpServers`` in ~/.claude.json.

    Claude Code owns this file and rewrites it often, so repowise only ever
    edits its own ``repowise`` member and leaves every other byte alone.
    """
    custom = _claude_config_dir_override()
    return custom / ".claude.json" if custom else Path.home() / ".claude.json"


def _claude_config_dir() -> Path:
    """Claude Code's config folder: ``$CLAUDE_CONFIG_DIR`` when set, else ``~/.claude``."""
    return _claude_config_dir_override() or Path.home() / ".claude"


def _claude_config_dir_override() -> Path | None:
    """``$CLAUDE_CONFIG_DIR``, where Claude Code then reads ``settings.json`` and
    ``.claude.json`` instead of the copies under the home directory."""
    custom = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    return Path(custom).expanduser() if custom else None


def _resolve_mcp_target(repo_path: Path) -> Path:
    """Pick the right path to register as the MCP server target.

    The Claude Desktop / Claude Code MCP config is global — there is only one
    ``"repowise"`` server key. When the user is operating inside a workspace,
    registering the per-repo path means every ``repowise init`` against a
    sibling repo silently overwrites the entry to point at whichever repo was
    indexed last, breaking workspace mode.

    If ``repo_path`` lives inside a workspace (``.repowise-workspace.yaml`` in
    any ancestor) and is not a git repo of its own outside the workspace's
    members, return the workspace root instead so the MCP server is
    invoked in workspace mode and ``repo="<alias>"`` queries work across all
    repos. Otherwise fall back to the per-repo path, preserving single-repo
    behavior.
    """
    # Deferred: ``migrate_claude_code_hooks`` runs on every agent hook
    # invocation and never reaches this function. Keep it here —
    # ``test_augment_hook_perf`` guards the whole ``repowise.core.workspace``
    # prefix off the hook path.
    from repowise.core.workspace.config import find_workspace_root

    workspace_root = find_workspace_root(repo_path)
    return workspace_root if workspace_root is not None else repo_path


def planned_global_entry(
    stored: dict | None,
    repo_path: Path,
    *,
    follows_launch_dir: bool,
    retarget: bool = False,
) -> dict | None:
    """The ``repowise`` entry to write into a per-user config, or None to keep *stored*.

    A per-user config holds one entry for every repo on the machine, so
    registering from a second repo never moves it. It is written when absent,
    when it already serves this repo (the pinned command is refreshed, so a
    moved venv self-heals), when the repo it names is gone (a moved repo), or
    on *retarget* (``agents add``). An entry for another repo that still
    exists keeps its target; only a pinned command that is gone is refreshed.

    *follows_launch_dir* writes a new entry with no repo path, so the server
    serves the repo the client starts it in. Claude Code starts stdio servers
    in the project directory; Claude Desktop has no project, so it gets a path.
    """
    target = _resolve_mcp_target(repo_path)
    command = _entry_command(None if retarget else stored)
    fresh = _user_entry(None if follows_launch_dir else target, command)
    if stored is None or retarget:
        return fresh
    # A kept entry only ever gets its command and description refreshed: its
    # args (extra flags such as --tools) are the user's.
    refreshed = {**stored, "command": command, "description": fresh["description"]}
    current = _entry_repo_target(stored)
    if current is None:
        # Ours with no path follows the launch dir already; a hand-shaped
        # entry (another launcher) is the user's and stays.
        return refreshed if follows_launch_dir and _is_launch_dir_entry(stored) else None
    if _same_target(current, target):
        return refreshed
    if not Path(current).is_dir():
        return fresh
    return refreshed if _pinned_command_missing(stored) else None


def _entry_command(stored: dict | None) -> str:
    """The running install's command, unless it lives in a git worktree and *stored* still launches.

    A worktree is deleted with its venv, so a working command is never moved onto it.
    """
    kept = (stored or {}).get("command")
    if (
        isinstance(kept, str)
        and not _pinned_command_missing(stored or {})
        and running_from_worktree()
    ):
        return kept
    return resolve_repowise_command()


def _user_entry(target: Path | None, command: str) -> dict:
    """A per-user entry: pinned *command*, and *target* unless it follows the launch dir."""
    return generate_mcp_config(target, command=command)["mcpServers"]["repowise"]


def _same_target(stored: str, target: Path) -> bool:
    from repowise.cli._helpers.paths import _same_path

    return _same_path(Path(stored), target)


def _is_launch_dir_entry(entry: dict) -> bool:
    """``repowise mcp`` with flags only: the shape that serves the launch dir."""
    args = entry.get("args")
    return isinstance(args, list) and args[:1] == ["mcp"] and _entry_repo_target(entry) is None


def _pinned_command_missing(entry: dict) -> bool:
    command = entry.get("command")
    pinned = isinstance(command, str) and ("/" in command or "\\" in command)
    return pinned and not Path(str(command)).exists()


def _register_global(
    config_path: Path, repo_path: Path, *, follows_launch_dir: bool, retarget: bool
) -> Path | None:
    entry = planned_global_entry(
        _stored_repowise_entry(config_path),
        repo_path,
        follows_launch_dir=follows_launch_dir,
        retarget=retarget,
    )
    if entry is None:
        return None
    return (
        config_path
        if merge_mcp_entry(config_path, {"repowise": entry}, keep_command=False)
        else None
    )


def register_with_claude_desktop(repo_path: Path, *, retarget: bool = False) -> Path | None:
    """Add repowise MCP server to Claude Desktop's config.

    Desktop has no project scope, so its one entry names a repo (the
    workspace root inside a workspace). See :func:`planned_global_entry` for
    when an existing entry is kept.

    Returns the config path when it was written, None when Claude Desktop is
    not present, the platform is unsupported, the entry was kept, or the
    write failed.
    """
    config_path = _claude_desktop_config_path()
    if config_path is None or not config_path.parent.exists():
        return None
    return _register_global(config_path, repo_path, follows_launch_dir=False, retarget=retarget)


def register_with_claude_code(repo_path: Path, *, retarget: bool = False) -> Path | None:
    """Add the repowise MCP server to Claude Code's user scope (~/.claude.json).

    A new entry names no repo: Claude Code starts it in the project it opens,
    so one entry serves every repo. See :func:`planned_global_entry` for when
    an existing entry is kept. Nothing is written when the repowise plugin is
    installed, since its server is the same path-less entry.

    Returns the config path when it was written, None when the entry was
    kept, the plugin serves it, or the write failed.
    """
    migrate_claude_code_mcp_entry()
    entry = _planned_code_entry(repo_path, retarget=retarget)
    if entry is None:
        return None
    config_path = _claude_code_user_config_path()
    return config_path if _upsert_user_entry(config_path, entry) else None


def claude_code_entry_pending(repo_path: Path) -> bool:
    """Whether registration still has a user-scope entry to write for *repo_path*.

    True right after :func:`register_with_claude_code` returned None only when
    its write was refused (an unwritable or unparseable ~/.claude.json).
    """
    return _planned_code_entry(repo_path, retarget=False) is not None


def _planned_code_entry(repo_path: Path, *, retarget: bool) -> dict | None:
    """The entry registration would write to ~/.claude.json, or None when none is due."""
    if claude_code_plugin_installed():
        return None
    return planned_global_entry(
        _stored_repowise_entry(_claude_code_user_config_path()),
        repo_path,
        follows_launch_dir=True,
        retarget=retarget,
    )


def claude_code_plugin_installed(repo_path: Path | None = None) -> bool:
    """Whether the repowise Claude Code plugin is installed and not disabled.

    It ships its own path-less ``repowise`` MCP server. With *repo_path*, a
    plugin installed for another project does not count.
    ``REPOWISE_CLAUDE_PLUGIN_INSTALLED`` declares a plugin the manifest does
    not list, such as one the Claude desktop app loads from the account.
    """
    from repowise.cli.agent_targets.targets.claude_code import _plugin_installs

    declared = os.environ.get("REPOWISE_CLAUDE_PLUGIN_INSTALLED", "").strip().lower()
    if declared not in ("", "0", "false", "no"):
        return True
    return bool(_plugin_installs(repo_path))


def claude_code_user_scope_serves(repo_path: Path) -> bool:
    """Whether Claude Code already loads a user-scope repowise server in *repo_path*.

    True for the enabled plugin, or a ``~/.claude.json`` entry that follows the
    launch dir or names this repo (or its workspace root) and whose pinned
    command still exists. A project ``.mcp.json`` entry beside either makes
    Claude Code report conflicting scopes, so init leaves it out.
    """
    if claude_code_plugin_installed(repo_path):
        return True
    stored = _stored_repowise_entry(_claude_code_user_config_path())
    if stored is None or _pinned_command_missing(stored):
        return False
    target = _entry_repo_target(stored)
    if target is None:
        return _is_launch_dir_entry(stored)
    return any(_same_target(target, p) for p in (repo_path, _resolve_mcp_target(repo_path)))


def _upsert_user_entry(config_path: Path, entry: dict) -> bool:
    """Write *entry* as ``mcpServers.repowise`` in ~/.claude.json, touching nothing else.

    A minimal edit with an atomic replace. A file that does not parse is left
    as it is and the write reports failure.
    """
    import click

    from repowise.cli.agent_targets.formats.json_merge import merge_json_object_member
    from repowise.cli.agent_targets.types import FileAction

    try:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        action = merge_json_object_member(
            config_path, "mcpServers", "repowise", entry, keep_command=False
        )
    except (OSError, ValueError, TypeError, click.ClickException):
        # ValueError/TypeError: a stored member that is not an object.
        return False
    return action is not FileAction.KEPT


def _is_our_entry(entry: dict) -> bool:
    """``repowise mcp ...`` under a bare or pinned ``repowise`` command: the shape init writes."""
    from repowise.cli.agent_targets.formats.server_entry import launches_repowise

    return isinstance(entry.get("command"), str) and launches_repowise(entry)


def migrate_claude_code_mcp_entry() -> None:
    """Move a repowise entry from settings.json to ~/.claude.json, where Claude Code reads it.

    Earlier releases wrote ``mcpServers.repowise`` into settings.json, which
    Claude Code never loads. Only an entry of the shape repowise writes moves.
    It was never live, so it moves path-less with the running install's
    command; its extra flags and keys (``env``) are kept. An entry already in
    ~/.claude.json, or the plugin, wins, and the old one is just dropped. The
    old entry stays when the new one could not be written.
    """
    settings = _claude_code_settings_path()
    legacy = _stored_repowise_entry(settings)
    if legacy is None or not _is_our_entry(legacy):
        return
    user_config = _claude_code_user_config_path()
    if _stored_repowise_entry(user_config) is None and not claude_code_plugin_installed():
        args = list(legacy["args"])
        if _entry_repo_target(legacy) is not None:
            del args[1]
        moved = {**legacy, "command": resolve_repowise_command(), "args": args}
        if not _upsert_user_entry(user_config, moved):
            return
    _drop_repowise_server(settings)


def _stored_repowise_entry(config_path: Path | None) -> dict | None:
    """Read the current ``mcpServers.repowise`` entry, or None if absent."""
    if config_path is None or not config_path.exists():
        return None
    try:
        existing = load_existing_config(config_path)
    except Exception:
        # A config we can't parse is one registration will fail on anyway;
        # the probe stays silent rather than guessing at what it holds.
        return None
    servers = existing.get("mcpServers")
    if not isinstance(servers, dict):
        return None
    entry = servers.get("repowise")
    return entry if isinstance(entry, dict) else None


def _entry_repo_target(entry: dict) -> str | None:
    """The repo path an existing MCP entry points at (``mcp <path> …``).

    None for any other shape. An entry whose slot after ``mcp`` is a flag or
    missing serves whichever repo the client launches it in.
    """
    args = entry.get("args")
    if not isinstance(args, list) or args[:1] != ["mcp"] or len(args) < 2:
        return None
    target = args[1]
    return target if isinstance(target, str) and not target.startswith("-") else None


#: ``platform.json`` key: the tool search setting in settings.json is ours.
_TOOL_SEARCH_ADDED_KEY = "claude_tool_search_added"


def enable_tool_search_in_claude_code() -> Path | None:
    """Set ``env.ENABLE_TOOL_SEARCH=true`` in ~/.claude/settings.json.

    Claude Code defers MCP tool schemas (loads them on demand via tool search)
    when this is on, so repowise's tools don't sit in every session's standing
    context. The behavior is client-default in newer builds but flips off in
    some configs, so we pin it explicitly. Idempotent and non-destructive: an
    existing ``ENABLE_TOOL_SEARCH`` value the user set (including a deliberate
    ``false``) is left untouched, and other ``env`` keys are preserved.

    Returns the settings path when it newly sets the key, else None (already
    set, or a write failure — both non-fatal to ``init``).
    """
    from repowise.cli.platform import store

    settings_path = _claude_code_settings_path()
    try:
        if settings_path.exists():
            existing = load_existing_config(settings_path)
        else:
            settings_path.parent.mkdir(parents=True, exist_ok=True)
            existing = {}
        env = existing.get("env")
        if not isinstance(env, dict):
            env = {}
        if "ENABLE_TOOL_SEARCH" in env:
            return None
        env["ENABLE_TOOL_SEARCH"] = "true"
        existing["env"] = env
        settings_path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError):
        return None
    # Uninstall removes the key only when this says that we added it.
    store.update(**{_TOOL_SEARCH_ADDED_KEY: True})
    return settings_path


def remove_tool_search_from_claude_code() -> tuple[bool, str | None]:
    """Drop the ``env.ENABLE_TOOL_SEARCH`` that :func:`enable_tool_search_in_claude_code` added.

    Returns whether the file changed, and a note when the key is there but
    nothing records who set it (an install by an older release, or the user).
    A value other than ``"true"`` is the user's and stays.
    """
    from repowise.cli.platform import store

    settings_path = _claude_code_settings_path()
    try:
        existing = load_existing_config(settings_path) if settings_path.exists() else {}
    except Exception:
        return False, None  # claude_code_leftover_reason reports an unreadable file
    ours = bool(store.load().get(_TOOL_SEARCH_ADDED_KEY))
    env = existing.get("env")
    if not isinstance(env, dict) or env.get("ENABLE_TOOL_SEARCH") != "true":
        if ours:
            store.write_setting(None, _TOOL_SEARCH_ADDED_KEY, None)
        return False, None
    if not ours:
        return False, (
            f"env.ENABLE_TOOL_SEARCH is still set in {settings_path}. An earlier repowise "
            "may have added it; remove it by hand if you did not set it."
        )
    env.pop("ENABLE_TOOL_SEARCH")
    if not env:
        existing.pop("env")
    if not _write_settings(settings_path, existing):
        return False, f"env.ENABLE_TOOL_SEARCH could not be removed from {settings_path}."
    store.write_setting(None, _TOOL_SEARCH_ADDED_KEY, None)
    return True, None


# Current augment PostToolUse matcher. Read/Edit/Write power the distill
# read-intelligence layer (skeleton replacement + per-file stale-read notices);
# the mcp__ pattern feeds the read-after-served ledger (read_enrich) and
# matches the repowise MCP server under any registration name (local, plugin,
# hosted "Repowise"). Installs carrying any matcher below are rewritten to this
# one in place, which is how both a widening and a narrowing reach an existing
# machine without a re-init.
#
# Bash and PowerShell are deliberately absent, on measurement: across one 287
# session corpus they were 51% of hook invocations and 0.7% of emissions, the
# emissions being a post-commit staleness reminder. The cost is process start,
# paid before repowise reads the payload, so no gate inside the handler can
# avoid it — the only lever is the matcher. Shell commands were also paying it
# twice, here and again for the ``repowise-rewrite`` PreToolUse hook.
# SessionStart already carries the freshness line. A commit, pull, merge,
# rebase or cherry-pick still reaches the handler through
# :data:`_CAPTURE_MATCHER`'s entry, which gates in the shell, and so does an
# output long enough to shorten.
#
# Claude Code only. ``_handle_bash_post`` stays in the augment dispatcher:
# Codex has no Read/Grep/Glob tools and no SessionStart block, so the shell is
# the only surface a hook can reach it on.
_AUGMENT_MATCHER = "Grep|Glob|Read|Edit|Write|mcp__.*[Rr]epowise.*__.*"
_LEGACY_AUGMENT_MATCHERS = (
    "Bash",
    "Bash|Grep|Glob",
    "Bash|Grep|Glob|Read|Edit|Write",
    "Bash|PowerShell|Grep|Glob|Read|Edit|Write",
    "Bash|PowerShell|Grep|Glob|Read|Edit|Write|mcp__.*[Rr]epowise.*__.*",
)

# SessionStart emits the live index-freshness / trust context block. `compact`
# is excluded on purpose: the block usually survives compaction in the summary,
# and re-emitting it there would double it up.
_SESSION_START_MATCHER = "startup|resume|clear"
_SUBAGENT_START_MATCHER = ".*"

#: Hook commands run through a shell, so absence of the console script is a
#: ``command not found`` on *every* matched tool call — non-blocking, but
#: repeated forever. The plugin ships these hooks independently of the CLI, so
#: "installed the plugin, never installed repowise" is a supported state, not a
#: broken one; a partially-written install (Windows holds ``repowise.exe`` open
#: while an MCP server runs, so uv can abort mid-install) reaches it too.
#: ``augment_hook`` already exits 0 silently on any internal failure — this
#: extends the same courtesy to the script not being there at all.
_AUGMENT_HOOK_COMMAND = (
    "if command -v repowise-augment >/dev/null 2>&1; then exec repowise-augment; fi"
)


# PostToolUseFailure carries the wrong-path rescue. Narrower than
# _AUGMENT_MATCHER on purpose: only the tools that take a path argument can
# fail in the way this surface answers, and a Bash failure is a command line
# rather than a path, so matching it would wake the hook for nothing.
_FAILURE_MATCHER = "Read|Edit|Write|Grep|Glob|NotebookEdit"


#: The shell tools, as their own PostToolUse entry rather than widened into
#: :data:`_AUGMENT_MATCHER`. Only the capture prompt and the stale-wiki check
#: after a Git operation, and the shortening of a long output, need them, and
#: the narrowing of the shared matcher is a measured decision this must not
#: quietly reverse: 51% of hook invocations for 0.7% of emissions. That cost was a Python start on every shell call;
#: :data:`_CAPTURE_HOOK_COMMAND` gates in the shell instead, so a call that
#: names none of the gated Git operations and prints little costs only the shell
#: the host already spawns for the hook.
#:
#: **Never add this to :data:`_LEGACY_AUGMENT_MATCHERS`.** That list is what
#: the self-heal rewrites to the narrow matcher, and this entry exists
#: precisely to survive it.
_CAPTURE_MATCHER = "Bash|PowerShell"

#: The shell entry's filter: the payload is long enough to hold an output worth
#: shortening (``shell_output.MIN_OUTPUT_CHARS``), or mentions one of the Git
#: operations that can leave the index behind ``HEAD``, the same list the stale-wiki check
#: (``bash_staleness``) answers. The capture prompt answers only the commit
#: and checks the command itself. A substring test over the whole payload,
#: tool output included, so it is a cheap pre-filter rather than a parser: the
#: handlers read the actual command. ``$(cat)`` rather than a builtin read:
#: bash's ``read`` takes a pipe one byte at a time, and ``/dev/stdin`` does
#: not resolve for a Windows pipe under Git Bash.
_CAPTURE_GATE = (
    'input=$(cat); size=; [ ${#input} -ge 4000 ] && size=big; case "$size$input" in '
    'big*|*"git commit"*|*"git pull"*|*"git merge"*|*"git rebase"*|*"git cherry-pick"*) '
)

#: Starts ``repowise-augment`` only past :data:`_CAPTURE_GATE`. The plugin's
#: ``hooks.json`` ships this exact string.
_CAPTURE_HOOK_COMMAND = (
    f"{_CAPTURE_GATE}if command -v repowise-augment >/dev/null 2>&1; then "
    'printf "%s" "$input" | repowise-augment; fi;; esac'
)

#: The Stop entry: the opt-in ask, after real work, to record a decision
#: (``decisions.stop_prompt``). Installed with the other hooks and silent until
#: a repository turns the switch on; ``--decision-stop`` routes it past the
#: augment package, so a stop in a repository without the switch pays one
#: config read. No matcher: Stop has no tool to match.
_STOP_HOOK_COMMAND = (
    "if command -v repowise-augment >/dev/null 2>&1; then exec repowise-augment --decision-stop; fi"
)

_AUGMENT = "repowise-augment"
_REWRITE = "repowise-rewrite"


def _augment_hook_command() -> str:
    """:data:`_AUGMENT_HOOK_COMMAND`, pinned to the running install when it can be."""
    return hook_shell_command(_AUGMENT)


def _capture_hook_command() -> str:
    """:data:`_CAPTURE_HOOK_COMMAND`, pinned to the running install when it can be."""
    run = hook_shell_command(_AUGMENT, 'printf "%s" "$input" | {}')
    return f"{_CAPTURE_GATE}{run};; esac"


def _rewrite_hook_command() -> str:
    return hook_shell_command(_REWRITE)


def _stop_hook_command() -> str:
    """:data:`_STOP_HOOK_COMMAND`, pinned to the running install when it can be."""
    return hook_shell_command(_AUGMENT, "exec {} --decision-stop")


_CAPTURE_STATUS = "Checking the command result..."

#: The gates earlier releases wrote: ``git commit`` alone, then the Git operations.
_LEGACY_CAPTURE_GATES = (
    'input=$(cat); case "$input" in *"git commit"*) ',
    'input=$(cat); case "$input" in '
    '*"git commit"*|*"git pull"*|*"git merge"*|*"git rebase"*|*"git cherry-pick"*) ',
)


def _widened_capture_gate(cmd: str) -> str:
    """*cmd* with an earlier release's gate widened, else *cmd* unchanged.

    Only the gate moves. The invocation after it, and the install it pins,
    stay as written: which install a hook runs is :func:`_needs_repin`'s call.
    That call leaves a live pin alone during the self-heal, and an unpinned
    command alone when this install has no script to pin, so a gate left to
    it would stay narrow in both cases.
    """
    if cmd.endswith(f"| {_AUGMENT}; fi;; esac"):
        for legacy in _LEGACY_CAPTURE_GATES:
            if cmd.startswith(legacy):
                return _CAPTURE_GATE + cmd.removeprefix(legacy)
    return cmd


#: Unguarded commands older releases wrote. Each moves to the current form.
_BARE_COMMANDS = ("repowise augment", _AUGMENT, _REWRITE)


def _current_command(cmd: str) -> str | None:
    """The command this release writes in place of *cmd*, or None if *cmd* is not ours.

    Only the plain augment, capture, rewrite and Stop commands qualify: the
    coverage and health-gate commands carry a flag and are written elsewhere.
    """
    if cmd in ("repowise augment", _AUGMENT) or cmd.endswith(f"exec {_AUGMENT}; fi"):
        return None if " --" in cmd else _augment_hook_command()
    if cmd == _REWRITE or cmd.endswith(f"exec {_REWRITE}; fi"):
        return _rewrite_hook_command()
    if cmd.endswith(f"| {_AUGMENT}; fi;; esac"):
        return _capture_hook_command()
    if cmd.endswith(f"exec {_AUGMENT} --decision-stop; fi"):
        return _stop_hook_command()
    return None


def _needs_repin(cmd: str, want: str, *, repin: bool) -> bool:
    """Whether to replace *cmd* with *want*.

    ``repin`` (init, ``agents refresh``) points the hook at the running
    install, as the MCP registration is, unless that install lives in a git
    worktree. The self-heal passes False and only moves a command that is
    unpinned or whose pinned script is gone, so two installs on one machine do
    not take turns rewriting the file.
    """
    if want == cmd:
        return False
    if cmd in _BARE_COMMANDS:
        return True
    if not hook_pinned_paths(want):
        return False  # nothing better to offer than what is there
    paths = hook_pinned_paths(cmd)
    live = bool(paths) and any(Path(p).is_file() for p in paths)
    # A live pin never moves to a worktree's install, which is deleted with it.
    return not live or (repin and not running_from_worktree())


def _all_hooks(hooks: object) -> list[dict]:
    """Every hook dict under every event of a settings ``hooks`` block."""
    if not isinstance(hooks, dict):
        return []
    entries = [e for group in hooks.values() if isinstance(group, list) for e in group]
    return [h for entry in entries for h in _hooks_of(entry) if isinstance(h, dict)]


def _refresh_hook_commands(hooks: dict, *, repin: bool) -> bool:
    """Bring every repowise augment, capture and rewrite command up to date."""
    changed = False
    for hook in _all_hooks(hooks):
        cmd = _hook_command(hook)
        fresh = _widened_capture_gate(cmd)
        want = _current_command(fresh)
        if want is not None and _needs_repin(fresh, want, repin=repin):
            fresh = want
        if fresh != cmd:
            hook["command"] = fresh
            if fresh.startswith(_CAPTURE_GATE):
                hook["statusMessage"] = _CAPTURE_STATUS
            changed = True
    return changed


#: Where :func:`claude_code_hook_commands` says a user-level hook lives. Only
#: these commands carry a pinned path that ``repowise agents refresh`` rewrites.
CLAUDE_SETTINGS_LABEL = "~/.claude/settings.json"
_PLUGIN_EVENTS = (
    "SessionStart",
    "SubagentStart",
    "PreToolUse",
    "PostToolUse",
    "PostToolUseFailure",
    "Stop",
)


def claude_code_hook_commands(repo_path: Path | None = None) -> list[tuple[str, str]]:
    """``(where, command)`` for each repowise hook Claude Code runs here.

    User settings, every enabled repowise plugin and, with *repo_path*, the
    repo's ``settings.local.json``. Only hooks repowise writes count, never a
    user's own wrapper.
    """
    rows = [
        (CLAUDE_SETTINGS_LABEL, _hook_command(h))
        for h in _all_hooks(read_hooks_block(_claude_code_settings_path()))
        if _current_command(_hook_command(h)) is not None
    ]
    for event in _PLUGIN_EVENTS:
        for _, entries in _plugin_hook_entries(event):
            rows += [
                ("the repowise Claude Code plugin", _hook_command(h))
                for h in _all_hooks({event: entries})
                if _is_repowise_hook(h) or _is_rewrite_hook(h)
            ]
    if repo_path is not None:
        local = _all_hooks(read_hooks_block(claude_code_local_settings_path(repo_path)))
        rows += [
            (f"{Path(repo_path).name}/.claude/settings.local.json", _hook_command(h))
            for h in local
            if _is_coverage_hook(h) or _is_health_gate_hook(h)
        ]
    return rows


def _capture_entry() -> dict:
    return {
        "matcher": _CAPTURE_MATCHER,
        "hooks": [
            {
                "type": "command",
                "command": _capture_hook_command(),
                "timeout": 10,
                "statusMessage": _CAPTURE_STATUS,
            }
        ],
    }


def _is_capture_entry(entry: object) -> bool:
    if not isinstance(entry, dict) or entry.get("matcher") != _CAPTURE_MATCHER:
        return False
    entry_hooks = _hooks_of(entry)
    # The coverage and health-gate entries share the shell matcher; they are
    # repo-local today, but a sync here must never take one for this.
    return bool(entry_hooks) and all(
        _is_repowise_hook(h) and not _is_coverage_hook(h) and not _is_health_gate_hook(h)
        for h in entry_hooks
    )


def _repowise_plugin_paths() -> list[Path]:
    """Install paths of every enabled repowise Claude Code plugin."""
    try:
        settings_path = _claude_code_settings_path()
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        index_path = settings_path.parent / "plugins" / "installed_plugins.json"
        installed = json.loads(index_path.read_text(encoding="utf-8")).get("plugins") or {}
        enabled = settings.get("enabledPlugins") or {}
        keys = [k for k, on in enabled.items() if on and str(k).startswith("repowise@")]
        return [Path(i["installPath"]) for k in keys for i in installed.get(k) or []]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def _plugin_ships_capture_hook() -> bool:
    """Whether an enabled repowise plugin already carries the shell entry.

    Claude Code runs a plugin's hook and the same hook in settings.json
    separately, so installing ours beside the plugin's would start the shell
    twice on every shell call. Unreadable plugin state reads as "no": being
    wrong that way costs one extra shell start, never a missing prompt.
    """
    return any(
        _is_capture_entry(e) for _, entries in _plugin_hook_entries("PostToolUse") for e in entries
    )


def _plugin_hook_entries(event: str) -> list[tuple[Path, list]]:
    """``(hooks.json, entries)`` for each enabled repowise plugin's *event* hooks.

    Unreadable plugin state is skipped, so it reads as "the plugin does not
    ship it" and the settings entry stays the one that runs.
    """
    found: list[tuple[Path, list]] = []
    for path in _repowise_plugin_paths():
        hooks_file = path / "hooks" / "hooks.json"
        try:
            entries = json.loads(hooks_file.read_text(encoding="utf-8"))["hooks"][event]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if isinstance(entries, list):
            found.append((hooks_file, entries))
    return found


def _plugin_rewrite_hook() -> tuple[Path, str] | None:
    """``(hooks.json, matcher)`` of a plugin that ships the current rewrite hook.

    A plugin build with an older matcher does not count, so the settings entry
    (which install keeps current) stays the one that runs.
    """
    for hooks_file, entries in _plugin_hook_entries("PreToolUse"):
        if _rewrite_matcher(entries) == _REWRITE_MATCHER:
            return hooks_file, _REWRITE_MATCHER
    return None


def claude_code_plugin_ships_rewrite_hook() -> bool:
    """True when an enabled repowise plugin runs the rewrite hook itself."""
    return _plugin_rewrite_hook() is not None


def set_claude_code_capture_hook(enabled: bool) -> Path | None:
    """Add, refresh or remove the shell PostToolUse entry the capture prompt needs.

    The switch owns its own prerequisite: `decisions.capture_prompt` is a
    per-repository policy, but the hook it fires from is a per-install
    matcher, so turning the policy on without this writes a flag nothing
    reads. Where the repowise plugin already ships the entry, ours is left
    out (and removed), so the hook runs once. Returns the settings file when
    it changed, else ``None``.

    The entry is per *install* and ships on with the prompt: ``init``, the
    self-heal and the plugin all put it in place. Every repository on this
    machine pays a shell start on shell calls and nothing else, since the
    entry starts Python only for a commit or another Git operation that moves
    ``HEAD``, so a repository that turns the prompt off keeps the entry and
    stays silent.
    """
    settings_path = _claude_code_settings_path()
    if not settings_path.exists():
        return None
    try:
        existing = load_existing_config(settings_path)
    except Exception:
        return None

    want = enabled and not _plugin_ships_capture_hook()
    hooks = existing.setdefault("hooks", {}) if want else existing.get("hooks")
    if not isinstance(hooks, dict):
        return None
    entries = hooks.get("PostToolUse")
    if not isinstance(entries, list):
        if not want:
            return None
        entries = []
        hooks["PostToolUse"] = entries

    if not _sync_capture_entry(entries, want):
        return None
    if not entries:
        hooks.pop("PostToolUse", None)
    if not hooks:
        existing.pop("hooks", None)
    return settings_path if _write_settings(settings_path, existing) else None


def _without_commands(entry: dict) -> object:
    """*entry* with each command replaced by the form this release writes for it."""
    copy = json.loads(json.dumps(entry))
    for hook in _hooks_of(copy):
        cmd = _hook_command(hook)
        if cmd:
            hook["command"] = _current_command(cmd) or cmd
    return copy


def _sync_capture_entry(entries: list, want: bool) -> bool:
    """Leave exactly the current capture entry in *entries* when *want*, else none.

    An entry from an older release starts Python on every shell call, so it is
    replaced rather than kept. Returns whether *entries* changed.
    """
    ours = [e for e in entries if _is_capture_entry(e)]
    # Commands compare by kind: _refresh_hook_commands owns which path they pin.
    if [_without_commands(e) for e in ours] == (
        [_without_commands(_capture_entry())] if want else []
    ):
        return False
    entries[:] = [e for e in entries if not _is_capture_entry(e)]
    if want:
        entries.append(_capture_entry())
    return True


def claude_code_capture_hook_installed() -> bool:
    """Whether the shell PostToolUse entry is present, ours or the plugin's."""
    if _plugin_ships_capture_hook():
        return True
    settings_path = _claude_code_settings_path()
    if not settings_path.exists():
        return False
    try:
        existing = load_existing_config(settings_path)
    except Exception:
        return False
    hooks = existing.get("hooks")
    if not isinstance(hooks, dict):
        return False
    entries = hooks.get("PostToolUse")
    return isinstance(entries, list) and any(_is_capture_entry(e) for e in entries)


def _session_start_entry() -> dict:
    return {
        "matcher": _SESSION_START_MATCHER,
        "hooks": [
            {
                "type": "command",
                "command": _augment_hook_command(),
                "timeout": 10,
                "statusMessage": "Loading repowise context...",
            }
        ],
    }


def _subagent_start_entry() -> dict:
    return {**_session_start_entry(), "matcher": _SUBAGENT_START_MATCHER}


def _backfill_event(hooks: dict, event: str, entry_factory) -> bool:
    """Add this event's augment entry if the install predates it.

    Preserves a user's own hooks on the same event by appending rather than
    replacing, and is a no-op once a repowise entry is present, so migration
    stays idempotent across runs.
    """
    existing = hooks.get(event)
    if existing is None:
        hooks[event] = [entry_factory()]
        return True
    if isinstance(existing, list) and not _has_repowise_hook(existing):
        existing.append(entry_factory())
        return True
    return False


def _stop_entry() -> dict:
    return {"hooks": [{"type": "command", "command": _stop_hook_command(), "timeout": 10}]}


def _plugin_ships_stop_hook() -> bool:
    """Whether an enabled repowise plugin already carries the Stop entry."""
    return any(_has_repowise_hook(entries) for _, entries in _plugin_hook_entries("Stop"))


def _failure_entry() -> dict:
    return {
        "matcher": _FAILURE_MATCHER,
        "hooks": [
            {
                "type": "command",
                "command": _augment_hook_command(),
                "timeout": 10,
                "statusMessage": "Checking codebase context...",
            }
        ],
    }


#: The repo-local coverage re-ingest entry (shell tools). ``--coverage-only``
#: runs that one surface, so it never revives the shell notices the narrowed
#: :data:`_AUGMENT_MATCHER` dropped. Its command is defined in core, which
#: tells it from a user's hook in a working-tree score.
_COVERAGE_HOOK_EVENTS = ("PostToolUse", "PostToolUseFailure")


def claude_code_local_settings_path(repo_path: Path) -> Path:
    """The repo's own, uncommitted Claude Code settings file."""
    return Path(repo_path) / ".claude" / "settings.local.json"


def _coverage_entry() -> dict:
    # Imported here: the hook's self-heal loads this module and must stay light.
    from repowise.core.owned_paths import COVERAGE_HOOK_COMMAND

    return {
        "matcher": SHELL_TOOL_MATCHER,
        "hooks": [
            {
                "type": "command",
                "command": COVERAGE_HOOK_COMMAND,
                "timeout": 10,
            }
        ],
    }


def _is_coverage_hook(hook: object) -> bool:
    return "--coverage-only" in _hook_command(hook) and _is_repowise_hook(hook)


def _health_gate_entry() -> dict:
    from repowise.core.owned_paths import HEALTH_GATE_HOOK_COMMAND

    return {
        "matcher": SHELL_TOOL_MATCHER,
        "hooks": [
            {
                "type": "command",
                "command": HEALTH_GATE_HOOK_COMMAND,
                # Above the gate's own 20 s budget, so the gate times out first and fails open.
                "timeout": 30,
            }
        ],
    }


def _is_health_gate_hook(hook: object) -> bool:
    return "--health-gate" in _hook_command(hook) and _is_repowise_hook(hook)


def claude_code_augment_installed() -> bool:
    """Whether ``~/.claude/settings.json`` carries the repowise augment hooks."""
    path = _claude_code_settings_path()
    try:
        hooks = load_existing_config(path).get("hooks") if path.exists() else None
    except Exception:
        return False
    post = hooks.get("PostToolUse") if isinstance(hooks, dict) else None
    return isinstance(post, list) and _has_repowise_hook(post)


def set_repo_coverage_hook(repo_path: Path, enabled: bool) -> Path | None:
    """Add or remove the coverage re-ingest entries in the repo's ``settings.local.json``.

    Claude Code delivers a shell command that exits non-zero, as a failing
    test run does, as ``PostToolUseFailure``, so the entry sits under both
    events. Repo-local because the per-shell-call process start is then paid
    only in a repository that ingests coverage; Claude Code merges hooks across
    settings files. Returns the file when it changed, else ``None``. A file
    this leaves empty is removed.
    """
    return _set_repo_local_hook(
        repo_path, enabled, _COVERAGE_HOOK_EVENTS, _coverage_entry, _is_coverage_hook
    )


def set_repo_health_gate_hook(repo_path: Path, enabled: bool) -> Path | None:
    """Add or remove the opt-in health-gate PreToolUse entry, as :func:`set_repo_coverage_hook`.

    Repo-local for the same reason: only a repository that turned the gate on
    pays a process start per shell call.
    """
    return _set_repo_local_hook(
        repo_path, enabled, ("PreToolUse",), _health_gate_entry, _is_health_gate_hook
    )


def repo_health_gate_hook_installed(repo_path: Path) -> bool:
    """Whether the repo's ``settings.local.json`` carries the health-gate entry."""
    settings = _read_local_settings(claude_code_local_settings_path(repo_path), False)
    hooks = settings.get("hooks") if isinstance(settings, dict) else None
    entries = hooks.get("PreToolUse") if isinstance(hooks, dict) else None
    if not isinstance(entries, list):
        return False
    return any(_is_health_gate_hook(h) for e in _own_entries(entries) for h in _hooks_of(e))


def _set_repo_local_hook(
    repo_path: Path, enabled: bool, events: tuple[str, ...], entry, is_ours
) -> Path | None:
    path = claude_code_local_settings_path(repo_path)
    settings = _read_local_settings(path, enabled)
    if settings is None or not _apply_local_entries(settings, enabled, events, entry, is_ours):
        return None
    return _write_or_remove(path, settings)


def _read_local_settings(path: Path, enabled: bool) -> dict | None:
    """The file's object, ``{}`` when absent and adding, ``None`` when there is nothing to read."""
    if not path.exists():
        return {} if enabled else None
    try:
        return load_existing_config(path)
    except Exception:
        return None


def _apply_local_entries(
    settings: dict, enabled: bool, events: tuple[str, ...], entry, is_ours
) -> bool:
    """Add or remove our entry under each event of *settings*, in place; whether it changed."""
    hooks = settings.setdefault("hooks", {}) if enabled else settings.get("hooks")
    if not isinstance(hooks, dict):
        return False
    changed = False
    for event in events:
        changed = _apply_local_entry(hooks, event, enabled, entry, is_ours) or changed
    if not hooks:
        settings.pop("hooks", None)
    return changed


def _own_entries(entries: list) -> list:
    """Ours only inside a shell-matcher entry: the same command elsewhere is someone else's."""
    return [e for e in entries if isinstance(e, dict) and e.get("matcher") == SHELL_TOOL_MATCHER]


def _apply_local_entry(hooks: dict, event: str, enabled: bool, entry, is_ours) -> bool:
    entries = hooks.setdefault(event, []) if enabled else hooks.get(event)
    if not isinstance(entries, list):
        return False
    own = _own_entries(entries)
    present = any(is_ours(h) for e in own for h in _hooks_of(e))
    changed = enabled != present
    if changed and enabled:
        entries.append(entry())
    elif changed:
        kept = list(own)
        _strip_hooks(kept, is_ours)
        dropped = [e for e in own if not any(e is k for k in kept)]
        entries[:] = [e for e in entries if not any(e is d for d in dropped)]
    if not entries:
        hooks.pop(event, None)
    return changed


def _write_or_remove(path: Path, settings: dict) -> Path | None:
    """Write *settings*, or remove the file when nothing is left in it."""
    if not settings:
        with contextlib.suppress(OSError):
            path.unlink()
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    return path if _write_settings(path, settings) else None


def install_claude_code_hooks() -> Path | None:
    """Register the augment hooks in ~/.claude/settings.json.

    PostToolUse enriches Grep/Glob results and emits
    Read-intelligence notices, and a shell entry asks for a decision after a
    commit and checks freshness after a commit, pull, merge, rebase or
    cherry-pick; SessionStart injects the live index-freshness
    context block; SubagentStart gives each subagent the steer;
    PostToolUseFailure carries the wrong-path rescue; Stop
    carries the opt-in decision ask, silent unless a repository turns on
    ``decisions.stop_prompt``. Existing user hooks are preserved.
    """
    settings_path = _claude_code_settings_path()

    post_hook_entry = {
        "matcher": _AUGMENT_MATCHER,
        "hooks": [
            {
                "type": "command",
                "command": _augment_hook_command(),
                "timeout": 10,
                "statusMessage": "Checking codebase context...",
            }
        ],
    }

    try:
        if settings_path.exists():
            existing = load_existing_config(settings_path)
        else:
            settings_path.parent.mkdir(parents=True, exist_ok=True)
            existing = {}

        hooks = existing.setdefault("hooks", {})

        # Drop any pre-existing legacy *augment* PreToolUse entry; augment
        # routes everything through PostToolUse. The distill rewrite hook
        # (`repowise-rewrite`) is a separate, opt-in PreToolUse entry managed
        # by install/uninstall_claude_code_rewrite_hook and must be preserved.
        pre_hooks = hooks.setdefault("PreToolUse", [])
        _strip_repowise_pretool(pre_hooks)
        if not pre_hooks:
            hooks.pop("PreToolUse", None)

        # PostToolUse: migrate legacy command + matcher, then add if missing.
        post_hooks = hooks.setdefault("PostToolUse", [])
        _migrate_legacy_hook(post_hooks)
        if not _has_repowise_hook(post_hooks):
            post_hooks.append(post_hook_entry)

        # SessionStart: live index-freshness context at session start.
        # SubagentStart: deferred steer context for subagents.
        # PostToolUseFailure: the wrong-path rescue.
        # All three go through the same helper as the self-heal, which leaves a
        # hand-written non-list value alone instead of iterating it into an
        # AttributeError the OSError handler below would not catch.
        _backfill_event(hooks, "SessionStart", _session_start_entry)
        _backfill_event(hooks, "SubagentStart", _subagent_start_entry)
        _backfill_event(hooks, "PostToolUseFailure", _failure_entry)
        if not _plugin_ships_stop_hook():
            _backfill_event(hooks, "Stop", _stop_entry)
        # The capture prompt ships on, so its shell entry is part of the
        # install, unless the plugin already runs the same one.
        _sync_capture_entry(post_hooks, not _plugin_ships_capture_hook())
        _refresh_hook_commands(hooks, repin=True)

        settings_path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
        return settings_path
    except OSError:
        return None


_REWRITE_HOOK_COMMAND = "repowise-rewrite"

#: The plugin's form of the rewrite hook. A plugin ships without the CLI, so it
#: gets the same silent-when-absent guard as :data:`_AUGMENT_HOOK_COMMAND`.
_PLUGIN_REWRITE_HOOK_COMMAND = (
    "if command -v repowise-rewrite >/dev/null 2>&1; then exec repowise-rewrite; fi"
)

# Current rewrite PreToolUse matcher, derived from the adapter's own tool-name
# set so the installed matcher and the gate that reads the payload cannot
# drift apart. Legacy Bash-only installs are widened in place. Safe at module
# scope for the same reason the Codex twin is: the adapter imports this module
# lazily, and its own imports are stdlib only.
_REWRITE_MATCHER = SHELL_TOOL_MATCHER
_LEGACY_REWRITE_MATCHERS = ("Bash",)


def install_claude_code_rewrite_hook() -> Path | None:
    """Register the distill PreToolUse rewrite hook (shell matcher).

    Idempotent; preserves user hooks and the augment PostToolUse entry.
    Returns the settings path on success, None on failure. Where an enabled
    repowise plugin already ships the hook, ours is left out (and removed) so
    each shell call is rewritten and counted once, and the plugin's
    ``hooks.json`` is returned.
    """
    plugin = _plugin_rewrite_hook()
    if plugin is not None:
        uninstall_claude_code_rewrite_hook()
        return plugin[0]
    settings_path = _claude_code_settings_path()
    pre_hook_entry = {
        "matcher": _REWRITE_MATCHER,
        "hooks": [
            {
                "type": "command",
                "command": _rewrite_hook_command(),
                "timeout": 5,
                "statusMessage": "Distilling command output...",
            }
        ],
    }

    try:
        if settings_path.exists():
            existing = load_existing_config(settings_path)
        else:
            settings_path.parent.mkdir(parents=True, exist_ok=True)
            existing = {}

        hooks = existing.setdefault("hooks", {})
        pre_hooks = hooks.setdefault("PreToolUse", [])
        changed = _migrate_legacy_rewrite_matcher(pre_hooks)
        if not _has_rewrite_hook(pre_hooks):
            pre_hooks.append(pre_hook_entry)
            changed = True
        changed = _refresh_hook_commands({"PreToolUse": pre_hooks}, repin=True) or changed
        if changed:
            settings_path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
        return settings_path
    except OSError:
        return None


# Permission allow rules for rewritten commands. A rewrite changes the
# command string, so the user's existing allowlist entries (e.g.
# ``Bash(git diff:*)``) stop matching the rewritten ``repowise distill …``
# and every approved family starts prompting again. One rule per shell tool
# covers the distill prefix; `repowise distill` runs the wrapped command
# unchanged, so the rule never widens what a command can do.
DISTILL_ALLOW_RULES = (
    "Bash(repowise distill:*)",
    "PowerShell(repowise distill:*)",
)


def add_claude_code_distill_allow_rules() -> Path | None:
    """Append the distill allow rules to ``permissions.allow`` (idempotent).

    Returns the settings path on success, None when settings.json exists but
    can't be read or written. Strictly additive — user rules are untouched.
    """
    settings_path = _claude_code_settings_path()
    try:
        if settings_path.exists():
            existing = load_existing_config(settings_path)
        else:
            settings_path.parent.mkdir(parents=True, exist_ok=True)
            existing = {}
    except Exception:
        return None

    permissions = existing.setdefault("permissions", {})
    if not isinstance(permissions, dict):
        return None
    allow = permissions.setdefault("allow", [])
    if not isinstance(allow, list):
        return None

    missing = [rule for rule in DISTILL_ALLOW_RULES if rule not in allow]
    if missing:
        allow.extend(missing)
        try:
            settings_path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
        except OSError:
            return None
    return settings_path


def uninstall_claude_code_distill_allow_rules() -> bool:
    """Remove the distill allow rules from ``permissions.allow`` in settings.json.

    Returns True when at least one rule was removed and saved, False otherwise.
    Strictly removes only rules matching DISTILL_ALLOW_RULES; user rules survive.
    """
    settings_path = _claude_code_settings_path()
    if not settings_path.exists():
        return False
    try:
        existing = load_existing_config(settings_path)
    except Exception:
        return False

    permissions = existing.get("permissions")
    if not isinstance(permissions, dict):
        return False
    allow = permissions.get("allow")
    if not isinstance(allow, list):
        return False

    initial_len = len(allow)
    allow[:] = [rule for rule in allow if rule not in DISTILL_ALLOW_RULES]
    if len(allow) == initial_len:
        return False

    if not allow:
        permissions.pop("allow", None)
    if not permissions:
        existing.pop("permissions", None)

    return _write_settings(settings_path, existing)


def _migrate_legacy_rewrite_matcher(hook_list: list) -> bool:
    """Widen legacy rewrite-hook matchers in place (``Bash`` → current)."""
    changed = False
    for entry in hook_list:
        hooks = _hooks_of(entry)
        only_rewrite = hooks and all(_is_rewrite_hook(h) for h in hooks)
        if only_rewrite and entry.get("matcher", "") in _LEGACY_REWRITE_MATCHERS:
            entry["matcher"] = _REWRITE_MATCHER
            changed = True
    return changed


def uninstall_claude_code_rewrite_hook() -> bool:
    """Remove the distill rewrite hook; True when something was removed."""
    settings_path = _claude_code_settings_path()
    if not settings_path.exists():
        return False
    try:
        existing = load_existing_config(settings_path)
    except Exception:
        return False

    hooks = existing.get("hooks")
    if not isinstance(hooks, dict):
        return False

    # Every event, not just ``PreToolUse``. We only ever write this hook there,
    # but ``claude_code_leftover_reason`` looks for it everywhere, so a hand-moved
    # or legacy entry under another event was found by the probe and unreachable
    # by the remover: an uninstall that reported KEPT forever and never
    # converged however many times it was run.
    changed = False
    for event, entries in list(hooks.items()):
        if not isinstance(entries, list) or not entries:
            continue
        if _strip_hooks(entries, _is_rewrite_hook):
            changed = True
            if not entries:
                hooks.pop(event, None)
    if not changed:
        return False
    if not hooks:
        existing.pop("hooks", None)

    return _write_settings(settings_path, existing)


def uninstall_claude_code_augment_hooks() -> bool:
    """Remove every repowise augment hook from settings.json, across all events.

    The sibling of :func:`uninstall_claude_code_rewrite_hook`, and deliberately
    a separate function: the rewrite hook is one opt-in entry under one event,
    while the augment hooks are installed across ``SessionStart``,
    ``SubagentStart``, ``PostToolUse``, ``PostToolUseFailure`` and ``Stop``.
    Sweeping every event with the same predicate is what keeps a future event
    from being missed here while ``install_claude_code_hooks`` grows one.

    Prunes as it goes, in the same order the file nests: our command out of an
    entry, an entry we emptied out of its event, an event we emptied out of
    ``hooks``, and ``hooks`` itself once nothing is left. Every hook the user
    wrote survives, including hooks under the same event as ours.
    """
    settings_path = _claude_code_settings_path()
    if not settings_path.exists():
        return False
    try:
        existing = load_existing_config(settings_path)
    except Exception:
        return False

    hooks = existing.get("hooks")
    if not isinstance(hooks, dict):
        return False

    changed = False
    for event, entries in list(hooks.items()):
        if not isinstance(entries, list) or not entries:
            # An event that was already empty is not one we emptied. Popping it
            # unconditionally deleted a key the user had written and counted as
            # a removal in a file holding none of our hooks.
            continue
        if _strip_hooks(entries, _is_repowise_hook):
            changed = True
            if not entries:
                hooks.pop(event, None)
    if not changed:
        return False
    if not hooks:
        existing.pop("hooks", None)

    return _write_settings(settings_path, existing)


def uninstall_claude_code_mcp_entry() -> bool:
    """Drop the user-scope ``mcpServers.repowise`` from ~/.claude.json, sparing sibling servers.

    Keyed on our exact server name, never on a prefix or on the entry's shape.
    A minimal edit: Claude Code owns the rest of the file.
    """
    import click

    from repowise.cli.agent_targets.formats.json_merge import remove_json_object_member
    from repowise.cli.agent_targets.types import FileAction

    try:
        action = remove_json_object_member(
            _claude_code_user_config_path(), "mcpServers", "repowise"
        )
    except (OSError, click.ClickException):
        return False
    return action is FileAction.REMOVED


def uninstall_claude_code_settings_mcp_entry() -> bool:
    """Drop the ``mcpServers.repowise`` older releases wrote into settings.json."""
    return _drop_repowise_server(_claude_code_settings_path())


def _drop_repowise_server(config_path: Path | None) -> bool:
    """Drop top-level ``mcpServers.repowise`` from *config_path*. True when the file changed.

    The wrapper goes when it empties; the file never does. These files are the
    user's or their client's, and an empty object there is still their file
    rather than a stub we left.
    """
    if config_path is None or not config_path.exists():
        return False
    try:
        existing = load_existing_config(config_path)
    except Exception:
        return False

    servers = existing.get("mcpServers")
    if not isinstance(servers, dict) or "repowise" not in servers:
        return False
    servers.pop("repowise")
    if not servers:
        existing.pop("mcpServers", None)

    return _write_settings(config_path, existing)


def uninstall_claude_desktop_mcp_entry() -> bool:
    """Drop ``mcpServers.repowise`` from Claude Desktop's config.

    The sibling of :func:`uninstall_claude_code_mcp_entry`, and easy to miss
    because the two live in different files on different platforms.
    ``install`` writes both (:func:`register_with_claude_desktop` and
    :func:`register_with_claude_code`), and leaving this one behind did more
    than leave a stale entry: ``detect`` reads it, so a removed Claude Code
    still reported a user-scope registration, ``refresh_wired_agents`` counted
    it as wired, and the next ``repowise doctor --repair`` silently reinstalled
    everything the uninstall had just removed.
    """
    return _drop_repowise_server(_claude_desktop_config_path())


def claude_code_user_config_leftover_reason() -> str | None:
    """Whether ~/.claude.json still holds the user-scope repowise entry. None when clean or absent."""
    config_path = _claude_code_user_config_path()
    if not config_path.exists():
        return None
    try:
        existing = load_existing_config(config_path)
    except Exception:
        return "the file could not be read, so whether our MCP entry is gone is unknown"
    servers = existing.get("mcpServers")
    if isinstance(servers, dict) and "repowise" in servers:
        return "our MCP registration was still present after the write"
    return None


def claude_code_leftover_reason() -> str | None:
    """Why settings.json still has repowise in it, read from disk. None when clean.

    The three uninstall helpers each return ``False`` for four different
    outcomes: nothing of ours was there, the file would not parse, the write
    raised, and the file does not exist. Collapsing those into "not found" told
    a user with an unparseable ``settings.json`` that we had looked and found
    nothing of ours, while our MCP registration and our hooks sat in it. That
    answer then fed the exit code, so the command printed "everything selected
    is gone" and exited zero over a file it had failed to touch.

    Scoped to ``settings.json`` alone. The Desktop config has its own probe and
    its own row: folding it in here produced a row whose path column named
    ``settings.json`` and whose reason talked about the Desktop config, over a
    settings file that was perfectly clean.
    """
    settings_path = _claude_code_settings_path()
    if not settings_path.exists():
        return None
    try:
        existing = load_existing_config(settings_path)
    except Exception:
        # Unreadable and unparseable are the cases this function exists for. We
        # cannot say what is in there, and "we cannot say" is not "it is clean".
        return "the file could not be read, so whether our entries are gone is unknown"

    servers = existing.get("mcpServers")
    if isinstance(servers, dict) and "repowise" in servers:
        return "our MCP registration was still present after the write"

    hooks = existing.get("hooks")
    if isinstance(hooks, dict):
        for entries in hooks.values():
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
                    continue
                for hook in entry["hooks"]:
                    if isinstance(hook, dict) and (
                        _is_repowise_hook(hook) or _is_rewrite_hook(hook)
                    ):
                        return "one of our hooks was still present after the write"

    permissions = existing.get("permissions")
    if isinstance(permissions, dict):
        allow = permissions.get("allow")
        if isinstance(allow, list) and any(r in DISTILL_ALLOW_RULES for r in allow):
            return "our distill permission rules were still present after the write"
    return None


def claude_desktop_leftover_reason() -> str | None:
    """Whether Claude Desktop's config still names us. None when clean or absent."""
    config_path = _claude_desktop_config_path()
    if config_path is None or not config_path.exists():
        return None
    try:
        existing = load_existing_config(config_path)
    except Exception:
        # Unparseable is not the same as ours. A JSONC Claude Desktop config is
        # ordinary, and reporting every one of them as a leftover made a clean
        # machine print "N path(s) still here" and exit 3 forever, because the
        # remover returns False on the same file and nothing ever converges.
        # So ask the bytes whether we are even mentioned.
        try:
            if b"repowise" not in config_path.read_bytes().lower():
                return None
        except OSError:
            return None
        return (
            "the Claude Desktop config could not be read and still mentions repowise, "
            "so whether our entry is gone is unknown"
        )
    servers = existing.get("mcpServers")
    if isinstance(servers, dict) and "repowise" in servers:
        return "our entry was still in the Claude Desktop config after the write"
    return None


def _write_settings(settings_path: Path, existing: dict) -> bool:
    """Write ``settings.json`` atomically. False when the write did not happen.

    Atomic because a single ``uninstall`` now performs three of these in a row
    on a long-lived file the user owns, and a truncated ``settings.json`` costs
    them every hook and every MCP server they have, not just ours.

    ``newline=None`` deliberately, which is the platform translation every other
    writer of this file already takes. Pinning it to ``\\n`` would have made an
    uninstall silently rewrite a Windows user's entire settings file from CRLF
    to LF, so the one command that is supposed to leave less behind would have
    touched every line of it.
    """
    from repowise.core.fsutils import atomic_write_text

    payload = json.dumps(existing, indent=2) + "\n"
    try:
        if settings_path.is_symlink():
            # Write through the link, not over it. The atomic path is a
            # temp-file rename, which would replace a dotfile manager's symlink
            # with a regular file and quietly detach settings.json from the
            # repo the user keeps it in. Losing atomicity on this one shape is
            # the smaller harm.
            settings_path.write_text(payload, encoding="utf-8")
        else:
            atomic_write_text(settings_path, payload, newline=None)
    except OSError:
        return False
    return True


def claude_code_rewrite_hook_installed() -> bool:
    """True when the distill rewrite hook is registered in settings.json."""
    return claude_code_rewrite_hook_matcher() is not None


def claude_code_rewrite_hook_matcher() -> str | None:
    """The matcher on the installed rewrite entry, or None when not installed.

    ``""`` is a real answer: an entry with no matcher at all. Presence and
    matcher say different things — an entry pointing at a tool name Claude
    Code no longer uses is registered and will never fire. An enabled
    repowise plugin that ships the hook counts as installed.
    """
    matcher = _settings_rewrite_matcher()
    if matcher is not None:
        return matcher
    plugin = _plugin_rewrite_hook()
    return plugin[1] if plugin is not None else None


def _settings_rewrite_matcher() -> str | None:
    settings_path = _claude_code_settings_path()
    if not settings_path.exists():
        return None
    try:
        existing = load_existing_config(settings_path)
    except Exception:
        return None
    hooks = existing.get("hooks")
    if not isinstance(hooks, dict):
        return None
    pre_hooks = hooks.get("PreToolUse")
    if not isinstance(pre_hooks, list):
        return None
    return _rewrite_matcher(pre_hooks)


def _hooks_of(entry: object) -> list:
    """The hook list on *entry*, or empty for any shape that is not one.

    The read helpers used this as ``entry.get("hooks", [])``, which assumes the
    entry is a dict and the value is iterable. Both assumptions are about a file
    the user owns, and the write half already stopped making them.
    """
    if not isinstance(entry, dict):
        return []
    hooks = entry.get("hooks")
    return hooks if isinstance(hooks, list) else []


def _hook_command(hook: object) -> str:
    """The command string on *hook*, or ``""`` for any shape that is not one.

    The predicates below index this rather than ``hook.get("command", "")``.
    The isinstance guards in :func:`_strip_hooks` cover the entry and the list
    but not the value the predicate reaches into, so a ``"command": 7`` in a
    file we did not write still raised ``TypeError`` out of the middle of an
    uninstall, after an earlier removal had already rewritten the file. That
    became reachable across every event once the rewrite-hook sweep stopped
    being confined to ``PreToolUse``.
    """
    if not isinstance(hook, dict):
        return ""
    command = hook.get("command")
    return command if isinstance(command, str) else ""


def _is_rewrite_hook(hook: dict) -> bool:
    return _REWRITE_HOOK_COMMAND in _hook_command(hook)


def _rewrite_matcher(hook_list: list) -> str | None:
    """Matcher of the first entry carrying our hook, or None if there is none."""
    for entry in hook_list:
        if any(_is_rewrite_hook(h) for h in _hooks_of(entry)):
            matcher = entry.get("matcher")
            return matcher if isinstance(matcher, str) else ""
    return None


def _has_rewrite_hook(hook_list: list) -> bool:
    return _rewrite_matcher(hook_list) is not None


def _strip_hooks(hook_list: list, predicate) -> bool:
    """Remove hooks matching *predicate* from a hook bucket in place.

    Every shape is guarded, which it did not used to need. This only ever ran
    over ``PreToolUse``, an event repowise writes and therefore knows the shape
    of. :func:`uninstall_claude_code_augment_hooks` now sweeps **every** event in
    the user's ``settings.json``, so one string or one null anywhere in a file
    we did not write used to raise ``AttributeError`` out of the middle of an
    uninstall, after an earlier removal had already rewritten the file.
    """
    changed = False
    for entry in list(hook_list):
        if not isinstance(entry, dict):
            continue
        inner = entry.get("hooks")
        if not isinstance(inner, list):
            continue
        kept = [h for h in inner if not (isinstance(h, dict) and predicate(h))]
        if len(kept) != len(inner):
            changed = True
            if kept:
                entry["hooks"] = kept
            else:
                hook_list.remove(entry)
    return changed


def _has_repowise_hook(hook_list: list) -> bool:
    """Check if a repowise hook is already registered, current or legacy."""
    return any(any(_is_repowise_hook(hook) for hook in _hooks_of(entry)) for entry in hook_list)


def _is_repowise_hook(hook: dict) -> bool:
    cmd = _hook_command(hook)
    return "repowise-augment" in cmd or "repowise augment" in cmd


def _strip_repowise_pretool(hook_list: list) -> bool:
    """Remove legacy *augment* PreToolUse entries from a hook bucket in place.

    Matches only the augment command names — the opt-in ``repowise-rewrite``
    PreToolUse hook is intentionally untouched.
    """
    return _strip_hooks(hook_list, _is_repowise_hook)


def _migrate_legacy_hook(hook_list: list) -> bool:
    """In-place migration of legacy PostToolUse entries to current shape."""
    changed = False
    for entry in hook_list:
        for hook in _hooks_of(entry):
            cmd = _hook_command(hook)
            # Both the old subcommand form and the unguarded console script
            # migrate to the guarded command, so an install predating the guard
            # stops emitting "command not found" without needing a re-init.
            if cmd in ("repowise augment", "repowise-augment"):
                hook["command"] = _augment_hook_command()
                changed = True
        if not isinstance(entry, dict):
            continue
        matcher = entry.get("matcher", "")
        entry_hooks = _hooks_of(entry)
        only_repowise = entry_hooks and all(_is_repowise_hook(h) for h in entry_hooks)
        if only_repowise and matcher in _LEGACY_AUGMENT_MATCHERS:
            entry["matcher"] = _AUGMENT_MATCHER
            changed = True
    return changed


def migrate_claude_code_hooks() -> bool:
    """Self-healing migration of legacy Claude Code hook entries."""
    settings_path = _claude_code_settings_path()
    if not settings_path.exists():
        return False

    try:
        existing = load_existing_config(settings_path)
    except Exception:
        return False

    hooks = existing.get("hooks")
    if not isinstance(hooks, dict):
        return False

    changed = False

    pre = hooks.get("PreToolUse")
    if isinstance(pre, list):
        if _strip_repowise_pretool(pre):
            changed = True
            if not pre:
                hooks.pop("PreToolUse", None)
        if _migrate_legacy_rewrite_matcher(pre):
            changed = True

    post = hooks.get("PostToolUse")
    if isinstance(post, list) and _migrate_legacy_hook(post):
        changed = True

    # An install predating one of the later events has the augment PostToolUse
    # entry but not that event's; backfill each. Gated on the augment hook so
    # migration never installs for someone who removed repowise hooks on
    # purpose.
    if isinstance(post, list) and _has_repowise_hook(post):
        if _backfill_event(hooks, "SessionStart", _session_start_entry):
            changed = True
        if _backfill_event(hooks, "SubagentStart", _subagent_start_entry):
            changed = True
        if _backfill_event(hooks, "PostToolUseFailure", _failure_entry):
            changed = True
        if not _plugin_ships_stop_hook() and _backfill_event(hooks, "Stop", _stop_entry):
            changed = True
        # The capture prompt ships on: add its shell entry, or refresh one an
        # older release wrote, unless the plugin already runs it.
        if _sync_capture_entry(post, not _plugin_ships_capture_hook()):
            changed = True

    if _refresh_hook_commands(hooks, repin=False):
        changed = True

    if not changed:
        return False

    try:
        settings_path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
    except OSError:
        return False
    return True
