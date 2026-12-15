"""``repowise decision config`` / ``source`` / ``llm`` — capture controls.

Every command here reads and writes the one resolved policy in
``repowise.core.analysis.decisions.policy``, so the CLI cannot disagree with
what the index pipeline and the server report. Each change goes through
:meth:`DecisionPolicy.with_setting`, the same step ``repowise config set
decisions.<key>`` takes, so the two spellings cannot drift apart.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import click
from rich.table import Table

from repowise.cli.errors import reasoned_error
from repowise.cli.helpers import console
from repowise.cli.output import emit_json, format_option, notice_console
from repowise.core.analysis.decisions.policy import (
    DISCOVERY_BOUNDS,
    MODES,
    PRESET_NAMES,
    SOURCE_SPECS,
    DecisionPolicy,
)
from repowise.core.analysis.decisions.policy_store import load_policy


def _load(repo_path: Path):
    """Resolve the policy, turning an unparseable config into a clean error.

    A malformed ``decisions:`` block is only a warning, but a malformed *file*
    never reaches the resolver and would surface as a traceback.
    """
    from repowise.core.repo_config import RepoConfigError

    try:
        return load_policy(repo_path)
    except RepoConfigError as exc:
        raise reasoned_error(
            str(exc), reason="config_unreadable", next_step="fix the file, then run this again"
        ) from exc

#: Sources a user can switch. ``cli`` is manual entry, an authority route with
#: nothing to capture, so offering it here would imply it could be turned off.
_TOGGLABLE: tuple[str, ...] = tuple(s.key for s in SOURCE_SPECS if s.togglable)

_STATUS_STYLE = {
    "enabled": "green",
    "always_on": "green",
    "deterministic_only": "yellow",
    "skipped_no_provider": "yellow",
    "disabled": "dim",
}


def _provider_available(repo_path: Path) -> bool:
    """Whether an LLM provider resolves for this repo.

    Reported, not enforced: the model on with no key configured is a healthy
    ``skipped_no_provider``, not a failure.
    """
    from repowise.core.providers.llm.registry import provider_available_for_repo

    return provider_available_for_repo(repo_path)


def _emit_sync(policy: DecisionPolicy) -> None:
    """One line when sync is on; nothing at all when it is off."""
    # ``sends`` implies ``pulls``: one line, read from the predicates sync runs on.
    if policy.pulls:
        console.print(
            "  [dim]Sync: on. `update` sends decisions recorded here to this repo on "
            "repowise.dev and brings down the ones in force there.[/dim]"
            if policy.sends
            else "  [dim]Sync: pull only. `update` brings down the decisions in force on "
            "repowise.dev and sends nothing.[/dim]"
        )


def _emit_update_mining(policy: DecisionPolicy) -> None:
    if policy.update_mining:
        console.print(
            "  [dim]Update mining: on. Each update reads new pull requests and commits "
            "with the model.[/dim]"
        )
    else:
        console.print(
            "  [dim]Update mining: off. History is read at init; updates make no "
            "model calls for decisions. On: repowise decision config update-mining --on[/dim]"
        )


def _emit_session_start(policy: DecisionPolicy) -> None:
    if policy.session_start_on:
        console.print(
            "  [dim]Session start: on. A new session opens with the decisions that "
            "govern what it is about to touch.[/dim]"
        )
    else:
        console.print(
            "  [dim]Session start: off. Decisions reach an agent when it edits the code "
            "they govern. On: repowise decision config session-start --on[/dim]"
        )


def _emit_upkeep_prompt(policy: DecisionPolicy) -> None:
    if policy.commit_upkeep:
        console.print(
            "  [dim]Upkeep prompt: on. A commit that changes governed code names up to "
            "three of its decisions and asks the agent to settle each.[/dim]"
        )


def _emit_stop_prompt(policy: DecisionPolicy) -> None:
    if policy.stop_capture:
        console.print(
            "  [dim]Stop prompt: on. An agent that stops after real work and recorded no "
            "decision is asked to record one or say there is none, again after more work, "
            "up to three times a session.[/dim]"
        )


def _emit(repo_path: Path, resolution, fmt: str) -> None:
    """Render a resolved policy, plus any warnings, in the requested format."""
    policy = resolution.policy
    provider_available = _provider_available(repo_path)
    notices = notice_console(fmt)

    if fmt == "json":
        emit_json(
            {
                "repo": str(repo_path),
                "policy": policy.to_dict(provider_available=provider_available),
                "provider_available": provider_available,
                "warnings": list(resolution.warnings),
                "legacy_keys": list(resolution.legacy_keys),
            }
        )
        return

    header = "on" if policy.captures else "off"
    llm = "on" if policy.llm else "off"
    mode = policy.mode.replace("_", "-")
    console.print(
        f"\n  Mode [bold]{mode}[/bold]  ·  "
        f"Decision capture [bold]{header}[/bold]  ·  "
        f"LLM extraction [bold]{llm}[/bold]  ·  preset [bold]{policy.preset_name()}[/bold]"
    )
    if not provider_available:
        console.print("  [dim]No LLM provider configured; model stages are skipped.[/dim]")

    table = Table(box=None, pad_edge=False, show_edge=False)
    table.add_column("Source", style="bold")
    table.add_column("Status")
    table.add_column("LLM")
    table.add_column("Why")
    for rt in policy.runtime(provider_available=provider_available):
        style = _STATUS_STYLE.get(rt.status, "")
        llm_cell = "-" if not rt.supports_llm else ("yes" if rt.llm_enabled else "no")
        table.add_row(
            rt.key,
            f"[{style}]{rt.status}[/{style}]" if style else rt.status,
            llm_cell,
            f"[dim]{rt.reason}[/dim]",
        )
    console.print(table)
    budget = policy.discovery
    console.print(
        f"  [dim]Discovery budget: up to {budget.max_sessions} session(s), "
        f"{budget.max_input_tokens:,} input tokens per update.[/dim]"
    )
    # Named even at the default: this is the one setting that widens whose
    # transcripts are read, and a reader cannot check a line that is absent.
    console.print(f"  [dim]Harnesses read: {', '.join(policy.harnesses)}.[/dim]")
    if policy.agent_may_accept:
        console.print(
            "  [dim]Agent acceptance: on. An agent may accept a decision, signed as "
            "the agent's, never yours.[/dim]"
        )
    else:
        console.print(
            "  [yellow]Agent acceptance: off. Agents withdraw authority; only a "
            "person grants it.[/yellow]"
        )
    if policy.require_approval:
        console.print(
            "  [yellow]Approval: required. A new decision waits for a person, even "
            "after its commit lands.[/yellow]"
        )
    _emit_sync(policy)
    _emit_update_mining(policy)
    _emit_session_start(policy)
    _emit_upkeep_prompt(policy)
    _emit_stop_prompt(policy)
    if policy.capture_prompt:
        from repowise.cli.editor_integrations.claude_config import (
            _claude_code_settings_path,
            claude_code_capture_hook_installed,
        )

        console.print(
            "  [dim]Capture prompt: on. After a commit that states a choice, the "
            "agent is asked once a session to record it.[/dim]"
        )
        if not policy.commit_prompt:
            console.print(
                "  [yellow]  ...but decisions are off or read-only for this repository, "
                "so it stays silent.[/yellow]"
            )
        elif not claude_code_capture_hook_installed():
            if not _claude_code_settings_path().is_file():
                console.print(
                    "[yellow]  ...but no Claude Code settings file was found to install the shell "
                    "hook into, so nothing will fire it. Run `repowise init` or install the "
                    "editor integration first.[/yellow]"
                )
            else:
                console.print(
                    "[yellow]  ...but no shell hook is installed to fire it. "
                    "Re-run `repowise decision config capture-prompt --on`.[/yellow]"
                )
    else:
        console.print("  [dim]Capture prompt: off. Nothing asks an agent to record a decision.[/dim]")
    console.print("")

    for warning in resolution.warnings:
        notices.print(f"[yellow]{warning}[/yellow]")
    if resolution.legacy_keys:
        notices.print(
            "[dim]Legacy keys still honoured: "
            f"{', '.join(resolution.legacy_keys)}. Applying a preset replaces them.[/dim]"
        )


def _apply(repo_path: Path, changes: list[tuple[str, Any]], fmt: str, dry_run: bool) -> None:
    """Write each ``decisions.<name>`` change, or show the diff under ``--dry-run``.

    Each change is written by the same call ``repowise config set`` makes,
    so the file each spelling leaves is the same file.
    """
    from repowise.core.repo_config import RepoConfigError
    from repowise.core.settings.writers import set_value

    before = _load(repo_path).policy
    try:
        policy = before
        for name, value in changes:
            policy = policy.with_setting(name, value)
    except ValueError as exc:
        raise reasoned_error(str(exc), reason="invalid_value") from exc
    if dry_run:
        _show_dry_run(repo_path, before, policy, fmt)
        return
    try:
        for name, value in changes:
            set_value(repo_path, f"decisions.{name}", value)
    except RepoConfigError as exc:
        raise reasoned_error(
            f"{exc}. Nothing was saved.",
            reason="config_unreadable",
            next_step="fix the file, then run this again",
        ) from exc
    except ValueError as exc:
        raise reasoned_error(str(exc), reason="invalid_value") from exc
    _emit(repo_path, _load(repo_path), fmt)


def _show_dry_run(repo_path: Path, before: DecisionPolicy, policy: DecisionPolicy, fmt: str) -> None:
    changes = _diff(before, policy)
    if fmt == "json":
        emit_json(
            {
                "repo": str(repo_path),
                "dry_run": True,
                "changes": changes,
                "policy": policy.to_dict(provider_available=_provider_available(repo_path)),
            }
        )
        return
    if not changes:
        console.print("[dim]No change.[/dim]")
        return
    console.print("\n  Would change:")
    for change in changes:
        console.print(f"    {change['key']}: {change['from']} -> {change['to']}")
    console.print("")


def _switch_changes(
    before: DecisionPolicy, after: DecisionPolicy, keys: tuple[str, ...]
) -> list[dict[str, str]]:
    """One change row per boolean switch in *keys* that differs."""
    return [
        {"key": key, "from": str(getattr(before, key)), "to": str(getattr(after, key))}
        for key in keys
        if getattr(before, key) != getattr(after, key)
    ]


def _diff(before: DecisionPolicy, after: DecisionPolicy) -> list[dict[str, str]]:
    changes = _switch_changes(before, after, ("mode", "enabled", "llm"))
    for key in _TOGGLABLE:
        old, new = before.sources.get(key), after.sources.get(key)
        if old == new:
            continue
        changes.append(
            {
                "key": f"sources.{key}",
                "from": f"enabled={old.enabled if old else '?'} llm={old.llm if old else '?'}",
                "to": f"enabled={new.enabled if new else '?'} llm={new.llm if new else '?'}",
            }
        )
    for key in DISCOVERY_BOUNDS:
        old_value = getattr(before.discovery, key)
        new_value = getattr(after.discovery, key)
        if old_value != new_value:
            changes.append(
                {"key": f"discovery.{key}", "from": str(old_value), "to": str(new_value)}
            )
    changes += _switch_changes(
        before,
        after,
        (
            "agent_acceptance",
            "require_approval",
            "capture_prompt",
            "sync",
            "update_mining",
            "session_start",
            "upkeep_prompt",
            "stop_prompt",
        ),
    )
    if before.harnesses != after.harnesses:
        changes.append(
            {
                "key": "harnesses",
                "from": ", ".join(before.harnesses),
                "to": ", ".join(after.harnesses),
            }
        )
    return changes


# ---------------------------------------------------------------------------
# decision config
# ---------------------------------------------------------------------------


@click.group("config")
def config_group() -> None:
    """Inspect and set decision capture policy."""


@config_group.command("show")
@click.argument("path", required=False, default=None)
@format_option()
def config_show(path: str | None, fmt: str) -> None:
    """Show the resolved capture policy for this repository."""
    from repowise.cli.commands.decision_cmd import _resolve_decision_repo

    repo_path = _resolve_decision_repo(path, fmt, needs_store=False)
    _emit(repo_path, _load(repo_path), fmt)


@config_group.command("preset")
@click.argument("name", type=click.Choice(list(PRESET_NAMES)))
@click.argument("path", required=False, default=None)
@click.option("--dry-run", is_flag=True, default=False, help="Show the change; write nothing.")
@format_option()
def config_preset(name: str, path: str | None, dry_run: bool, fmt: str) -> None:
    """Apply a named preset: default, off, local_only, balanced, full."""
    from repowise.cli.commands.decision_cmd import _resolve_decision_repo

    repo_path = _resolve_decision_repo(path, fmt, needs_store=False)
    _apply(repo_path, [("preset", name)], fmt, dry_run)


@config_group.command("mode")
@click.argument(
    "name",
    # Both spellings, as `repowise config set decisions.mode` takes them.
    type=click.Choice(sorted({*MODES, *(m.replace("_", "-") for m in MODES)})),
)
@click.argument("path", required=False, default=None)
@click.option("--dry-run", is_flag=True, default=False, help="Show the change; write nothing.")
@format_option()
def config_mode(name: str, path: str | None, dry_run: bool, fmt: str) -> None:
    """Set the one switch for the decisions layer: off, read-only or full.

    full (the default) records and shows decisions. read-only shows the
    decisions this repository already holds and records nothing: no mining,
    no prompt to record, no agent putting a decision in force, nothing sent
    to repowise.dev. off shows nothing and records nothing. Setting a mode
    resets the finer switches to its defaults; set one afterwards to differ.
    """
    from repowise.cli.commands.decision_cmd import _resolve_decision_repo

    repo_path = _resolve_decision_repo(path, fmt, needs_store=False)
    _apply(repo_path, [("mode", name.replace("-", "_"))], fmt, dry_run)


# ---------------------------------------------------------------------------
# decision source
# ---------------------------------------------------------------------------


@config_group.command("discovery")
@click.argument("path", required=False, default=None)
@click.option(
    "--max-sessions",
    type=int,
    default=None,
    help="Session deltas one broad discovery call may read.",
)
@click.option(
    "--max-input-tokens",
    type=int,
    default=None,
    help="Input-token ceiling for one broad discovery call.",
)
@click.option("--dry-run", is_flag=True, default=False, help="Show the change; write nothing.")
@format_option()
def config_discovery(
    path: str | None,
    max_sessions: int | None,
    max_input_tokens: int | None,
    dry_run: bool,
    fmt: str,
) -> None:
    """Set the per-update budget for broad session discovery."""
    from repowise.cli.commands.decision_cmd import _resolve_decision_repo

    repo_path = _resolve_decision_repo(path, fmt, needs_store=False)
    fields = {
        key: value
        for key, value in (
            ("max_sessions", max_sessions),
            ("max_input_tokens", max_input_tokens),
        )
        if value is not None
    }
    if not fields:
        _emit(repo_path, _load(repo_path), fmt)
        return
    _apply(repo_path, [(f"discovery.{k}", v) for k, v in fields.items()], fmt, dry_run)


@config_group.command("agent-acceptance")
@click.argument("path", required=False, default=None)
@click.option("--on/--off", "enabled", default=None, required=True, help="Let agents accept.")
@click.option("--dry-run", is_flag=True, default=False, help="Show the change; write nothing.")
@format_option()
def config_agent_acceptance(
    path: str | None, enabled: bool | None, dry_run: bool, fmt: str
) -> None:
    """Allow, or forbid, an agent granting a decision authority.

    On by default: an agent's acceptances are recorded as an agent's, with the
    session that signed, on every surface. Off is complete: an agent still
    withdraws authority, proposes candidates and reads what governs.
    """
    from repowise.cli.commands.decision_cmd import _resolve_decision_repo

    repo_path = _resolve_decision_repo(path, fmt, needs_store=False)
    _apply(repo_path, [("agent_acceptance", bool(enabled))], fmt, dry_run)


@config_group.command("approval")
@click.argument("path", required=False, default=None)
@click.option(
    "--on/--off", "enabled", default=None, required=True, help="Make new decisions wait."
)
@click.option("--dry-run", is_flag=True, default=False, help="Show the change; write nothing.")
@format_option()
def config_approval(path: str | None, enabled: bool | None, dry_run: bool, fmt: str) -> None:
    """Make every new decision wait for a person before it governs.

    Off by default: a decision an agent records governs once the commit it
    cites lands on the default branch. On, landing grants nothing and an
    agent's own acceptance is refused; a person accepts with
    `repowise decision confirm`.
    """
    from repowise.cli.commands.decision_cmd import _resolve_decision_repo

    repo_path = _resolve_decision_repo(path, fmt, needs_store=False)
    _apply(repo_path, [("require_approval", bool(enabled))], fmt, dry_run)


@config_group.command("sync")
@click.argument("path", required=False, default=None)
@click.option("--on/--off", "enabled", default=None, required=True, help="Sync during update.")
@click.option("--dry-run", is_flag=True, default=False, help="Show the change; write nothing.")
@format_option()
def config_sync(path: str | None, enabled: bool | None, dry_run: bool, fmt: str) -> None:
    """Keep this repo's decisions in step with its copy on repowise.dev.

    Off by default, and only for a repository you have published there. On,
    every `update` sends the decisions recorded on this machine and brings
    down the ones in force there; `decision push` and `decision pull` do the
    same on request. No model runs, and a network failure never fails an update.
    """
    from repowise.cli.commands.decision_cmd import _resolve_decision_repo

    repo_path = _resolve_decision_repo(path, fmt, needs_store=False)
    _apply(repo_path, [("sync", bool(enabled))], fmt, dry_run)


@config_group.command("update-mining")
@click.argument("path", required=False, default=None)
@click.option(
    "--on/--off", "enabled", default=None, required=True, help="Mine new history on update."
)
@click.option("--dry-run", is_flag=True, default=False, help="Show the change; write nothing.")
@format_option()
def config_update_mining(path: str | None, enabled: bool | None, dry_run: bool, fmt: str) -> None:
    """Let `repowise update` read new pull requests and commits with the model.

    Off by default: init reads the history once, and an update keeps
    decisions current without calling a model. On, each update also mines the
    new range, structures new inline markers and checks whether a change
    replaced a decision it touches, using the configured provider.
    """
    from repowise.cli.commands.decision_cmd import _resolve_decision_repo

    repo_path = _resolve_decision_repo(path, fmt, needs_store=False)
    _apply(repo_path, [("update_mining", bool(enabled))], fmt, dry_run)


@config_group.command("session-start")
@click.argument("path", required=False, default=None)
@click.option(
    "--on/--off", "enabled", default=None, required=True, help="Show decisions at session start."
)
@click.option("--dry-run", is_flag=True, default=False, help="Show the change; write nothing.")
@format_option()
def config_session_start(path: str | None, enabled: bool | None, dry_run: bool, fmt: str) -> None:
    """Open each agent session with the decisions relevant to its working set.

    Off by default. An agent still sees a decision when it edits a file the
    decision governs, and `get_why` answers for any path. On, the session
    start hook also lists the decisions that govern the files a session is
    likely to touch (changed, staged, or edited last session).
    """
    from repowise.cli.commands.decision_cmd import _resolve_decision_repo

    repo_path = _resolve_decision_repo(path, fmt, needs_store=False)
    _apply(repo_path, [("session_start", bool(enabled))], fmt, dry_run)


@config_group.command("upkeep-prompt")
@click.argument("path", required=False, default=None)
@click.option(
    "--on/--off", "enabled", default=None, required=True, help="Ask the agent to settle them."
)
@click.option("--dry-run", is_flag=True, default=False, help="Show the change; write nothing.")
@format_option()
def config_upkeep_prompt(path: str | None, enabled: bool | None, dry_run: bool, fmt: str) -> None:
    """After a commit that changes governed code, ask the agent to settle each decision.

    Off by default. On, the commit hook names up to three decisions in force
    over the files the commit changed, once per decision a session, with the
    one command for each outcome: it still holds (`decision reaffirm`), this
    change replaced it, or this change knowingly breaks it (`decision
    deprecate`). Every firing is logged so `repowise hook stats` can show
    whether agents act on it.
    """
    from repowise.cli.commands.decision_cmd import _resolve_decision_repo

    repo_path = _resolve_decision_repo(path, fmt, needs_store=False)
    _apply(repo_path, [("upkeep_prompt", bool(enabled))], fmt, dry_run)
    if enabled and not dry_run:
        # Fired from the same per-install shell entry as the capture prompt.
        from repowise.cli.editor_integrations.claude_config import set_claude_code_capture_hook

        set_claude_code_capture_hook(True)


@config_group.command("capture-prompt")
@click.argument("path", required=False, default=None)
@click.option(
    "--on/--off", "enabled", default=None, required=True, help="Ask the agent to record."
)
@click.option("--dry-run", is_flag=True, default=False, help="Show the change; write nothing.")
@format_option()
def config_capture_prompt(
    path: str | None, enabled: bool | None, dry_run: bool, fmt: str
) -> None:
    """Ask the agent to record a decision after a commit that states one.

    On by default. An agent cannot decline a hook, so this fires at most once
    a session, only on a commit whose message carries two or more decision
    signals, and never on one a record already cites. It proposes; nothing is
    recorded without the agent running `repowise decision add`.

    `--off` is per repository and leaves the per-install shell hook in place:
    the hook starts nothing on a shell call that is not a commit, and stays
    silent in a repository with the prompt off.
    """
    from repowise.cli.commands.decision_cmd import _resolve_decision_repo

    repo_path = _resolve_decision_repo(path, fmt, needs_store=False)
    _apply(repo_path, [("capture_prompt", bool(enabled))], fmt, dry_run)
    if dry_run:
        return
    # The flag is per repository; the hook it fires from is a per-install
    # matcher, and the shared one deliberately excludes the shell tools.
    # Writing the flag without this would store a switch nothing reads.
    # Off removes nothing: other repositories rely on the same entry.
    from repowise.cli.editor_integrations.claude_config import (
        claude_code_capture_hook_installed,
        set_claude_code_capture_hook,
    )

    settings = set_claude_code_capture_hook(True) if enabled else None
    if fmt == "json":
        emit_json(
            {
                "repo": str(repo_path),
                "capture_prompt": bool(enabled),
                "hook_settings_file": str(settings) if settings else None,
                "hook_installed": claude_code_capture_hook_installed(),
            }
        )
        return
    if enabled and not claude_code_capture_hook_installed():
        # The flag alone is a switch nothing reads. Silence here is the defect
        # this command was changed to fix, one level down.
        console.print(
            "[yellow]Flag written, but no Claude Code settings file was found to "
            "install the shell hook into, so nothing will fire it. Run "
            "`repowise init` or install the editor integration first.[/yellow]"
        )
        return
    if settings is not None:
        console.print(
            f"[dim]Updated the shell PostToolUse hook in {settings}. A shell call "
            "that is not a commit starts nothing.[/dim]"
        )


@click.group("source")
def source_group() -> None:
    """List and switch individual capture sources."""


@source_group.command("list")
@click.argument("path", required=False, default=None)
@format_option()
def source_list(path: str | None, fmt: str) -> None:
    """List every capture source with its capabilities and current state."""
    from repowise.cli.commands.decision_cmd import _resolve_decision_repo

    repo_path = _resolve_decision_repo(path, fmt, needs_store=False)
    _emit(repo_path, _load(repo_path), fmt)


@source_group.command("set")
@click.argument("source", type=click.Choice(list(_TOGGLABLE)))
@click.argument("path", required=False, default=None)
@click.option("--on/--off", "enabled", default=None, help="Enable or disable this source.")
@click.option(
    "--llm/--no-llm",
    "llm",
    default=None,
    help="Allow or forbid this source's model stage.",
)
@click.option("--dry-run", is_flag=True, default=False, help="Show the change; write nothing.")
@format_option()
def source_set(
    source: str,
    path: str | None,
    enabled: bool | None,
    llm: bool | None,
    dry_run: bool,
    fmt: str,
) -> None:
    """Switch one capture source, or its model stage, on or off."""
    from repowise.cli.commands.decision_cmd import _resolve_decision_repo

    if enabled is None and llm is None:
        raise reasoned_error(
            "Name the change: --on or --off for the source, --llm or --no-llm for its "
            "model stage.",
            reason="invalid_args",
            next_step=f"repowise decision source set {source} --on",
        )

    repo_path = _resolve_decision_repo(path, fmt, needs_store=False)
    changes = [
        (f"sources.{source}.{field}", value)
        for field, value in (("enabled", enabled), ("llm", llm))
        if value is not None
    ]
    _apply(repo_path, changes, fmt, dry_run)


# ---------------------------------------------------------------------------
# decision llm
# ---------------------------------------------------------------------------


@click.command("llm")
@click.argument("path", required=False, default=None)
@click.option("--on/--off", "enabled", default=None, required=True, help="Master LLM switch.")
@click.option("--dry-run", is_flag=True, default=False, help="Show the change; write nothing.")
@format_option()
def llm_command(path: str | None, enabled: bool | None, dry_run: bool, fmt: str) -> None:
    """Turn all decision-extraction model calls on or off.

    Off is a complete mode, not a degraded one: deterministic capture,
    transcript ingestion and manual decisions all keep working, and already
    accepted decisions keep governing.
    """
    from repowise.cli.commands.decision_cmd import _resolve_decision_repo

    repo_path = _resolve_decision_repo(path, fmt, needs_store=False)
    _apply(repo_path, [("llm", bool(enabled))], fmt, dry_run)
