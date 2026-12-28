"""``repowise mcp`` — Start the MCP server for editor integration."""

from __future__ import annotations

import os
from pathlib import Path

import click

from repowise.cli.errors import reasoned_error
from repowise.cli.helpers import console, find_repowise_repo_root, resolve_repo_path, warn
from repowise.cli.ui import load_dotenv
from repowise.core.repo_config import has_repo_index


def _borrowed_index(start: Path, found: Path) -> tuple[Path, Path] | None:
    """``(worktree, main checkout)`` when *start* is in a linked worktree with
    no index of its own whose main checkout is indexed, else ``None``.

    *found* is the directory the server would otherwise serve. An index at or
    under the worktree's top level is the worktree's own and wins.
    """
    from repowise.cli._helpers.paths import borrowed_index_base
    from repowise.core.git_head import find_checkout

    checkout = find_checkout(start)
    if checkout is None:
        return None
    root = checkout.root
    if (found / ".repowise").is_dir() and found.resolve().is_relative_to(root):
        return None
    base = borrowed_index_base(root)
    return (root, base) if base is not None else None


def _workspace_summary(path: Path, *, no_workspace: bool = False) -> dict[str, object] | None:
    if no_workspace:
        return None
    # Deferred so ``repowise mcp --help`` skips the server module. Same detection
    # the server runs, so the banner names the repo that is actually served.
    from repowise.server.mcp_server._server import _detect_workspace

    workspace_root, ws_config, repo_alias = _detect_workspace(str(path))
    if ws_config is None:
        return None

    return {
        "workspace_root": workspace_root,
        "default_repo": repo_alias,
        "aliases": ws_config.repo_aliases(),
    }


#: Transports the MCP spec has moved past, mapped to what replaces them. SSE
#: stays selectable for now because editor and client configs already name it
#: on disk, and removing it outright turns a working config into a startup
#: failure with no migration window. The notice names the replacement rather
#: than the transport being withdrawn.
_DEPRECATED_TRANSPORTS = {"sse": "streamable-http"}


def _print_network_startup(
    transport: str,
    repo_path: Path,
    host: str,
    port: int,
    workspace: dict[str, object] | None,
) -> None:
    replacement = _DEPRECATED_TRANSPORTS.get(transport)
    if replacement is not None:
        console.print(
            f"[yellow]--transport {transport} is deprecated and will be removed "
            f"in a future release; use --transport {replacement}.[/yellow]"
        )
    label = "streamable HTTP" if transport == "streamable-http" else "SSE"
    endpoint = "mcp" if transport == "streamable-http" else "sse"
    console.print(
        f"[bold green]Starting repowise MCP server ({label})[/bold green]\n"
        f"URL: http://{host}:{port}/{endpoint}"
    )

    if not os.environ.get("REPOWISE_API_KEY") and host in ("0.0.0.0", "::"):
        console.print(
            "[bold yellow]SECURITY WARNING:[/bold yellow] MCP server is binding to "
            f"[bold]{host}[/bold] without REPOWISE_API_KEY set. "
            "All tools are unauthenticated and network-accessible. "
            "Set REPOWISE_API_KEY or bind to 127.0.0.1."
        )

    if workspace is not None:
        aliases = workspace["aliases"]
        repo_list = ", ".join(aliases) if isinstance(aliases, list) else ""
        console.print(
            f"Workspace: {workspace['workspace_root']}\n"
            f"Default repo: {workspace['default_repo'] or 'none'}\n"
            f"Repos: {repo_list or 'none'}"
        )
        if transport == "streamable-http":
            console.print(f"Per-project URL: http://{host}:{port}/{endpoint}?repo=<alias>")
    else:
        console.print(f"Repo: {repo_path}")


