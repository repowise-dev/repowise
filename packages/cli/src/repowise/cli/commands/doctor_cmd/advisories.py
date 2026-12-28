"""Advisory-only doctor signals (never flip the pass/fail outcome)."""

from __future__ import annotations

from rich.table import Table

from repowise.cli.helpers import console


def _print_cli_version_status() -> None:
    """Print a best-effort CLI update-check line.

    Advisory only: an outdated CLI is informational, not a broken repo, so this
    never affects doctor's pass/fail outcome and never fails on network errors.
    Runs once per invocation (the CLI version is global, not per-repo).
    """
    try:
        from repowise.cli.update_check import (
            get_cli_update_check,
            path_fix,
            windows_upgrade_caveat,
        )

        check = get_cli_update_check()
    except Exception:
        return  # never let the update check break doctor

    # Show the full running command and resolved path verbatim — they can
    # differ (e.g. a stale shim on PATH vs the venv that launched this process),
    # and surfacing that mismatch is the point of this row.
    on_path = check.resolved_executable is not None
    path_detail = f"path {check.resolved_executable}" if on_path else "not on PATH"
    running = check.running_executable or "?"

    if check.latest_version is None:
        version = f"current {check.current_version}, could not check latest version"
    elif check.update_available:
        version = f"current {check.current_version}, latest {check.latest_version}"
    else:
        version = f"current {check.current_version} (latest)"
    # Off PATH is a warning: every agent entry and hook that names the bare
    # `repowise` cannot start it.
    warn = bool(check.update_available) or not on_path
    status = "[yellow]WARN[/yellow]" if warn else "[green]OK[/green]"
    detail = f"{version}, {path_detail}, running {running}"

    table = Table(show_header=False, box=None, pad_edge=False)
    table.add_column(style="cyan")
    table.add_column()
    table.add_column()
    table.add_row("CLI version", status, detail)
    console.print(table)

    if not on_path:
        fix = path_fix()
        console.print(
            "  [yellow]repowise is not on PATH[/yellow], so an agent or hook started from "
            f"this shell cannot find `repowise`. To fix, {fix}."
        )
    if check.update_available:
        from repowise.cli.platform import telemetry

        telemetry.add_command_outcome(update_notice_shown=True)
        caveat = windows_upgrade_caveat()
        if caveat:
            console.print(f"  [dim]{caveat}[/dim]")
        console.print(f"  [yellow]Update available:[/yellow] {check.suggested_command}")
        console.print("  [dim]Restart Claude/Codex/Cursor or any MCP client after updating.[/dim]")
