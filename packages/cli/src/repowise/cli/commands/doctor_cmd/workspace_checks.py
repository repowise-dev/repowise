"""Workspace-level doctor checks (per-entry drift, MCP registration)."""

from __future__ import annotations

from pathlib import Path as _DoctorPath

from rich.markup import escape
from rich.table import Table

from repowise.cli.helpers import console


def _print_rows(rows: list[tuple[str, str, str]], title: str) -> None:
    table = Table(title=title)
    table.add_column("Repo", style="cyan")
    table.add_column("Status")
    table.add_column("Detail")
    for row in rows:
        table.add_row(*row)
    console.print(table)


def _check_entries(
    ws_root: _DoctorPath, ws_config
) -> tuple[list[tuple[str, str, str]], list[str], list[str], list[tuple[str, str]]]:
    """``(table rows, issues, dead aliases, (alias, path) without a state.json)``."""
    from repowise.core.workspace.update import read_state_commit

    rows: list[tuple[str, str, str]] = []
    issues: list[str] = []
    dead_entries: list[str] = []
    missing_state: list[tuple[str, str]] = []
    for entry in ws_config.repos:
        abs_path = (ws_root / entry.path).resolve()

        # Dir & git presence
        if not abs_path.is_dir():
            rows.append((entry.alias, "[red]MISSING[/red]", f"directory not found: {entry.path}"))
            dead_entries.append(entry.alias)
            issues.append(f"{entry.alias}: missing directory")
            continue
        if not (abs_path / ".git").exists():
            rows.append((entry.alias, "[yellow]WARN[/yellow]", "not a git repo"))
            issues.append(f"{entry.alias}: not a git repo")

        # State drift
        disk_commit = read_state_commit(abs_path)
        cfg_commit = entry.last_commit_at_index
        if disk_commit and cfg_commit and disk_commit != cfg_commit:
            rows.append(
                (
                    entry.alias,
                    "[yellow]DRIFT[/yellow]",
                    f"config={cfg_commit[:8]}, state.json={disk_commit[:8]}",
                )
            )
            issues.append(f"{entry.alias}: workspace config / state.json drift")
        elif disk_commit and not cfg_commit:
            rows.append(
                (
                    entry.alias,
                    "[yellow]DRIFT[/yellow]",
                    f"workspace config missing last_commit_at_index (state.json has {disk_commit[:8]})",
                )
            )
            issues.append(f"{entry.alias}: workspace config missing commit pointer")
        elif (abs_path / ".repowise").is_dir() and not disk_commit:
            rows.append(
                (
                    entry.alias,
                    "[yellow]WARN[/yellow]",
                    "state.json missing or empty (run `repowise update`)",
                )
            )
            issues.append(f"{entry.alias}: missing state.json")
            missing_state.append((entry.alias, entry.path))
        else:
            rows.append((entry.alias, "[green]OK[/green]", entry.path))
    # No issue: which outside members are here differs per machine, and the run named them.
    rows.extend(
        (escape(m.entry.alias), "[yellow]SKIPPED[/yellow]", escape(m.entry.path))
        for m in ws_config.left_out
    )

    return rows, issues, dead_entries, missing_state


def _run_workspace_checks(
    ws_root: _DoctorPath,
    ws_config,
    *,
    repair: bool,
    fmt: str = "table",
) -> list[str]:
    """Run workspace-level validation. Returns the issue strings.

    After a repair, the issues that are left.

    Covers:
      - Per-entry directory existence & ``.git`` presence.
      - State drift between ``WorkspaceConfig.last_commit_at_index`` and
        each repo's ``.repowise/state.json``.
      - MCP server registration (best-effort detection in claude config).
      - ``--repair``: sync the workspace config from disk and drop dead
        workspace entries (with a notice), reporting any change to the
        primary (default) repo. A member whose ``state.json`` is missing is
        flagged with the ``repowise update`` command that rebuilds it,
        rather than rebuilt here. Skipped when ``fmt != "table"``; callers
        must not pass ``repair=True`` with a non-table format.
    """
    from repowise.core.workspace.config import WorkspaceConfig
    from repowise.core.workspace.update import sync_workspace_state_from_disk

    rows, issues, dead_entries, missing_state = _check_entries(ws_root, ws_config)
    if fmt == "table":
        _print_rows(rows, "repowise Workspace Doctor")

        # MCP server registration: best-effort, advisory only.
        _check_mcp_registered(ws_root)

    # --repair: sync the workspace config from disk and drop dead entries.
    if repair:
        changed = sync_workspace_state_from_disk(ws_root, ws_config)
        if changed:
            console.print(
                f"[green]Repaired workspace config from disk for:[/green] {', '.join(changed)}"
            )
        if dead_entries:
            prev_default = ws_config.default_repo
            console.print(
                f"[yellow]Removing dead workspace entries:[/yellow] {', '.join(dead_entries)}"
            )
            for alias in dead_entries:
                ws_config.remove_repo(alias)
            ws_config.save(ws_root)
            console.print("[green]Workspace config updated.[/green]")
            if ws_config.default_repo != prev_default:
                console.print(
                    f"[yellow]Primary repo changed:[/yellow] "
                    f"{prev_default or '(none)'} -> {ws_config.default_repo or '(none)'} "
                    "(the previous primary was a dead entry)."
                )
        for alias, path in missing_state:
            console.print(
                f"[yellow]{alias}: state.json missing — run "
                f"[bold]repowise update[/bold] in {path} to rebuild it.[/yellow]"
            )
        if not changed and not dead_entries and not missing_state:
            console.print("[green]No workspace-level repairs needed.[/green]")
        if changed or dead_entries:
            before = rows
            rows, issues, _, _ = _check_entries(ws_root, WorkspaceConfig.load(ws_root))
            moved = [r for r in rows if r not in before or "OK" not in r[1]]
            if moved:
                _print_rows(moved, "After the repair")

    return issues


def _check_mcp_registered(ws_root: _DoctorPath) -> None:
    """Best-effort check that a Claude MCP entry points at this workspace.

    The check is advisory: a missing entry is not an error, since the user
    may use the HTTP server or a different MCP client. We just print a
    helpful hint so the workspace can be wired up if the user wants it.

    Reads the entry the way init writes it and the per-repo "Claude Desktop
    MCP entry" row reads it, so the two lines agree. Comparing raw argument
    text missed an entry written with forward slashes on Windows.
    """
    from repowise.cli.editor_integrations.claude_config import (
        _claude_desktop_config_path,
        _entry_repo_target,
        _stored_repowise_entry,
    )
    from repowise.cli.helpers import _same_path

    entry = _stored_repowise_entry(_claude_desktop_config_path())
    if entry is None:
        console.print(
            "  [dim]MCP: no claude_desktop_config.json entry found — run "
            "`repowise init` to register.[/dim]"
        )
        return
    target = _entry_repo_target(entry)
    if target is not None and _same_path(_DoctorPath(target), ws_root):
        console.print("  [dim]MCP: Claude Desktop entry serves this workspace[/dim]")
    else:
        console.print(
            f"  [dim]MCP: Claude Desktop entry serves {target or 'no fixed repo'}[/dim]"
        )
