"""The doctor table and the pass/fail summary printed after it."""

from __future__ import annotations

from rich.markup import escape
from rich.table import Table

from repowise.cli.helpers import console
from repowise.cli.ui.brand import WARN

from ._checks.context import CheckContext
from ._types import DoctorCheck, _status_markup
from .advisories import _advise_claude_md_stamp


def _print_table(ctx: CheckContext, checks: list[DoctorCheck], title: str) -> None:
    # The "Coordinator drift" row's detail gets its drift percentage colored
    # here, since that highlight is orthogonal to the row's own status.
    table = Table(title=title)
    table.add_column("Check", style="cyan")
    table.add_column("Status")
    table.add_column("Detail")
    pct, color = ctx.coord_drift_pct, ctx.coord_drift_color
    for c in checks:
        # Details are plain text (the JSON carries them as is): brackets such as
        # an install line's `repowise[local-embed]` must print, not parse as markup.
        detail = escape(c.detail)
        if c.name == "Coordinator drift":
            detail = detail.replace(f"Drift={pct}", f"Drift=[{color}]{pct}[/{color}]")
        table.add_row(c.name, _status_markup(c.level), detail)
    console.print(table)


def render_checks(ctx: CheckContext, checks: list[DoctorCheck], all_ok: bool) -> None:
    _print_table(ctx, checks, f"repowise Doctor — {ctx.repo_path.name}")

    # CLAUDE.md freshness stamp: advisory, never fails the run. If editor-file
    # regeneration stops, the stamp freezes while the index moves on and agents
    # reading the stale "Last indexed" line distrust the tools.
    _advise_claude_md_stamp(ctx.repo_path, ctx.state)
    _print_summary(checks, all_ok)


def render_after_repair(
    ctx: CheckContext, before: list[DoctorCheck], checks: list[DoctorCheck], all_ok: bool
) -> None:
    """The rows the repair moved and those that still fail, then the summary."""
    rows = [c for c in checks if not c.ok or c not in before]
    if rows:
        console.print()
        _print_table(ctx, rows, "After the repair")
    _print_summary(checks, all_ok)


def _print_summary(checks: list[DoctorCheck], all_ok: bool) -> None:
    warnings = sum(c.level == "warn" for c in checks)
    if all_ok and warnings:
        # A warning is not a pass: it names what to look at, so the summary
        # leads with the count and only says nothing failed.
        noun = "warning" if warnings == 1 else "warnings"
        console.print(f"[{WARN}]{warnings} {noun} worth a look[/{WARN}], nothing failed.")
    elif all_ok:
        console.print("[bold green]All checks passed![/bold green]")
    else:
        console.print("[bold yellow]Some checks failed.[/bold yellow]")
