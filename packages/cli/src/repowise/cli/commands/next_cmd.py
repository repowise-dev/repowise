"""``repowise next`` - the short list of things worth doing, from the index.

Reads the same stored actions the web app's "Do next" and ``get_overview``'s
``next_actions`` rank, so the terminal, the agent and the UI agree.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import click

from repowise.cli.helpers import (
    console,
    cross_repo_cut_inputs,
    repo_index_session,
    resolve_command_target,
    run_async,
)
from repowise.cli.output import (
    emit_json,
    format_option,
    json_option,
    notice_console,
    resolve_format,
)

#: Rows shown by default and with ``--all``. The stored view keeps 20 a horizon.
PREVIEW = 5
ALL = 20

_TIER_COLOUR = {"act_now": "red", "plan": "yellow", "improve_signal": "cyan"}


#: The one prompt that hands every setup step to the agent.
PROMPT_LINE = "repowise next --prompt setup"


def _rewrite_hook() -> bool | None:
    """Whether Claude Code's distill rewrite hook is installed; ``None`` when unreadable."""
    try:
        from repowise.cli.editor_integrations.claude_config import (
            claude_code_rewrite_hook_installed,
        )

        return claude_code_rewrite_hook_installed()
    except Exception:
        return None


async def _read_view(root: Path) -> dict[str, Any] | None:
    """The actions view for *root* with the live setup steps, or ``None`` with no index."""
    from repowise.cli._helpers.paths import find_workspace_root
    from repowise.core.persistence.crud.analysis.actions import load_actions_view
    from repowise.core.persistence.crud.analysis.setup_facts import load_setup_facts

    async with repo_index_session(root) as opened:
        if opened is None:
            return None
        session, repo_id = opened
        cut = cross_repo_cut_inputs(root, find_workspace_root(root))
        setup = await load_setup_facts(
            session,
            repo_id,
            root,
            rewrite_hook=_rewrite_hook(),
            configured_agents=lambda: _connected_agents(root),
        )
        return await load_actions_view(session, repo_id, setup=setup, **cut)


async def _dismiss_setup(root: Path) -> bool:
    """Record the declined pass in the index; ``False`` with no index to write."""
    from repowise.core.persistence.crud.analysis.setup_facts import dismiss_setup
    from repowise.core.setup_state import write_setup_state

    async with repo_index_session(root) as opened:
        if opened is None:
            return False
        session, repo_id = opened
        await dismiss_setup(session, repo_id)
        await session.commit()
    write_setup_state(root, dismissed=True, offer=None)
    return True


def next_pointer(root: Path) -> dict[str, str | None] | None:
    """``{"title", "impact", "command"}``: where a finished setup command points next.

    The onboarding step, which ``repowise next`` leads with (a configured agent
    that has not called is "restart it and ask", no command), and once past it
    ``repowise next`` itself, whose list names the first open row. ``None``
    when it cannot be read. Deliberate ceiling: the first open row needs the
    full read (seconds on a large repo: every setup fact, the agent CLI
    probe), too slow for one closing line.
    """
    from repowise.core.analysis.actions.setup import onboarding_step_at

    try:
        step = onboarding_step_at(root, configured=lambda: _connected_agents(root))
    except Exception:  # one closing line never fails a command that already stored its data
        return None
    return {"title": step.title, "impact": step.impact, "command": step.command or None}


def pointer_line(pointer: dict[str, str | None] | None) -> str | None:
    """The one ``Next:`` line for :func:`next_pointer`: the title and command, or what to do."""
    if pointer is None:
        return None
    from rich.markup import escape

    if pointer["command"] is None:
        return f"Next: {escape(pointer['impact'] or pointer['title'] or '')}"
    return f"Next: {escape(pointer['title'] or '')}: [cyan]{escape(pointer['command'])}[/cyan]"


def load_view(root: Path) -> dict[str, Any] | None:
    """:func:`_read_view`, and ``None`` on any failure.

    The loader already reports a store missing from an older index as
    ``unavailable``; this guard is for everything else, so ``status`` can call
    it without risking its own output.
    """
    try:
        return run_async(_read_view(root))
    except Exception:
        return None


def default_horizon(view: dict[str, Any]) -> str:
    """The week, unless it holds no work and the quarter does (as the UI opens)."""
    from repowise.core.analysis.actions.summary import work

    week, quarter = (work(view["horizons"][h]) for h in ("week", "quarter"))
    return "quarter" if week == 0 and quarter > 0 else "week"


