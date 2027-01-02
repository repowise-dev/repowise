"""``repowise config``: find, explain and change any repowise setting.

Every subcommand reads the one settings registry (``repowise.core.settings``),
so a setting an area declares is listed, explained and settable here with no
edit to this file. ``set`` and ``reset`` validate through the registry and
write through the area's own writer.
"""

from __future__ import annotations

import json
import os
from pathlib import Path, PureWindowsPath
from typing import Any

import click
from rich.markup import escape
from rich.table import Table

from repowise.cli.helpers import console, warn
from repowise.cli.output import emit_json, emit_refusal, format_option, notice_console
from repowise.core.settings import AREAS, Resolved, Setting, Source
from repowise.core.settings.plugins import is_plugin_secret, set_secret_command
from repowise.core.settings.views import (
    APPLIES,
    change_report,
    path_flag,
    requirement,
    resolve_many,
    view,
)
from repowise.core.settings.views import changed as _changed

_PATH_HELP = "A path inside the repository (defaults to the current directory)."


@click.group(name="config")
def config_group() -> None:
    """Find, explain and change repowise settings.

    `list` shows every setting with its value and where it came from,
    `explain <key>` says what one does, `set <key> <value>` changes it and
    prints the undo command, `reset <key>` goes back to the default, and
    `set-secret <VAR>` saves a plugin or provider secret in .repowise/.env.
    """
    from repowise.core.registry.plugins import load_plugins

    # Installed plugins add their settings as they load (the plugins area).
    load_plugins()


# ---------------------------------------------------------------------------
# reading
# ---------------------------------------------------------------------------


def _repo(path: str | None, fmt: str) -> Path:
    from repowise.cli.helpers import resolve_command_target

    target = resolve_command_target(path=path)
    if fmt == "json":
        return target.single_repo_path()
    return target.narrow(notice_console(fmt), command="config", repo_option=False)


def _setting(key: str, fmt: str) -> Setting:
    from difflib import get_close_matches

    from repowise.core.settings import all_settings, get

    try:
        return get(key)
    except KeyError:
        keys = [s.key for s in all_settings()]
        # A section name (``mcp``, ``decisions.sources``) is a prefix of the
        # keys meant, which a spelling match ranks below unrelated keys.
        under = [k for k in keys if k.startswith(f"{key}.")]
        near = under[:3] or get_close_matches(key, keys, n=3)
        hint = f" Did you mean {', '.join(near)}?" if near else ""
        more = f" ({len(under)} settings start with {key}.)" if len(under) > 3 else ""
        remedy = (
            f"`repowise config list --area {key}` shows every setting in that area."
            if key in AREAS
            else "`repowise config list` shows every setting."
        )
        emit_refusal("unknown_setting", f"No setting named {key}.{hint}{more}", fmt, remedy=remedy)
        raise AssertionError("unreachable") from None


def _resolve_all(root: Path, settings: tuple[Setting, ...], fmt: str) -> list[Resolved]:
    """Each setting's value, reading each file once. A broken file is refused."""
    from repowise.core.repo_config import RepoConfigError

    try:
        return resolve_many(root, settings)
    except RepoConfigError as exc:
        emit_refusal(
            "config_unreadable", str(exc), fmt, remedy="Fix the file, then run this again."
        )
        raise AssertionError("unreachable") from None


def _text(value: Any) -> str:
    if value is None:
        return "unset"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v) for v in value) if value else "(none)"
    if isinstance(value, dict):
        return json.dumps(value) if value else "(none)"
    return str(value)


def _source(r: Resolved) -> str:
    return r.source.value.replace("_", " ")


def _note(s: Setting, r: Resolved) -> str:
    if r.problem:
        return f"[yellow]{escape(r.problem)}[/yellow]"
    if r.source is Source.ENV and s.env is not None:
        return f"[cyan]from {s.env.name}[/cyan]"
    if _changed(s, r):
        return f"[dim]default {escape(_text(s.default))}[/dim]"
    return ""