@click.command("mcp")
@click.argument("path", required=False, default=None)
@click.option(
    "--transport",
    type=click.Choice(["stdio", "sse", "streamable-http"]),
    default="stdio",
    help=(
        "Transport protocol: stdio (Claude Code/Codex/Cursor), "
        "streamable-http (HTTP clients), or sse (deprecated, use "
        "streamable-http)."
    ),
)
@click.option(
    "--port",
    type=int,
    default=7338,
    help="Port for HTTP/SSE transports (default: 7338).",
)
@click.option(
    "--host",
    default=None,
    help=(
        "Host to bind for HTTP/SSE transports. Defaults to the REPOWISE_HOST "
        "environment variable, or 127.0.0.1. Use 0.0.0.0 to listen on all "
        "interfaces (without REPOWISE_API_KEY a security warning will be printed)."
    ),
)
@click.option(
    "--tools",
    default=None,
    help=(
        "Override which tools this server entry lists, for its client. Name "
        "a profile (core, lean, standard, all), optionally followed by +name "
        "or -name (e.g. 'core,+get_health'); +name or -name alone adjusts the "
        "client's default (e.g. '+get_dependency_path,-get_dead_code'); plain "
        "names are the exact list. Overrides the mcp.tools config block. "
        "Unset: Claude Code gets 'standard', other clients 'core'."
    ),
)
@click.option(
    "--all",
    "all_tools",
    is_flag=True,
    default=False,
    help="Expose every tool eligible in the current repository/workspace mode.",
)
@click.option(
    "--no-workspace",
    is_flag=True,
    default=False,
    help=(
        "Force single-repo mode even when the path is inside a workspace. "
        "Useful for nested indexed repos that should not inherit the "
        "enclosing workspace's default repo."
    ),
)
def mcp_command(
    path: str | None,
    transport: str,
    port: int,
    host: str | None,
    tools: str | None,
    all_tools: bool,
    no_workspace: bool,
) -> None:
    """Start the MCP server for editor integration.

    Exposes a curated set of tools for querying the repowise wiki via the MCP
    protocol: ten by default in single-repo mode, plus one more by default
    in workspace mode. Seven more are opt-in via ``--tools`` or the
    ``mcp.tools`` config block. Clients other than Claude Code, which load
    every tool schema up front, are listed the five core tools unless a
    profile is chosen. Supports stdio
    (for Claude Code, Codex, Cursor), streamable HTTP, and the deprecated
    SSE transport.

    Loads ``<repo>/.repowise/.env`` into the environment before starting so
    that MCP tools (e.g. ``get_answer``) can resolve the configured LLM
    provider and API keys.

    Examples:

    
        repowise mcp                     # stdio, current directory
        repowise mcp /path/to/repo       # stdio, specific repo
        repowise mcp --tools +get_execution_flows  # default set plus one
        repowise mcp --tools lean        # six-tool agent-lean profile
        repowise mcp --tools core,+get_health  # core profile plus one
        repowise mcp --all               # every available tool
        repowise mcp --no-workspace      # force single-repo mode
        repowise mcp --transport streamable-http  # HTTP on port 7338
    """
    try:
        _start(path, transport, port, host, tools, all_tools, no_workspace)
    except ImportError as exc:
        # The reads before the server starts (workspace detection, worktree
        # lookup) import the server package too, so a partial install fails
        # here as often as in the server itself. Same one-line refusal.
        if _own_module(exc):
            raise
        from repowise.cli.platform import telemetry

        # The literal, not the server's constant: its module may be the one missing.
        telemetry.add_command_outcome(transport=transport, transport_outcome="server_refused")
        raise _missing_module_error(exc) from exc


def _start(
    path: str | None,
    transport: str,
    port: int,
    host: str | None,
    tools: str | None,
    all_tools: bool,
    no_workspace: bool,
) -> None:
    """Resolve the repository and workspace, then serve it."""
    if path is None:
        repo_path = find_repowise_repo_root(Path.cwd()) or resolve_repo_path(None)
    else:
        repo_path = resolve_repo_path(path)
    borrowed = _borrowed_index(Path.cwd() if path is None else repo_path, repo_path)
    if borrowed is not None:
        worktree, repo_path = borrowed
    load_dotenv(repo_path)

    workspace = _workspace_summary(repo_path, no_workspace=no_workspace)
    if borrowed is not None and workspace is None:
        from repowise.server.mcp_server import _checkout

        # Ceiling: single-repo only; a workspace server answers a worktree
        # path passed as `repo`, and a default caller there needs the
        # registry to know which member the worktree belongs to.
        _checkout.serve_worktree(worktree, repo_path)
    if workspace is None and not has_repo_index(repo_path):
        warn(
            f"No .repowise directory found at {repo_path}.\nRun 'repowise init' first to generate documentation."
        )

    resolved_host = host or os.environ.get("REPOWISE_HOST", "127.0.0.1")

    if transport in {"sse", "streamable-http"}:
        _print_network_startup(transport, repo_path, resolved_host, port, workspace)
    else:
        # stdio mode — no console output (it would corrupt the protocol)
        pass

    tools_override: str | None = "all" if all_tools else tools
    _serve_and_record(
        transport=transport,
        repo_path=str(repo_path),
        host=resolved_host,
        port=port,
        tools=tools_override,
        workspace_mode=not no_workspace,
    )


def _reinstall_command() -> str:
    """The command that reinstalls repowise the way this copy was installed."""
    import sys

    from repowise.core import extras

    method = extras.detect_install_method()
    if method == extras.UV_TOOL:
        return "uv tool install --reinstall repowise"
    if method == extras.PIPX:
        return "pipx reinstall repowise"
    if method == extras.EDITABLE:
        return "uv sync (from the source checkout)"
    return f'"{sys.executable}" -m pip install --force-reinstall repowise'


