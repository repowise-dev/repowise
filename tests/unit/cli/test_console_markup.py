"""The CLI console reads its own style tags as markup and leaves every other bracket alone."""

from __future__ import annotations

import io

import pytest
from rich.markup import escape
from rich.table import Table

from repowise.cli._helpers.console import _CliConsole
from repowise.cli.ui.brand import THEME


def _printed(renderable: object, *, terminal: bool = False, **options: object) -> str:
    out = io.StringIO()
    color = "standard" if terminal else None
    console = _CliConsole(
        theme=THEME, file=out, width=200, force_terminal=terminal, color_system=color
    )
    console.print(renderable, **options)
    return out.getvalue().rstrip("\n")


@pytest.mark.parametrize(
    ("message", "shown"),
    [
        ("[yellow]app/[id]/page.tsx (timeout)[/yellow]", "app/[id]/page.tsx (timeout)"),
        ("  [cyan]  modified[/cyan]  app/[locale]/[[...slug]]/x.ts", "    modified  app/[locale]/[[...slug]]/x.ts"),
        # An unopened closing tag stops rich.
        ("[red]Skipped: no such key [/etc/app][/red]", "Skipped: no such key [/etc/app]"),
        ("Skipped: no such key [/red]", "Skipped: no such key [/red]"),
        (r"\\\\[id]", r"\\\\[id]"),
        (f"[dim]{escape('app/[id]/page.tsx')}[/dim]", "app/[id]/page.tsx"),
        ("[bold red]stop[/]", "stop"),
        ("see [link=https://example.com]the docs[/link]", "see the docs"),
        ("see [link]https://example.com[/link]", "see https://example.com"),
    ],
)
def test_only_a_style_tag_is_markup(message: str, shown: str) -> None:
    assert _printed(message) == shown


def test_a_style_tag_around_a_bracketed_name_still_styles() -> None:
    assert _printed("[yellow]app/[id]/page.tsx[/yellow]", terminal=True).startswith("\x1b[33m")


def test_an_unopened_closing_tag_costs_no_other_tag_its_style() -> None:
    shown = _printed("[red]a[/red] b [/red]", terminal=True, highlight=False)
    assert shown == "\x1b[31ma\x1b[0m b [/red]"
    assert _printed("[bold]a[/] b [/]") == "a b [/]"


def test_text_printed_without_markup_is_untouched() -> None:
    assert _printed("app/[id] [red]", markup=False) == "app/[id] [red]"


def test_a_table_cell_keeps_a_bracketed_name() -> None:
    table = Table(show_header=False, box=None)
    table.add_row("app/[id]/page.tsx")
    assert "app/[id]/page.tsx" in _printed(table)
