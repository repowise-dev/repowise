"""Generic MCP config helpers, plus the compatibility surface for the savers.

What lives here now is only what is genuinely agent-independent: how a
registration spells the repowise command, the standard ``mcpServers`` payload,
the ``.repowise/mcp.json`` write, and the Codex CLI process probes.

The per-editor ``save_*`` functions that used to hold 531 lines of flat
per-agent knowledge are now **delegators**. Their bodies live with the agent
they belong to, in ``repowise.cli.agent_targets.targets``, alongside that
agent's detection, uninstall and doctor logic. They are kept as names here for
one reason: they are a long-standing public surface with direct callers and
direct test coverage, and breaking that would be a second change riding along
with a rewrite whose whole value is that it changes nothing observable.

The property that matters is not that these names are gone — it is that a *new*
agent adds nothing to this module. Everything a fourth agent needs is a
descriptor file and a registry line.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path

from repowise.core.agents.identity import CODEX


def _looks_transient(path: Path) -> bool:
    """True when *path* lives somewhere that won't survive (temp, uvx cache).

    ``uvx repowise`` runs from an ephemeral cache environment; pinning a
    registration to it would break on the next cache eviction. Same for
    anything under the OS temp dir.
    """
    try:
        resolved = path.resolve()
    except OSError:
        return True
    try:
        if resolved.is_relative_to(Path(tempfile.gettempdir()).resolve()):
            return True
    except (OSError, ValueError):
        pass
    parts = {part.lower() for part in resolved.parts}
    # uv tool-run cache: ~/.cache/uv/archive-v0/... (POSIX) or
    # %LOCALAPPDATA%/uv/cache/archive-v0/... (Windows).
    return "uv" in parts and ("cache" in parts or ".cache" in parts)


def running_from_worktree() -> bool:
    """True when the running install lives inside a linked git worktree.

    A worktree (its ``.git`` is a file, not a directory) is a scratch checkout
    that gets removed, and the venv inside it with it. Per-user config already
    pointing at a live install keeps that install rather than moving to this
    one. Submodules also carry a ``.git`` file and are treated the same way.
    """
    try:
        # The folder, not the interpreter: a POSIX venv's python links out of it.
        here = Path(sys.executable).parent.resolve()
    except OSError:
        return False
    return any((d / ".git").is_file() for d in (here, *here.parents))


def resolve_repowise_command(script: str = "repowise") -> str:
    """Absolute path of the *running* install's console script, or the bare name.

    Registrations that store the bare command name are resolved via PATH at
    session start, so any shadow install (conda, old pip, pipx, uv tool)
    silently hijacks the MCP server. For **per-user** config files we pin
    the absolute path of the install that ran ``init`` instead. Repo-shared
    files (``.mcp.json``, ``.codex/config.toml``) use
    :func:`repo_shared_repowise_command`, which keeps the bare name whenever
    it launches.

    The lookup is the running interpreter's scripts directory (``Scripts``
    on Windows, ``bin`` elsewhere) — i.e. the venv/conda/pipx/uv-tool
    environment actually executing right now, never PATH. Falls back to the
    bare name when the script isn't there (e.g. ``python -m`` from a source
    checkout) or the location is transient (uvx cache, temp dir).
    """
    suffix = ".exe" if sys.platform == "win32" else ""
    try:
        candidate = Path(sys.executable).parent / f"{script}{suffix}"
        if candidate.is_file() and not _looks_transient(candidate):
            return str(candidate.resolve()).replace("\\", "/")
    except OSError:
        pass
    return script


def repo_shared_repowise_command(script: str = "repowise") -> str:
    """The command for a repo-shared file: the bare name when it launches, else pinned.

    Repo-shared files (``.mcp.json``, ``.vscode/mcp.json``, ``.cursor/mcp.json``,
    ``.codex/config.toml``) may be committed, so the bare name is preferred:
    every contributor's own install answers it. It is only a preference. When
    the bare name finds nothing on PATH, or only finds this install because a
    virtualenv or conda environment is activated in this shell (an editor
    started from the desktop does not inherit that), the entry would never start, so it gets the
    absolute path from :func:`resolve_repowise_command`. These files already
    name this checkout by absolute path, so the pinned command adds no new
    machine-specific detail.
    """
    import os

    from repowise.core.programs import find_program

    pinned = resolve_repowise_command(script)
    if pinned == script:
        return script
    found = find_program(script)
    if found is None:
        return pinned
    # An activated virtualenv or conda environment is on this shell's PATH only.
    for name in ("VIRTUAL_ENV", "CONDA_PREFIX"):
        env = os.environ.get(name, "").strip()
        if not env:
            continue
        try:
            if Path(found).resolve().is_relative_to(Path(env).resolve()):
                return pinned
        except (OSError, ValueError):
            pass
    return script


def hook_shell_command(script: str, run: str = "exec {}") -> str:
    """POSIX shell hook command that runs *script* from the install writing it.

    A hook that looked *script* up on PATH ran nothing when the script lived
    only beside a venv's interpreter, and its guard made that silent. This
    pins the absolute path from :func:`resolve_repowise_command`, keeps the
    PATH lookup as a fallback, and stays silent only when neither resolves
    (``repowise doctor`` reports that case). *run* is the invocation with
    ``{}`` where the script goes. For per-user config only, for the same
    reason as :func:`resolve_repowise_command`.
    """
    fallback = f"command -v {script} >/dev/null 2>&1; then {run.format(script)}"
    pinned = resolve_repowise_command(script)
    if pinned == script:
        return f"if {fallback}; fi"
    # Always quoted, so the path is found again by hook_script_resolves.
    quoted = "'" + pinned.replace("'", "'\"'\"'") + "'"
    return f"if [ -x {quoted} ]; then {run.format(quoted)}; elif {fallback}; fi"


def hook_direct_command(script: str, args: str) -> str:
    """The pinned script plus *args*, for hosts that run a hook command directly.

    Left unquoted so the same string runs under sh, cmd and PowerShell (a
    quoted first word is a string expression in PowerShell), which means a
    path with a space falls back to the bare name on PATH.
    """
    pinned = resolve_repowise_command(script)
    return f"{script if ' ' in pinned else pinned} {args}"


def repo_shared_hook_command(script: str, args: str) -> str:
    """*script* plus *args* for a repo-shared hook file, such as ``.codex/hooks.json``.

    The script follows :func:`repo_shared_repowise_command`: bare when PATH
    finds it, else pinned. Unquoted, as :func:`hook_direct_command` is, so a
    pinned path with a space falls back to the bare name.
    """
    command = repo_shared_repowise_command(script)
    return f"{script if ' ' in command else command} {args}"


def refreshed_direct_command(command: str, script: str, args: str, *, repin: bool) -> str | None:
    """The command to write in place of a :func:`hook_direct_command` one, or None.

    Only a command that is exactly ``<script or a path to it> <args>`` is
    touched. ``repin`` (install) points it at the running install; without it
    (the self-heal) only a bare name or a pinned path that is gone moves.
    """
    exe, _, rest = command.strip().partition(" ")
    name = exe.replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
    want = hook_direct_command(script, args)
    if name != script or rest != args or command == want:
        return None
    if repin or exe == script:
        return want
    return None if Path(exe).is_file() else want


def hook_script_resolves(command: str, script: str) -> bool:
    """Whether a hook *command* written for *script* would find it to run.

    True when its pinned path exists or *script* is on this process's PATH,
    which is the closest this side can get to the agent's own environment.
    """
    import shutil

    if any(Path(p).is_file() for p in hook_pinned_paths(command)):
        return True
    # An unquoted pinned path, as hook_direct_command and repo_shared_hook_command
    # write, runs that path or nothing: there is no PATH fallback behind it.
    first = command.split(maxsplit=1)[0] if command.strip() else ""
    if re.search(r"[\\/]", first):
        return Path(first).is_file()
    return shutil.which(script) is not None


def hook_pinned_paths(command: str) -> list[str]:
    """The quoted absolute script paths a hook *command* pins (empty when unpinned)."""
    import re

    found = re.findall(r"""['"]([^'"]*repowise-[a-z]+(?:\.exe)?)['"]""", command)
    return list(dict.fromkeys(found))


def generate_mcp_config(repo_path: Path | None, *, command: str | None = None) -> dict:
    """Generate MCP config JSON for a repository.

    Returns a dict in the standard mcpServers format. *command* defaults to
    :func:`repo_shared_repowise_command`, the bare ``repowise`` whenever it
    launches. Callers writing **per-user** config files should pass
    ``resolve_repowise_command()`` to pin the registration to the install
    that ran ``init``. A *repo_path* of None leaves the path out, so the
    server serves the repo it is launched in.
    """
    args = ["mcp", "--transport", "stdio"]
    if repo_path is not None:
        args.insert(1, str(repo_path.resolve()).replace("\\", "/"))
    return {
        "mcpServers": {
            "repowise": {
                "command": command or repo_shared_repowise_command(),
                "args": args,
                "description": (
                    "repowise: this repo's dependency graph, git history and recorded "
                    "decisions, so your agent reads less and answers from evidence"
                ),
            }
        }
    }


# ---------------------------------------------------------------------------
# Codex CLI process probes
#
# Not writers, so they stay here: they answer "is this agent usable on this
# machine" for the UI and for init's prompts, and both callers want them
# without importing the target.
# ---------------------------------------------------------------------------


def resolve_codex_executable() -> str | None:
    """Return the executable path used to launch Codex, or None if unavailable."""

    return CODEX.which()


def is_codex_cli_installed() -> bool:
    """Return True when the Codex CLI is on PATH and runnable."""

    codex_cmd = resolve_codex_executable()
    if not codex_cmd:
        return False
    try:
        result = subprocess.run(
            [codex_cmd, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def is_codex_logged_in() -> bool:
    """Return True when the local Codex CLI reports an authenticated session.

    An unknown answer (login check skipped while offline) is not signed in.
    """

    return is_codex_cli_installed() and CODEX.is_logged_in() is True


# ---------------------------------------------------------------------------
# Generic writes
# ---------------------------------------------------------------------------


def save_mcp_config(repo_path: Path) -> Path:
    """Save MCP config to .repowise/mcp.json and return the path.

    Agent-independent: this is repowise's own copy of the payload, not any
    particular host's config, so it stays here rather than moving to a target.
    """
    from repowise.cli.agent_targets.formats.json_merge import write_json_config

    repowise_dir = repo_path / ".repowise"
    repowise_dir.mkdir(parents=True, exist_ok=True)
    config_path = repowise_dir / "mcp.json"
    write_json_config(config_path, generate_mcp_config(repo_path))
    return config_path


def merge_mcp_entry(config_path: Path, new_entry: dict, *, keep_command: bool = True) -> bool:
    """Merge *new_entry* into the mcpServers block of *config_path*.

    Creates the file if it doesn't exist. Returns True on success.

    The per-server merge is deep: generated fields overwrite stored ones
    (except a working repo-shared command when *keep_command* is true), while
    user-added keys such as an ``env`` block are preserved across
    re-registration (see ``formats.json_merge.merge_server_entries``).
    """
    from repowise.cli.agent_targets.formats.json_merge import (
        merge_server_entries,
        write_json_config,
    )

    try:
        if config_path.exists():
            existing = load_existing_config(config_path)
        else:
            config_path.parent.mkdir(parents=True, exist_ok=True)
            existing = {}

        servers = dict(existing.get("mcpServers", {}))
        merge_server_entries(servers, new_entry, keep_command=keep_command)
        existing["mcpServers"] = servers
        write_json_config(config_path, existing)
        return True
    except OSError:
        return False


def load_existing_config(config_path: Path) -> dict:
    """Load an existing JSON config without silently replacing bad content."""
    from repowise.cli.agent_targets.formats.json_merge import load_json_object

    return load_json_object(config_path)


def read_hooks_block(path: Path) -> object:
    """The ``hooks`` block of an agent's JSON hook file; None when absent or unreadable."""
    if not path.is_file():
        return None
    try:
        return load_existing_config(path).get("hooks")
    except Exception:  # a broken file is reported by the checks that own it
        return None


