"""``repowise next`` - the short list of things worth doing, from the index.

Reads the same stored actions the web app's "Do next" and ``get_overview``'s
``next_actions`` rank, so the terminal, the agent and the UI agree.
"""

from __future__ import annotations

import contextlib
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
#: The default list also keeps the first row of every open setup rung (one
#: more row a rung at most) and folds the depth rows into one line.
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


async def _read_view(root: Path, keep_setup: bool = False) -> dict[str, Any] | None:
    """The actions view for *root* with the live setup steps, or ``None`` with no index.

    *keep_setup* keeps every setup step past the stored cap of 20 rows, so
    the list can show the first step of a rung ranked below 20 others."""
    from repowise.cli._helpers.paths import find_workspace_root
    from repowise.core.persistence.crud.analysis.actions import load_actions_view
    from repowise.core.persistence.crud.analysis.setup_facts import load_setup_facts

    async with repo_index_session(root, required=True) as opened:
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
        return await load_actions_view(session, repo_id, setup=setup, keep_setup=keep_setup, **cut)


async def _dismiss_setup(root: Path, dismissed: bool = True) -> bool:
    """Record the declined pass in the index, or (*dismissed* false) take that
    answer back; ``False`` with no index to write. The next full read offers
    the pass again when steps are left."""
    from repowise.core.persistence.crud.analysis.setup_facts import dismiss_setup
    from repowise.core.setup_state import write_setup_state

    async with repo_index_session(root, required=True) as opened:
        if opened is None:
            return False
        session, repo_id = opened
        await dismiss_setup(session, repo_id, dismissed=dismissed)
        await session.commit()
    if dismissed:
        write_setup_state(root, dismissed=True, offer=None)
    else:
        write_setup_state(root, dismissed=False)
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
    from repowise.core.analysis.actions.setup import _EXPLORE, counted_stage, onboarding_step_at

    try:
        step = onboarding_step_at(root, configured=lambda: _connected_agents(root))
    except Exception:  # one closing line never fails a command that already stored its data
        return None
    # An optional upgrade (writing the docs with a model) is not where a
    # finished setup points: a keyless index is set up, so the list comes next.
    if step.stage != "explore" and not counted_stage(step.stage):
        step = _EXPLORE
    return {"title": step.title, "impact": step.impact, "command": step.command or None}


def pointer_line(pointer: dict[str, str | None] | None) -> str | None:
    """The one ``Next:`` line for :func:`next_pointer`: the title and command, or what to do."""
    if pointer is None:
        return None
    from rich.markup import escape

    if pointer["command"] is None:
        return f"Next: {escape(pointer['impact'] or pointer['title'] or '')}"
    return f"Next: {escape(pointer['title'] or '')}: [cyan]{escape(pointer['command'])}[/cyan]"