@config_group.command(name="list")
@click.option("--area", type=click.Choice(list(AREAS)), default=None, help="Only this area.")
@click.option("--changed", "only_changed", is_flag=True, help="Only settings not at their default.")
@click.option(
    "--suggested",
    is_flag=True,
    help="Only settings worth changing in this repository, with why and the command.",
)
@click.option("--all", "include_internal", is_flag=True, help="Include debug and test settings.")
@click.option("--path", default=None, help=_PATH_HELP)
@format_option()
def config_list(
    area: str | None,
    only_changed: bool,
    suggested: bool,
    include_internal: bool,
    path: str | None,
    fmt: str,
) -> None:
    """List settings by area, with their values and where each came from."""
    from repowise.core.settings import all_settings, settings_in

    root = _repo(path, fmt)
    if suggested:
        _list_suggested(root, area, path, fmt)
        return
    pool = settings_in(area) if area else all_settings()
    settings = tuple(s for s in pool if include_internal or not s.internal)
    rows = [
        (s, r)
        for s, r in zip(settings, _resolve_all(root, settings, fmt), strict=True)
        if not only_changed or _changed(s, r)
    ]
    warning = None
    if area in (None, "generation"):
        from repowise.core.providers.embedding.resolve import ollama_dimension_warning

        warning = ollama_dimension_warning(root)
    _emit_list(rows, root=root, fmt=fmt, warning=warning)


def _emit_list(
    rows: list[tuple[Setting, Resolved]], *, root: Path, fmt: str, warning: str | None
) -> None:
    if fmt == "json":
        payload: dict[str, Any] = {"repo": str(root), "settings": [view(s, r) for s, r in rows]}
        if warning:
            payload["warnings"] = [warning]
        emit_json(payload)
        return
    if warning:
        console.print(f"[yellow]Warning: {escape(warning)}[/yellow]")
    _print_list(rows)


def _print_list(rows: list[tuple[Setting, Resolved]]) -> None:
    if not rows:
        console.print("[dim]Every setting here is at its default.[/dim]")
        return
    for area in AREAS:
        in_area = [(s, r) for s, r in rows if s.area == area]
        if not in_area:
            continue
        table = Table(box=None, pad_edge=False, show_header=False)
        for _ in range(3):
            table.add_column()
        for s, r in in_area:
            key = f"[bold]{s.key}[/bold]" if _changed(s, r) else s.key
            table.add_row(f"  {key}", escape(_text(r.value)), _note(s, r))
        console.print(f"\n[bold]{area}[/bold]")
        console.print(table)
    changed = sum(_changed(s, r) for s, r in rows)
    console.print(
        f"\n[dim]{changed} changed from the default. "
        "`repowise config explain <key>` says what one does.[/dim]"
    )


def suggested_line(count: int, path: str | None = None) -> str | None:
    """The one line doctor, status and init print about suggestions; ``None`` for none."""
    if not count:
        return None
    from repowise.cli.ui.result_panels import SUGGESTED_STEP

    noun = "option fits" if count == 1 else "options fit"
    return f"{count} {noun} this repo: {SUGGESTED_STEP}{path_flag(path)}"


def suggested_for(root: Path) -> list[Any]:
    """:func:`~repowise.core.settings.suggest.suggestions`, or none when they fail.

    For commands whose job is something else: a suggestion is never worth
    failing ``doctor``, ``status`` or ``init`` over.
    """
    try:
        from repowise.core.settings.suggest import suggestions

        return suggestions(root)
    except Exception:
        return []


def _list_suggested(root: Path, area: str | None, path: str | None, fmt: str) -> None:
    from repowise.core.settings import get
    from repowise.core.settings.suggest import suggestions

    found = [s for s in suggestions(root) if area is None or get(s.key).area == area]
    if area is None:
        from repowise.core.setup_state import record_step_ran

        # The settings setup step runs this listing; "left as it is" leaves no
        # trace, so it is reviewed until a setting not listed here is suggested.
        record_step_ran(root, "settings_suggested", sorted(s.key for s in found))
    if fmt == "json":
        emit_json({"repo": str(root), "suggestions": [s.to_dict() for s in found]})
        return
    if not found:
        scope = f"in the {area} area " if area else ""
        console.print(f"[dim]Every setting {scope}fits this repository as it is.[/dim]")
        return
    for s in found:
        command = s.command
        if command.startswith("repowise config set "):
            command += path_flag(path)
        console.print(
            f"\n[bold]{s.key}[/bold]: {escape(_text(s.current))} -> {escape(_text(s.value))}"
        )
        console.print(f"  {escape(s.reason)}")
        console.print(f"  [dim]{escape(s.impact)}[/dim]")
        console.print(f"  Run: [bold]{escape(command)}[/bold]")
    console.print("")


