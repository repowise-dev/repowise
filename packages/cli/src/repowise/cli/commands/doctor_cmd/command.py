"""The ``repowise doctor`` Click command entrypoint."""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

import click

from repowise.cli.exit_codes import IntendedExit
from repowise.cli.helpers import (
    console,
    err_console,
    resolve_command_target,
    silence_logs_for_machine_output,
)

from ._types import DoctorCheck
from .advisories import _print_cli_version_status
from .repo_checks import _run_repo_checks
from .workspace_checks import _run_workspace_checks


def _check_repair_flags(fmt: str, quick: bool) -> None:
    """``--repair`` writes, and needs the store drift ``--quick`` skips."""
    if fmt != "table":
        raise click.UsageError(
            "--repair is not supported with --format json (json mode is read-only)."
        )
    if quick:
        raise click.UsageError("--repair needs the store checks that --quick skips.")


def _doctor_repo(repo_path: Path, path: str | None, *, repair: bool, fmt: str, quick: bool) -> None:
    """One repository's checks, then the settings that fit it; exits 1 on a failed check."""
    from repowise.cli.commands.config_cmd import suggested_for, suggested_line

    all_ok, checks = _run_repo_checks(repo_path, repair, fmt=fmt, quick=quick)
    suggested = suggested_for(repo_path)
    if fmt != "table":
        payload = {
            "ok": all_ok,
            "checks": [c.as_json() for c in checks],
            "suggestions": [s.to_dict() for s in suggested],
        }
        click.echo(json.dumps(payload, indent=2))
    else:
        from repowise.core.setup_state import suggestions_unlocked

        line = suggested_line(len(suggested), path) if suggestions_unlocked(repo_path) else None
        if line:
            console.print(f"[dim]{line}[/dim]")
        console.print(_next_line(repo_path, checks))
    if not all_ok:
        raise IntendedExit(1, "check_failed")


def _next_line(repo_path: Path, checks: list[DoctorCheck]) -> str:
    """Where doctor hands over: ``repowise next``, with the setup steps the last read left.

    An index that cannot be read comes first: ``next`` reads it too.
    """
    from rich.markup import escape

    database = next((c for c in checks if c.id == "database" and not c.ok), None)
    if database is not None and database.fix:
        return f"[bold]Next:[/bold] {escape(database.fix)}"
    from repowise.core.analysis.actions.rules._text import plural
    from repowise.core.setup_state import read_setup_state

    left = read_setup_state(repo_path).get("open")
    what = "what is worth doing"
    if isinstance(left, int) and left:
        what = f"the {plural(left, 'setup step')} left"
    return f"[dim]Next: [bold]repowise next[/bold] lists {what}.[/dim]"