def sentence(view: dict[str, Any], horizon: str) -> str:
    """The view's own sentence; worded by core here for a view that predates it."""
    found = (view.get("summary") or {}).get(horizon)
    if found:
        return found
    from datetime import datetime

    from repowise.core.analysis.actions.summary import summarize

    anchor = view.get("anchor")
    return summarize(view["horizons"], datetime.fromisoformat(anchor) if anchor else None)[horizon]


def render_title(title: str) -> str:
    """Rich markup for action text: the backtick spans (paths, symbols) set bold cyan."""
    from rich.markup import escape

    parts = title.split("`")
    return "".join(
        f"[bold cyan]{escape(p)}[/bold cyan]" if i % 2 else escape(p) for i, p in enumerate(parts)
    )


def _render_action(action: dict[str, Any]) -> None:
    from rich.markup import escape

    console.print(f"  [bold]-[/bold] {render_title(action['title'])}")
    if action.get("impact"):
        console.print(f"    [dim]{render_title(action['impact'])}[/dim]")
    why = [f"{w['label']}: {w['value']}" for w in action.get("why") or []]
    if why:
        console.print(f"    {escape(' · '.join(why))}")
    if action.get("done_when"):
        console.print(f"    [dim]Done when: {render_title(action['done_when'])}[/dim]")
    if action.get("command"):
        console.print(f"    [green]$ {escape(action['command'])}[/green]")


def _connected_agents(root: Path) -> tuple[str, ...]:
    """The agents whose MCP config loads the local repowise server in *root*, by name.

    Best effort, empty on any failure. A hook or an instructions block alone
    is not a connection: only a server entry lets the agent call the index.
    The setup facts ask it only while no agent has called, and store the
    answer in ``.repowise/setup.json`` as the ``agent`` fact.
    """
    try:
        from repowise.cli.agent_targets.registry import all_targets, loaded_servers

        return tuple(t.display_name for t in all_targets() if loaded_servers(t, root))
    except Exception:
        return ()