def _own_module(exc: ImportError) -> bool:
    """Whether the import that failed is one of repowise's own modules."""
    return bool(exc.name) and (exc.name == "repowise" or exc.name.startswith("repowise."))


def _missing_module_error(exc: ImportError) -> click.ClickException:
    """One line naming the missing module and the fix, instead of a traceback.

    An MCP host restarts a server that dies at startup, so a partial install
    printed the same traceback on every restart. The line names what is
    missing and how to repair it, and the exit carries a reason.
    """
    from repowise.cli._hidden_dependency import hidden_dependency

    if hidden := hidden_dependency(exc):
        return reasoned_error(
            f"repowise mcp cannot start: {hidden[0]}",
            reason="missing_dependency",
            next_step=f"{hidden[1]} An editor starts the server with its own environment, "
            "so clear it there too.",
        )
    missing = f"the module '{exc.name}'" if exc.name else "a module it imports"
    return reasoned_error(
        f"repowise mcp cannot start: {missing} is missing or broken in this install "
        f"({exc}). Reinstall repowise with: {_reinstall_command()}  Then run "
        "'repowise doctor' to check the server starts.",
        reason="missing_dependency",
    )


def _release_closed_pipes() -> None:
    """Point the closed standard streams at devnull once the session is over.

    A client that closed its end of stdout or stderr leaves data the
    interpreter's final flush cannot write, and Python then exits 120, which a
    host reads as a crash of a session that ended normally. stdout carries
    nothing but frames, so it is always released. stderr is released only when
    a flush shows it is gone, so a live one keeps whatever is written to it on
    the way out. The same fix the root group applies to a piped command whose
    reader went away.
    """
    import contextlib
    import sys

    streams = [sys.stdout]
    try:
        if sys.stderr is not None:
            sys.stderr.flush()
    except (OSError, ValueError):
        streams.append(sys.stderr)
    for stream in streams:
        if stream is None:  # pythonw has no standard streams
            continue
        with contextlib.suppress(OSError, ValueError):
            target = stream.fileno()
            devnull = os.open(os.devnull, os.O_WRONLY)
            # A target already closed hands its own number back to the open.
            if devnull != target:
                try:
                    os.dup2(devnull, target)
                finally:
                    os.close(devnull)


def _serve_and_record(*, transport: str, **run_kwargs: object) -> None:
    """Run the MCP server and record how its session ended."""
    try:
        from repowise.server.mcp_server import run_mcp
        from repowise.server.mcp_server._server import StoreUnavailableError
        from repowise.server.mcp_server._transport import (
            CLIENT_CLOSED,
            SERVER_FAULT,
            SERVER_REFUSED,
            SERVER_STOPPED,
        )
    except ImportError as exc:
        raise _missing_module_error(exc) from exc

    # Which of the ways a session can end this one was. Recorded in a finally
    # so a fault is reported as one: leaving the field off for every failed
    # session would make its absence mean either "faulted" or "older build".
    outcome = SERVER_FAULT
    try:
        outcome = run_mcp(transport=transport, **run_kwargs)
        if outcome == CLIENT_CLOSED:
            _release_closed_pipes()
    except StoreUnavailableError as exc:
        # Only when even the empty in-memory store would not open; a store
        # that cannot open is otherwise served as every tool's answer. One
        # line on stderr and exit 1, not a traceback the host respawns on.
        # The reason slug becomes the event's failure_reason. A deliberate
        # exit with a reason, so not counted as a fault.
        outcome = SERVER_REFUSED
        raise reasoned_error(str(exc), reason=exc.reason) from exc
    except ImportError as exc:
        # A dependency the surface or the transport loads is missing. The same
        # refusal as above: the install cannot be served until it is repaired.
        # A failed import inside repowise itself is a bug, not an install
        # problem, and stays a fault.
        if _own_module(exc):
            raise
        outcome = SERVER_REFUSED
        raise _missing_module_error(exc) from exc
    except KeyboardInterrupt:
        # Ctrl-C, or a host stopping its server that way: a stop, not a fault.
        outcome = SERVER_STOPPED
        raise
    finally:
        from repowise.cli.platform import telemetry
        from repowise.server.mcp_server import _state

        store_error = _state._store_error
        telemetry.add_command_outcome(
            transport=transport,
            transport_outcome=outcome,
            served_no_index=bool(_state._serving_no_index),
            # The same slug the exit used to carry, on a session that served.
            **({"failure_reason": store_error.reason} if store_error is not None else {}),
        )