@click.command("doctor")
@click.argument("path", required=False, default=None)
@click.option(
    "--repair",
    is_flag=True,
    default=False,
    help="Fix what doctor can: an index behind HEAD (code index only, no paid calls), store "
    "drift, unusable settings, agent wiring.",
)
@click.option(
    "--workspace",
    "-w",
    is_flag=True,
    default=False,
    help="Force workspace mode (run checks against every repo in the workspace).",
)
@click.option(
    "--no-workspace",
    is_flag=True,
    default=False,
    help="Force single-repo mode even when invoked from a workspace.",
)
@click.option(
    "--format",
    "fmt",
    default="table",
    type=click.Choice(["table", "json"]),
    help="Output format. json is read-only (incompatible with --repair) and exits "
    "1 when any check fails.",
)
@click.option(
    "--quick",
    is_flag=True,
    default=False,
    help="Skip the slow checks: starting the MCP server and reconciling the "
    "vector and full-text stores. Incompatible with --repair.",
)
def doctor_command(
    path: str | None,
    repair: bool,
    workspace: bool,
    no_workspace: bool,
    fmt: str,
    quick: bool,
) -> None:
    """Check the install, the index and every agent's wiring.

    Prints the CLI version and whether `repowise` is on PATH, then one row per
    check: the git repo and .repowise/, settings, the database and its sync
    with the vector and full-text stores, providers, the post-commit and agent
    hooks, the Claude Code MCP server (started once, unless --quick, and again
    when --repair moved its entry), and each
    agent's MCP entry, including whether its command can be found. A failed
    check exits 1; a warning does not. --repair fixes what it can,
    checks again, and exits 1 when a check still fails or the update of an index
    behind HEAD did not finish.

    Auto-detects workspace mode when invoked from a workspace root. In
    workspace mode, runs the full check battery against each indexed repo
    and prints a per-repo table plus a workspace-level summary.
    """
    if repair:
        _check_repair_flags(fmt, quick)

    silencer = silence_logs_for_machine_output() if fmt != "table" else contextlib.nullcontext()
    with silencer:
        status = err_console if fmt != "table" else console

        target = resolve_command_target(
            path=path,
            workspace_flag=workspace,
            no_workspace_flag=no_workspace,
        )
        target.notice(status, command="doctor")

        if fmt == "table":
            # Advisory CLI update check, printed once above the repo check table(s).
            _print_cli_version_status()

        if not target.is_workspace:
            assert target.repo_path is not None
            _doctor_repo(target.repo_path, path, repair=repair, fmt=fmt, quick=quick)
            return

        # Workspace mode — iterate over every entry, run workspace-level
        # validation, and report a summary table at the end so the user knows
        # which repos need attention.
        assert target.ws_root is not None and target.ws_config is not None
        ws_root = target.ws_root
        ws_config = target.ws_config

        ws_issues = _run_workspace_checks(ws_root, ws_config, repair=repair, fmt=fmt)

        overall_ok = True
        not_indexed: list[str] = []
        all_checks: list[DoctorCheck] = []
        for entry in ws_config.repos:
            abs_path = (ws_root / entry.path).resolve()
            if not abs_path.is_dir():
                continue
            if not (abs_path / ".repowise").is_dir():
                not_indexed.append(entry.alias)
                continue
            if fmt == "table":
                console.print()
                console.print(
                    f"[bold]── {entry.alias}[/bold]  "
                    f"[dim]({entry.path})[/dim]"
                    + (
                        "  [bold cyan](primary)[/bold cyan]"
                        if entry.alias == ws_config.default_repo
                        else ""
                    )
                )
            ok, checks = _run_repo_checks(abs_path, repair, fmt=fmt, quick=quick)
            overall_ok = overall_ok and ok
            # The alias goes on the display name only; ids stay the check's own.
            all_checks.extend(c._replace(name=f"{entry.alias}: {c.name}") for c in checks)

        if fmt != "table":
            all_ok = overall_ok and not ws_issues and not not_indexed
            payload = {
                "ok": all_ok,
                "checks": [c.as_json() for c in all_checks],
                "workspace": {
                    "checked": True,
                    "issues": list(ws_issues),
                    "not_indexed": not_indexed,
                },
            }
            click.echo(json.dumps(payload, indent=2))
            if not all_ok:
                raise IntendedExit(1, "check_failed")
            return

        console.print()
        if not_indexed:
            console.print(f"[yellow]Not indexed:[/yellow] {', '.join(not_indexed)}")
            console.print("  Run [bold]repowise update --workspace[/bold] to index them.")
        if ws_issues and not repair:
            console.print(
                f"[yellow]{len(ws_issues)} workspace-level issue(s); "
                f"rerun with [bold]--repair[/bold] to attempt fixes.[/yellow]"
            )

        workspace_clean = not ws_issues and overall_ok and not not_indexed
        if workspace_clean:
            console.print("[bold green]Workspace healthy.[/bold green]")
        elif overall_ok and not ws_issues:
            console.print("[bold yellow]All indexed repos healthy; some repos unindexed.[/bold yellow]")
        else:
            console.print("[bold yellow]Some checks failed across the workspace.[/bold yellow]")
            raise IntendedExit(1, "check_failed")