def load_view(root: Path, keep_setup: bool = False) -> dict[str, Any] | None:
    """:func:`_read_view`, and ``None`` on any failure.

    The loader already reports a store missing from an older index as
    ``unavailable``; this guard is for everything else, so ``status`` can call
    it without risking its own output. A damaged index raises: "no index" would
    name a command that cannot fix it.
    """
    from repowise.core.damaged_index import damaged_index

    try:
        return run_async(_read_view(root, keep_setup))
    except Exception as exc:
        if damaged_index(exc):
            raise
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
    when = datetime.fromisoformat(anchor) if anchor else None
    # The setup count the view carries, when it read the setup facts.
    steps = (view.get("setup") or {}).get("open")
    return summarize(view["horizons"], when, steps if isinstance(steps, int) else None)[horizon]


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
    row of the ranked list, short of the depth rows: tuning is not finishing
    setup, so those fold into the list's one tune line instead.
    """
    from repowise.core.analysis.actions.model import RUNGS

    if step is not None:
        return step
    actions = view["horizons"][horizon]["actions"]
    return next(
        (a for a in actions if a["tier"] == "improve_signal" and a.get("rung") != RUNGS["depth"]),
        None,
    )


def render(
    view: dict[str, Any], horizon: str, limit: int, lead: dict[str, Any] | None = None
) -> None:
    """The ranked list, opening with *lead* (see :func:`lead_step`) under its own heading."""
    from rich.markup import escape

    from repowise.core.analysis.actions.model import RUNGS

    h = view["horizons"][horizon]
    if lead is not None:
        console.print("[bold]Finish setup first[/bold]")
        _render_action(lead)
        console.print()
    console.print(f"[bold]{escape(sentence(view, horizon))}[/bold]")
    # A setup row that leads, or the row its onboarding step stands for, is not listed twice.
    led = _led_row(h["actions"], lead)
    rest = [a for a in h["actions"] if a is not led]
    shown = rest[:limit] if limit >= ALL else _head(rest, limit, led)
    # The default list folds the depth rows into one line; --all lists them.
    tune = 0 if limit >= ALL else sum(a.get("rung") == RUNGS["depth"] for a in rest)
    _render_tiers(shown, tune)

    console.print()
    _render_footer(view, h, shown, limit, lead, led)


def _render_tiers(shown: list[dict[str, Any]], tune: int) -> None:
    """*shown* by tier, setup rows by rung, and *tune* folded depth rows as one line."""
    from repowise.core.analysis.actions import TIER_LABELS

    for tier, heading in TIER_LABELS.items():
        rows = [a for a in shown if a["tier"] == tier]
        folded = tune if tier == "improve_signal" else 0
        if not rows and not folded:
            continue
        colour = _TIER_COLOUR[tier]
        console.print()
        console.print(f"[{colour}]{heading}[/{colour}]")
        if tier == "improve_signal":
            _render_setup(rows, folded)
        else:
            for action in rows:
                _render_action(action)


def _head(
    rest: list[dict[str, Any]], limit: int, led: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """The default list: the first *limit* rows as ranked, and the first row of
    every setup rung not on screen yet, so no open rung hides behind the work
    ranked above it. Depth rows are left out (one line counts them). Bounded:
    each rung with rows adds one row at most.
    """
    from repowise.core.analysis.actions.model import RUNGS

    top = rest[:limit]
    seen = {led.get("rung")} if led is not None else set()
    keep: list[dict[str, Any]] = []
    for a in rest:
        on_top = any(a is t for t in top)
        if a["tier"] != "improve_signal":
            if on_top:
                keep.append(a)
            continue
        rung = a.get("rung")
        if rung == RUNGS["depth"] or not (on_top or rung not in seen):
            continue
        keep.append(a)
        seen.add(rung)
    return keep


def _render_setup(rows: list[dict[str, Any]], tune: int) -> None:
    """Setup rows under their rung's heading, in ladder order; *tune* depth rows as one line."""
    from repowise.core.analysis.actions.model import RUNG_LABELS, RUNGS
    from repowise.core.analysis.actions.rules._text import plural

    headings = {RUNGS[key]: label for key, label in RUNG_LABELS.items()}
    rungs: dict[int | None, list[dict[str, Any]]] = {}
    for a in rows:
        rungs.setdefault(a.get("rung"), []).append(a)
    for rung in sorted(rungs, key=lambda r: (r is None, r or 0)):
        if rung in headings:
            console.print(f"  [bold]{headings[rung]}[/bold]")
        for action in rungs[rung]:
            _render_action(action)
    if tune:
        console.print(
            f"  [bold]{headings[RUNGS['depth']]}[/bold] "
            f"[dim]· {plural(tune, 'way')} to tune it: [bold]repowise next --all[/bold][/dim]"
        )


def _led_row(actions: list[dict[str, Any]], lead: dict[str, Any] | None) -> dict[str, Any] | None:
    """The listed row *lead* is, when the list opens with one of its own rows.

    No onboarding stage stands for a ranked row: the one that did, writing the
    docs with a model, is an optional upgrade and never leads.
    """
    if lead is None:
        return None
    return next((a for a in actions if a is lead), None)


def _offers_setup_prompt(view: dict[str, Any], listed: list[dict[str, Any]]) -> bool:
    """A setup row is on screen and the person has neither dismissed nor finished the pass."""
    from repowise.core.analysis.actions.model import RUNGS

    setup = view.get("setup") or {}
    if setup.get("dismissed") or setup.get("completed"):
        return False
    # Tuning rows (a model for a keyless index among them) are not setup to finish.
    return any(
        a.get("tier") == "improve_signal" and a.get("rung") != RUNGS["depth"] for a in listed
    )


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


def _setup_prompt(target: Any) -> str:
    """The pass for this repository; in a workspace, member by member.

    From the workspace root the workspace form names the indexed members
    whose last stored setup answer (``.repowise/setup.json``) does not say
    zero steps left, so no member is read in full here (when every member
    says zero, one line says so); with ``--repo`` it names that member
    alone, so the agent still goes into its directory. Members are named
    relative to the workspace root when run from it, else in full, so the
    agent never goes into a same-named directory beside it.
    """
    from repowise.core.agent_prompts import render_finish_setup, render_finish_setup_workspace

    if not target.is_workspace or target.ws_root is None or target.ws_config is None:
        return render_finish_setup()
    ws_root: Path = target.ws_root
    picked = target.ws_config.get_repo(target.repo_filter) if target.repo_filter else None
    members = [picked.path] if picked is not None else _members_with_steps(ws_root, target)
    if isinstance(members, str):
        return members
    here = Path.cwd().resolve() == ws_root.resolve()
    return render_finish_setup_workspace([p if here else str(ws_root / p) for p in members])


def _members_with_steps(ws_root: Path, target: Any) -> list[str] | str:
    """Indexed members whose stored setup answer has steps left, or the line saying none has."""
    from repowise.core.setup_state import has_setup_rows, read_setup_state

    state = Path(".repowise") / "state.json"
    indexed = [r.path for r in target.ws_config.repos if (ws_root / r.path / state).is_file()]
    # A member with no answer yet is listed; one whose only open rung is its
    # agent is not, as the pass has no row to work there.
    answers = {p: read_setup_state(ws_root / p) for p in indexed}
    waiting = [p for p in indexed if not answers[p] or has_setup_rows(answers[p])]
    if waiting:
        return waiting
    if indexed:
        return "Setup has no step left in any indexed repository of this workspace."
    return "No repository of this workspace is indexed yet. Run 'repowise init' first."