@config_group.command(name="get")
@click.argument("key")
@click.option("--path", default=None, help=_PATH_HELP)
@format_option()
def config_get(key: str, path: str | None, fmt: str) -> None:
    """Print one setting's value and where it came from."""
    setting = _setting(key, fmt)
    root = _repo(path, fmt)
    (resolved,) = _resolve_all(root, (setting,), fmt)
    if fmt == "json":
        emit_json({"repo": str(root), **view(setting, resolved)})
        return
    line = f"{setting.key} = {escape(_text(resolved.value))}  [dim]({_source(resolved)})[/dim]"
    console.print(f"{line}  {_note(setting, resolved)}".rstrip())


def _explain_extra(s: Setting, root: Path, path: str | None) -> dict[str, Any]:
    extra: dict[str, Any] = {"applies": APPLIES[s.reload], "accepts": requirement(s)}
    if is_plugin_secret(s):
        extra["set_with"] = f"{set_secret_command(s.key)}{path_flag(path)}"
    elif s.scope == "env":
        extra["set_with"] = f"{s.key}=<value> in the environment"
    else:
        extra["set_with"] = f"repowise config set {s.key} <value>{path_flag(path)}"
        extra["reset_with"] = f"repowise config reset {s.key}{path_flag(path)}"
    if s.key == "wiki_style":
        from repowise.core.generation.styles import list_styles

        extra["styles"] = [spec.name for spec in list_styles(root)]
    return extra


def _explain_rows(s: Setting, r: Resolved, extra: dict[str, Any]) -> list[tuple[str, str]]:
    rows = [
        ("Value", f"{_text(r.value)} ({_source(r)})"),
        ("Default", _text(s.default)),
        ("Accepts", extra["accepts"]),
        ("Where", f"{s.path} ({s.key})" if s.path else "the environment only"),
    ]
    if s.env is not None and s.scope != "env":
        wins = "wins over the file" if s.env.wins else "used when the file does not say"
        rows.append(("Env", f"{s.env.name} ({wins})"))
    rows.append(("Applies", extra["applies"]))
    if "styles" in extra:
        rows.append(("Styles", ", ".join(extra["styles"])))
    rows.append(("Change", extra["set_with"]))
    if "reset_with" in extra:
        rows.append(("Reset", extra["reset_with"]))
    return rows


@config_group.command(name="explain")
@click.argument("key")
@click.option("--path", default=None, help=_PATH_HELP)
@format_option()
def config_explain(key: str, path: str | None, fmt: str) -> None:
    """Say what one setting does, what it accepts, and how to change it."""
    setting = _setting(key, fmt)
    root = _repo(path, fmt)
    (resolved,) = _resolve_all(root, (setting,), fmt)
    extra = _explain_extra(setting, root, path)
    if fmt == "json":
        emit_json({"repo": str(root), **view(setting, resolved), **extra})
        return
    console.print(f"\n[bold]{setting.key}[/bold]\n  {escape(setting.description)}")
    if resolved.problem:
        console.print(f"  [yellow]{escape(resolved.problem)}[/yellow]")
    table = Table(box=None, pad_edge=False, show_header=False)
    table.add_column(style="dim")
    table.add_column()
    for label, value in _explain_rows(setting, resolved, extra):
        table.add_row(f"  {label}", escape(value))
    console.print(table)
    console.print("")


# ---------------------------------------------------------------------------
# writing
# ---------------------------------------------------------------------------