def lead_step(
    view: dict[str, Any], root: Path, horizon: str, step: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """The unfinished setup step this list opens with, by name; ``None`` when none is left.

    The onboarding layer not reached yet (*step*, see
    :func:`repowise.core.analysis.actions.setup.view_onboarding`)
    comes first, the same step ``init`` ends on. Past those, the first setup
    row of the ranked list.
    """
    if step is not None:
        return step
    actions = view["horizons"][horizon]["actions"]
    return next((a for a in actions if a["tier"] == "improve_signal"), None)


def render(
    view: dict[str, Any], horizon: str, limit: int, lead: dict[str, Any] | None = None
) -> None:
    """The ranked list, opening with *lead* (see :func:`lead_step`) under its own heading."""
    from rich.markup import escape

    from repowise.core.analysis.actions import TIER_LABELS

    h = view["horizons"][horizon]
    if lead is not None:
        console.print("[bold]Finish setup first[/bold]")
        _render_action(lead)
        console.print()
    console.print(f"[bold]{escape(sentence(view, horizon))}[/bold]")
    # A setup row that leads, or the row its onboarding step stands for, is not listed twice.
    led = _led_row(h["actions"], lead)
    shown = [a for a in h["actions"] if a is not led][:limit]
    for tier, heading in TIER_LABELS.items():
        rows = [a for a in shown if a["tier"] == tier]
        if not rows:
            continue
        colour = _TIER_COLOUR[tier]
        console.print()
        console.print(f"[{colour}]{heading}[/{colour}]")
        for action in rows:
            _render_action(action)

    console.print()
    _render_footer(view, h, shown, limit, lead, led)


#: The ranked row each onboarding stage stands for: writing the docs leads with
#: pricing them (``generate --dry-run``), the row runs the model.
_STAGE_ROWS = {"write_docs": "docs_model_ready"}


def _led_row(actions: list[dict[str, Any]], lead: dict[str, Any] | None) -> dict[str, Any] | None:
    """The listed row *lead* covers: the row itself, or the one its onboarding step stands for."""
    if lead is None:
        return None
    rule = _STAGE_ROWS.get(lead.get("stage", ""))
    return next((a for a in actions if a is lead or (rule and a["rule"] == rule)), None)


def _offers_setup_prompt(view: dict[str, Any], listed: list[dict[str, Any]]) -> bool:
    """A setup row is on screen and the person has neither dismissed nor finished the pass."""
    setup = view.get("setup") or {}
    if setup.get("dismissed") or setup.get("completed"):
        return False
    return any(a.get("tier") == "improve_signal" for a in listed)


def _render_footer(
    view: dict[str, Any],
    h: dict[str, Any],
    shown: list[dict[str, Any]],
    limit: int,
    lead: dict[str, Any] | None,
    led: dict[str, Any] | None = None,
) -> None:
    """The dim lines under the list: how many are left, the setup prompt, missing stores."""
    from rich.markup import escape

    from repowise.core.analysis.actions.rules._text import plural

    # The setup row that leads (*led*) is in the header's count and on screen,
    # so both numbers carry it: the footer counts the list the header counts.
    listed = len(shown) + (led is not None)
    total = h.get("total", len(h["actions"]))
    if total > listed:
        more = "" if limit >= ALL else " [bold]--all[/bold] shows up to 20."
        console.print(f"[dim]Showing {listed} of {total}.{more}[/dim]")
    if h.get("hidden"):
        console.print(f"[dim]{plural(h['hidden'], 'action')} dismissed, snoozed or done.[/dim]")
    if _offers_setup_prompt(view, [lead, *shown] if lead is not None else shown):
        console.print(
            f"[dim]Or hand all of it to your agent: [bold]{PROMPT_LINE}[/bold] prints one prompt.[/dim]"
        )
    unavailable = sorted(view.get("unavailable") or {})
    if unavailable:
        console.print(
            f"[dim]Not in this index yet: {escape(', '.join(unavailable))}. "
            "Run [bold]repowise update[/bold] to add them.[/dim]"
        )


def _for_member(
    view: dict[str, Any], step: dict[str, Any] | None, target: Any
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """*view* and its onboarding *step* with every command naming the member
    ``--repo`` picks, when that is not the workspace's default repo: run from
    the workspace root, the bare command would act on the default repo."""
    from repowise.core.analysis.next_call import for_member, view_for_member

    ws = target.ws_config if target.is_workspace else None
    entry = ws.get_repo(target.repo_filter) if ws is not None and target.repo_filter else None
    primary = ws.get_primary() if ws is not None else None
    if entry is None or primary is None or entry.alias == primary.alias:
        return view, step
    if step is not None and step.get("command"):
        step = {**step, "command": for_member(step["command"], entry.path)}
    return view_for_member(view, entry.path), step


@click.command("next")
@click.argument("path", required=False, default=None)
@click.option(
    "--horizon",
    type=click.Choice(["week", "quarter"]),
    default=None,
    help="Window to rank. Default: the week, or the quarter when the week holds no work.",
)
@click.option("--all", "show_all", is_flag=True, default=False, help="Show up to 20, not 5.")
@click.option("--repo", "repo_alias", default=None, help="In workspace mode, target one repo.")
@click.option("--no-workspace", is_flag=True, default=False, help="Force single-repo mode.")
@click.option(
    "--prompt",
    "prompt",
    type=click.Choice(["setup"]),
    default=None,
    help="Print the prompt that hands every setup step to your agent.",
)
@click.option(
    "--dismiss",
    "dismiss",
    type=click.Choice(["setup"]),
    default=None,
    help="Stop offering the setup pass here. The steps stay in this list.",
)
@format_option(help="Output format. json prints the whole stored view.")
@json_option(help="Alias for --format json.")
def next_command(
    path: str | None,
    horizon: str | None,
    show_all: bool,
    repo_alias: str | None,
    no_workspace: bool,
    prompt: str | None,
    dismiss: str | None,
    fmt: str,
    as_json: bool,
) -> None:
    """Show the few things worth doing next, ranked from the index."""
    fmt = resolve_format(fmt, as_json)
    if prompt == "setup":
        from repowise.core.agent_prompts import render_finish_setup

        # Plain print: the text is pasted or piped, so no markup and no wrapping.
        click.echo(render_finish_setup())
        return
    target = resolve_command_target(
        path=path, no_workspace_flag=no_workspace, repo_alias=repo_alias
    )
    root = target.narrow(notice_console(fmt), command="next").resolve()
    if dismiss == "setup":
        done = run_async(_dismiss_setup(root))
        if fmt == "json":
            emit_json({"repo": str(root), "setup": {"dismissed": done}})
        elif done:
            console.print(
                "Repowise will stop offering the setup pass here. "
                "The steps stay in [bold]repowise next[/bold]."
            )
        else:
            console.print("[yellow]No readable index here. Run 'repowise init'.[/yellow]")
        return
    view = load_view(root)

    if view is None:
        if fmt == "json":
            emit_json({"repo": str(root), "status": "unavailable"})
        else:
            console.print(
                "[yellow]No readable index here. "
                "Run 'repowise init' (or 'repowise update').[/yellow]"
            )
        return
    from repowise.core.analysis.actions.setup import view_onboarding

    view, step = _for_member(view, view_onboarding(view, root), target)
    if fmt == "json":
        emit_json({**view, "onboarding": step})
        return
    horizon = horizon or default_horizon(view)
    render(view, horizon, ALL if show_all else PREVIEW, lead_step(view, root, horizon, step))