async def _dismiss_seed(root: Path, dismissed: bool) -> bool:
    """Record the declined offer to seed decisions, or (*dismissed* false)
    take it back; ``False`` with no index to write."""
    from repowise.core.persistence.crud.analysis.setup_facts import dismiss_decisions_seed

    async with repo_index_session(root, required=True) as opened:
        if opened is None:
            return False
        session, repo_id = opened
        await dismiss_decisions_seed(session, repo_id, dismissed=dismissed)
        await session.commit()
    return True


def _answer_seed(root: Path, *, dismissed: bool, fmt: str) -> None:
    """``--dismiss decisions`` and ``--undismiss decisions``: the agent files
    carry the offer, so they are re-rendered now, not at the next update."""
    from repowise.cli.editor_setup import refresh_agent_files

    done = run_async(_dismiss_seed(root, dismissed))
    if done:
        refresh_agent_files(root, notice_console(fmt))
    if fmt == "json":
        payload = (
            {"decisions_seed": {"dismissed": dismissed}} if done else {"status": "unavailable"}
        )
        emit_json({"repo": str(root), **payload})
    elif not done:
        console.print("[yellow]No readable index here. Run 'repowise init'.[/yellow]")
    elif dismissed:
        console.print(
            "Agents will stop offering to seed decisions here. "
            "[bold]repowise decision discover[/bold] still works when you want it. "
            "To undo: [bold]repowise next --undismiss decisions[/bold]."
        )
    else:
        console.print("Agents will offer to seed decisions here again while none is in force.")


def _answer_pass(root: Path, *, dismissed: bool, fmt: str) -> None:
    """``--dismiss setup`` and ``--undismiss setup``: record or take back the declined pass."""
    done = run_async(_dismiss_setup(root, dismissed))
    if done and not dismissed:
        load_view(root)  # a full read stores the offer again for the hook and the handshake
    if fmt == "json":
        if dismissed or done:
            emit_json({"repo": str(root), "setup": {"dismissed": dismissed and done}})
        else:
            emit_json({"repo": str(root), "status": "unavailable"})
    elif not done:
        console.print("[yellow]No readable index here. Run 'repowise init'.[/yellow]")
    elif dismissed:
        console.print(
            "Repowise will stop offering the setup pass here. "
            "The steps stay in [bold]repowise next[/bold]. "
            "To undo: [bold]repowise next --undismiss setup[/bold]."
        )
    else:
        console.print(
            "Repowise will offer the setup pass here again while steps are left: "
            f"[bold]{PROMPT_LINE}[/bold]."
        )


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
    type=click.Choice(["setup", "decisions"]),
    default=None,
    help=(
        "Stop offering a pass here: setup (the steps stay in this list) or "
        "decisions (agents stop offering to seed decisions)."
    ),
)
@click.option(
    "--undismiss",
    "undismiss",
    type=click.Choice(["setup", "decisions"]),
    default=None,
    help="Offer that pass here again after --dismiss.",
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
    undismiss: str | None,
    fmt: str,
    as_json: bool,
) -> None:
    """Show the few things worth doing next, ranked from the index."""
    fmt = resolve_format(fmt, as_json)
    if dismiss and undismiss:
        raise click.UsageError("Pass --dismiss or --undismiss, not both.")
    target = resolve_command_target(
        path=path, no_workspace_flag=no_workspace, repo_alias=repo_alias
    )
    if prompt == "setup":
        # Plain print: the text is pasted or piped, so no markup and no wrapping.
        click.echo(_setup_prompt(target))
        return
    root = target.narrow(notice_console(fmt), command="next").resolve()
    if dismiss == "setup" or undismiss == "setup":
        _answer_pass(root, dismissed=dismiss == "setup", fmt=fmt)
        return
    if dismiss == "decisions" or undismiss == "decisions":
        _answer_seed(root, dismissed=dismiss == "decisions", fmt=fmt)
        return
    # The list keeps every rung's first step; the JSON view stays the stored one.
    view = load_view(root, keep_setup=fmt != "json")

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
    if console.is_terminal:
        _release_advisory()


def _release_advisory() -> None:
    """The newer-release line `update` and `doctor` print, from the same cached check.

    A terminal only, as `update` does: a person reads it there, and an agent
    that pipes the list pays no PyPI round trip on a cold cache.
    """
    from repowise.core.platform.telemetry import update_check_disabled

    if update_check_disabled():
        return
    # The list is the command's answer: a cache or network fault here is not.
    with contextlib.suppress(Exception):
        from repowise.cli.update_check import get_cli_update_check_cached
        from repowise.cli.whats_new import render_update_advisory

        render_update_advisory(console, get_cli_update_check_cached())