def _write(
    action: str, key: str, value: str | None, path: str | None, fmt: str, warning: str | None = None
) -> None:
    from repowise.core.repo_config import RepoConfigError
    from repowise.core.settings.writers import EnvOnlyError, parse_text, reset_value, set_value

    setting = _setting(key, fmt)
    root = _repo(path, fmt)
    try:
        if action == "set":
            change = set_value(root, key, parse_text(setting, value or ""))
        else:
            change = reset_value(root, key)
    except EnvOnlyError as exc:
        emit_refusal("env_only", str(exc), fmt)
    except RepoConfigError as exc:
        emit_refusal(
            "config_unreadable",
            f"{exc}. Nothing was saved, so the file keeps what it has.",
            fmt,
            remedy="Fix the file, then run this again.",
        )
    except ValueError as exc:
        emit_refusal("invalid_value", str(exc), fmt, accepts=requirement(setting))
    if action == "set" and key == "provider" and change.changed:
        from repowise.cli.platform.telemetry import record_provider_configured

        record_provider_configured(str(change.after.value), "config")
    confirmed = _confirm_endpoint(key, change, root) if action == "set" else None
    _report(action, change, root, path, fmt, confirmed, warning)


def _confirm_endpoint(key: str, change: Any, root: Path) -> bool | None:
    """Confirm a ``<provider>.base_url`` typed here for this repo on this machine.

    A committed ``config.yaml`` endpoint is refused until someone here
    confirms it. Setting it from a terminal a person types into is that
    confirmation, as saving it in Settings or a yes in ``repowise init`` is.
    A run with no console (an agent, a script) only writes the value, so a
    repo's own instructions cannot get an agent to confirm its host. The
    settings API writes the same key without confirming it. ``None`` when
    *key* is not an endpoint.
    """
    from repowise.cli._stdio import stdin_is_console
    from repowise.core.providers.llm.resolve import trust_base_url
    from repowise.core.settings.areas.providers import base_url_providers

    provider, _, field = key.partition(".")
    url = change.main.written_after
    if field != "base_url" or provider not in base_url_providers() or not isinstance(url, str):
        return None
    if not stdin_is_console():
        return False
    trust_base_url(root, url)
    return True


def _missing_provider_extra(change: Any) -> str | None:
    """The extra a newly chosen provider ships in, when it is not installed here."""
    if change.setting.key != "provider" or not isinstance(change.after.value, str):
        return None
    from repowise.core.providers.llm.registry import provider_missing_extra

    return provider_missing_extra(change.after.value)


def _report(
    action: str,
    change: Any,
    root: Path,
    path: str | None,
    fmt: str,
    confirmed: bool | None = None,
    warning: str | None = None,
) -> None:
    report = change_report(action, change, path)
    if confirmed is not None:
        report["endpoint_confirmed"] = confirmed
    extra = _missing_provider_extra(change) if action == "set" else None
    if fmt == "json":
        if extra:
            from repowise.core.extras import plan_install

            report["install_command"] = plan_install(extra).command
        if warning:
            report["warning"] = warning
        emit_json({"repo": str(root), **report})
        return
    moved = [m for m in (change.main, *change.also) if m.moved]
    _print_report(change, moved, report)
    if confirmed is not None:
        url = escape(str(change.main.written_after))
        console.print(
            f"  [dim]Confirmed {url} for this repo on this machine.[/dim]"
            if confirmed
            else f"  [dim]{url} is not confirmed: run this in a terminal to confirm it.[/dim]"
        )
    if warning:
        # stderr via the shared helper, so --format json stdout stays pure JSON.
        warn(escape(warning))
    if extra:
        import contextlib

        from repowise.cli._stdio import stdin_is_console
        from repowise.cli.ui.extra_install import offer_extra

        # An unreadable stdin aborts the question, which already named the command.
        with contextlib.suppress(EOFError, click.Abort):
            offer_extra(
                console,
                extra,
                f"The {change.after.value} provider",
                interactive=stdin_is_console(),
            )


def _written(value: Any) -> Any:
    from repowise.core.settings.resolve import MISSING

    return None if value is MISSING else value


def _print_report(change: Any, moved: list[Any], report: dict[str, Any]) -> None:
    override = report["env_override"]
    if not change.changed:
        console.print(
            f"[dim]{change.setting.key} is already {escape(_text(change.after.value))}; "
            "nothing changed.[/dim]"
        )
    for m in moved:
        before, after = m.before.value, m.after.value
        if override and before == after:  # the file moved under the variable
            before, after = _written(m.written_before), _written(m.written_after)
        console.print(
            f"[green]✓[/green] {m.setting.key}: {escape(_text(before))} -> {escape(_text(after))}"
        )
    if change.changed:
        console.print(f"  [dim]{escape(report['effect'])}[/dim]")
    if override:
        console.print(
            f"  [yellow]Saved, but {override} is set in this environment and wins over "
            "the file until it is unset.[/yellow]"
        )
    _print_undo(report)