# ---------------------------------------------------------------------------
# Per-agent delegators
#
# Each forwards to the target that owns the format. See the module docstring
# for why the names survive the move.
# ---------------------------------------------------------------------------


def generate_codex_mcp_server_config(repo_path: Path) -> dict[str, object]:
    """Generate the Codex config.toml server table for repowise."""
    from repowise.cli.agent_targets.targets import codex

    return codex.server_table(repo_path)


def generate_codex_hooks_config() -> dict[str, object]:
    """Generate project-local Codex hooks for repowise context and freshness checks."""
    from repowise.cli.agent_targets.targets import codex

    return codex.hooks_config()


def enable_codex_hooks_feature(repo_path: Path) -> Path:
    """Enable Codex hooks in project-local .codex/config.toml."""
    from repowise.cli.agent_targets.targets import codex

    return codex.enable_hooks_feature(repo_path).path


def save_codex_mcp_config(repo_path: Path) -> Path:
    """Merge the repowise MCP server into project-local .codex/config.toml."""
    from repowise.cli.agent_targets.targets import codex

    return codex.write_server_config(repo_path).path


def save_codex_hooks_config(repo_path: Path) -> Path:
    """Merge repowise hooks into project-local .codex/hooks.json."""
    from repowise.cli.agent_targets.targets import codex

    return codex.write_hooks_config(repo_path)[0].path