def _print_undo(report: dict[str, Any]) -> None:
    for line in report["undo"]:
        console.print(f"  Undo: [bold]{escape(line)}[/bold]")
    for key in report["undo_by_hand"]:
        console.print(
            f"  Undo: put the old value of {key} back in its file by hand; "
            "no command can carry it safely in this shell."
        )


def _git_bash_root() -> PureWindowsPath | None:
    """The Git install dir when a Git Bash started this process, else None.

    ``git-bash.exe`` sets ``EXEPATH`` to the install dir, ``bin/bash.exe`` (an
    editor's terminal) sets it to ``bin``, and ``usr/bin/bash.exe`` leaves it
    out, so then ``SHELL`` names the folder.
    """
    if not os.environ.get("MSYSTEM"):
        return None
    shell = os.environ.get("SHELL")
    found = os.environ.get("EXEPATH") or (shell and str(PureWindowsPath(shell).parent))
    if not found:
        return None
    root = PureWindowsPath(found)
    while root.name.lower() in {"bin", "cmd", "usr"}:
        root = root.parent
    # A root with no folder of its own would claim every path on the drive.
    return root if root.drive and root.name else None


def _msys_rewrite_warning(value: str) -> str | None:
    """One line naming ``MSYS_NO_PATHCONV=1`` when Git Bash rewrote ``value``.

    Git Bash rewrites a POSIX-looking argument such as ``/app`` into a path
    under the Git install (``C:/Program Files/Git/app``) before repowise
    starts, so the file keeps a path nobody typed. MSYS sets ``MSYSTEM`` for
    its children, so under it a value in the Git install is the rewrite until
    proven otherwise. A plain Windows path that happens to live under the
    install dir reads the same and the warning still helps. When
    ``MSYS_NO_PATHCONV=1`` is already set, MSYS rewrote nothing, so a value
    under the install was typed on purpose and stays unwarned.
    """
    if os.environ.get("MSYS_NO_PATHCONV") == "1":
        return None
    install = _git_bash_root()
    if install is None or not PureWindowsPath(value).is_relative_to(install):
        return None
    return (
        f"{value} looks like Git Bash's rewrite of a POSIX path under the Git "
        "install. Run MSYS_NO_PATHCONV=1 repowise config set ... to store the "
        "path as typed."
    )


@config_group.command(name="set")
@click.argument("key")
@click.argument("value")
@click.option("--path", default=None, help=_PATH_HELP)
@format_option()
def config_set(key: str, value: str, path: str | None, fmt: str) -> None:
    """Change one setting; prints what changed, its effect, and the undo command.

    VALUE is read as the setting's type: true or false for a switch, a
    number, a,b or [a, b] for a list (use [a, b] when an item holds a comma).
    """
    warning = _msys_rewrite_warning(value)
    _write("set", key, value, path, fmt, warning)


@config_group.command(name="reset")
@click.argument("key")
@click.option("--path", default=None, help=_PATH_HELP)
@format_option()
def config_reset(key: str, path: str | None, fmt: str) -> None:
    """Put one setting back to its default."""
    _write("reset", key, None, path, fmt)


@config_group.command(name="set-secret")
@click.argument("variable")
@click.option("--path", default=None, help=_PATH_HELP)
@click.option(
    "--stdin",
    "from_stdin",
    is_flag=True,
    help="Read the value from stdin, never a prompt. With --format json it is read only then.",
)
@format_option()
def config_set_secret(variable: str, path: str | None, from_stdin: bool, fmt: str) -> None:
    """Save a plugin token or provider API key in .repowise/.env, git-ignored.

    The value comes from a hidden prompt, or from stdin when one is piped in,
    never from the command line, so it stays out of shell history and process
    lists. Every later run in this repository reads it, from any shell or
    agent session. An agent hands this command to the person; it never pipes
    in a secret it holds. With --format json it never prompts and reads stdin
    only with --stdin: without a value it answers needs_human at once (exit 3).

    \b
    VARIABLE is a plugin secret (REPOWISE_PLUGIN_SENTRY_TOKEN) or a provider
    API key (ANTHROPIC_API_KEY). A variable that says where a token is sent
    is read from the process environment only and is refused here.
    """
    _refuse_setting_key(variable.strip(), fmt)
    name = variable.strip().upper()
    _refuse_unsaveable(name, fmt)
    root = _repo(path, fmt)
    _refuse_tracked_env(root, fmt)
    command = f"{set_secret_command(name)}{path_flag(path)}"
    value = _secret_value(name, command, fmt, from_stdin=from_stdin)
    _save_secret(root, name, value, fmt, path)