def save_root_mcp_config(repo_path: Path) -> Path:
    """Write .mcp.json at repo root for MCP clients that support discovery."""
    from repowise.cli.agent_targets.targets import claude_code

    return claude_code.write_project_mcp_config(repo_path).path


def generate_vscode_mcp_server_entry(repo_path: Path) -> dict:
    """Generate the VS Code ``.vscode/mcp.json`` server entry for repowise."""
    from repowise.cli.agent_targets.targets import vscode

    return vscode.server_entry(repo_path)


def save_vscode_mcp_config(repo_path: Path) -> Path:
    """Merge the repowise server into ``.vscode/mcp.json`` and return the path.

    Raises ``ValueError`` when an existing file is not strict JSON (VS Code
    allows JSONC comments) or is not shaped as expected, so callers can skip the
    merge without destroying the file.
    """
    from repowise.cli.agent_targets.targets import vscode

    return vscode.write_mcp_config(repo_path).path


def save_vscode_extensions_config(repo_path: Path) -> Path:
    """Recommend the repowise extension in ``.vscode/extensions.json``.

    Raises ``ValueError`` on a file that is not strict JSON, for the same reason
    as :func:`save_vscode_mcp_config`.
    """
    from repowise.cli.agent_targets.targets import vscode

    return vscode.write_extensions_config(repo_path).path


__all__ = [
    "enable_codex_hooks_feature",
    "generate_codex_hooks_config",
    "generate_codex_mcp_server_config",
    "generate_mcp_config",
    "generate_vscode_mcp_server_entry",
    "is_codex_cli_installed",
    "is_codex_logged_in",
    "load_existing_config",
    "merge_mcp_entry",
    "resolve_codex_executable",
    "resolve_repowise_command",
    "save_codex_hooks_config",
    "save_codex_mcp_config",
    "save_mcp_config",
    "save_root_mcp_config",
    "save_vscode_extensions_config",
    "save_vscode_mcp_config",
]