def _refuse_setting_key(variable: str, fmt: str) -> None:
    """Refuse a dotted setting key, which ``config set`` changes, with that command."""
    from repowise.core.settings import get

    if "." not in variable:
        return
    try:
        key = get(variable).key
    except KeyError:
        # Not quoted back: a pasted key=value would put the value in the output.
        emit_refusal(
            "not_a_variable_name",
            "A dotted name is a setting key, not a secret's variable. A setting is changed "
            "with `repowise config set <key>` and its value.",
            fmt,
            remedy="`repowise config list` shows every setting.",
        )
        return
    emit_refusal(
        "not_a_variable_name",
        f"{key} is a setting, not a secret, so it is not saved in .repowise/.env.",
        fmt,
        remedy=f"Run `repowise config set {key}` with its value.",
        next_command=f"repowise config set {key}",
    )


def _refuse_tracked_env(root: Path, fmt: str) -> None:
    """Refuse when git already tracks ``.repowise/.env``: an ignore rule cannot hide it then."""
    import subprocess

    try:
        proc = subprocess.run(
            ["git", "ls-files", "--error-unmatch", "--", ".repowise/.env"],
            cwd=root,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return  # no git to ask, so nothing can commit the file either
    if proc.returncode == 0:
        emit_refusal(
            "env_tracked",
            "Nothing was saved. Git tracks .repowise/.env in this repository, so a secret "
            "written there would show in the next commit.",
            fmt,
            remedy="Untrack it with `git rm --cached .repowise/.env`, then run this again.",
        )


def _provider_key_vars() -> list[str]:
    from repowise.core.providers.llm.registry import PROVIDER_API_KEY_ENVS

    return sorted({var for envs in PROVIDER_API_KEY_ENVS.values() for var in envs})


def _plugin_secret_vars() -> list[str]:
    from repowise.core.settings import settings_in

    return sorted(s.key for s in settings_in("plugins") if is_plugin_secret(s))


def _refuse_unsaveable(name: str, fmt: str) -> None:
    """Refuse *name* unless it is a plugin secret or a provider API key."""
    import re

    from repowise.core.settings import by_env
    from repowise.core.settings.plugins import is_destination_var

    if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", name):
        # Not quoted back: a pasted NAME=value would put the value in the output.
        emit_refusal(
            "not_a_variable_name",
            "Give the variable's name only (letters, digits and _). The value is asked "
            "for next, never taken from the command line.",
            fmt,
        )
    if name in _provider_key_vars():
        return
    setting = by_env(name)
    if setting is not None and is_plugin_secret(setting):
        return
    if is_destination_var(name):
        emit_refusal(
            "env_only",
            f"{name} says where a token is sent, so repowise reads it from the process "
            "environment only and a cloned repository's .repowise/.env can never redirect "
            "a token. Set it in the shell that starts repowise.",
            fmt,
            remedy=f"export {name}=<value>",
        )
    accepted = ", ".join(_plugin_secret_vars() + _provider_key_vars())
    emit_refusal(
        "not_a_repo_secret",
        f"{name} is not a plugin secret or a provider API key, so it does not belong in "
        f".repowise/.env. This command saves one of {accepted}.",
        fmt,
        remedy="`repowise config explain <key>` says how any other setting is set.",
    )


def _interactive() -> bool:
    from repowise.cli._stdio import stdin_is_console

    return stdin_is_console()


def _read_stdin() -> str:
    import sys

    return sys.stdin.read() if sys.stdin is not None else ""


def _secret_value(name: str, command: str, fmt: str, *, from_stdin: bool = False) -> str:
    """The value from a hidden prompt or piped stdin. Surrounding whitespace is dropped,
    as the ``.env`` reader drops it. Asks for a person when there is neither.

    ``--format json`` is how an agent runs it, and an agent's stdin is often a
    pipe left open or ``NUL``: reading it would wait forever, a prompt would
    wait on a console nobody sees. So JSON reads stdin only when *from_stdin*
    (``--stdin``) says a value is piped, and never prompts. It is a flag, not
    a peek at the pipe, since a producer slower than any wait (a vault read)
    would be taken for no value. In text mode piped stdin is read to its end.
    """
    from repowise.cli.errors import failed_exit
    from repowise.cli.exit_codes import EXIT_NEEDS_HUMAN

    if from_stdin:
        value = _read_stdin()
    elif fmt == "json":
        value = ""
    elif _interactive():
        value = click.prompt(
            f"{name} (hidden)", hide_input=True, default="", show_default=False, err=True
        )
    else:
        value = _read_stdin()
    # PowerShell 5.1 starts piped text with a byte order mark.
    value = value.lstrip(chr(0xFEFF)).strip()
    if value:
        return value
    why = f"No value for {name} came in. A person runs this in a terminal and types it."
    if fmt == "json":
        emit_json({"status": "needs_human", "command": command, "why": why})
    else:
        notices = notice_console(fmt)
        notices.print(f"[red]{escape(why)}[/red]")
        notices.print(f"[dim]Run {escape(command)} in a terminal.[/dim]")
    # The next step is a person's, so an agent hands it over instead of retrying.
    raise failed_exit("needs_human", EXIT_NEEDS_HUMAN)


def _save_secret(root: Path, name: str, value: str, fmt: str, path: str | None = None) -> None:
    import os

    from repowise.cli.ui.env_persistence import _save_key_to_dotenv
    from repowise.core.repo_config import RepoConfigError, get_repowise_dir

    # The .env reader ends a value at a line break or at " #" (a comment).
    if any(cut in value for cut in ("\n", "\r", " #", "\t#")):
        emit_refusal(
            "unreadable_value",
            f"Nothing was saved. The value for {name} holds a line break or a ' #', "
            "which .repowise/.env would cut short.",
            fmt,
        )
    try:
        replaced = _save_key_to_dotenv(root, name, value)
    except (RepoConfigError, OSError) as exc:
        # The path and the OS reason only: neither carries the value.
        emit_refusal("env_unwritable", f"Nothing was saved. {exc}", fmt)
    overridden = bool((os.environ.get(name) or "").strip())
    verify = _verify_command(name, path)
    if fmt == "json":
        emit_json(
            {
                "status": "saved",
                "variable": name,
                "file": str(get_repowise_dir(root) / ".env"),
                "replaced": replaced,
                "environment_wins": overridden,
                "verify_command": verify,
            }
        )
        return
    note = ", replacing the previous value" if replaced else ""
    console.print(f"[green]✓[/green] Saved {name} to .repowise/.env{note}.")
    if overridden:
        console.print(
            f"  [yellow]{name} is also set in this environment, and that value wins over "
            "the file until it is unset.[/yellow]"
        )
    console.print(f"  Verify: [cyan]{escape(verify)}[/cyan]")


def _verify_command(name: str, path: str | None = None) -> str:
    """The command that shows *name* works: its catalog plugin's sync, else doctor or the listing.

    Each names the repository with *path* when it takes one (``repowise plugins`` reads the
    current directory only).
    """
    from repowise.core.plugins.catalog import CATALOG

    if name in _provider_key_vars():
        from repowise.core.paste import paste_path

        # doctor takes the repository as an argument, not --path.
        return f"repowise doctor {paste_path(path)}" if path else "repowise doctor"
    item = next((i for i in CATALOG if name in i.settings), None)
    if item is None:
        return "repowise plugins"
    return (
        f"{item.verify}{path_flag(path)}"
        if item.verify.startswith("repowise sources sync")
        else item.verify
    )


@config_group.command(name="hints")
@click.argument("state", type=click.Choice(["on", "off"]))
def config_hints(state: str) -> None:
    """Turn the occasional repowise.dev tip on or off."""
    from repowise.cli import hints

    hints.set_enabled(state == "on")
    if state == "on":
        console.print("[green]✓[/green] repowise.dev tips are on (at most one a week each).")
    else:
        console.print("[green]✓[/green] repowise.dev tips are off.")


config_command = config_group
