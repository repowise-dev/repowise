"""Point a mis-invoked command at the invocation that works.

Agents guess flags and subcommands from habit: ``--json`` where repowise takes
``--format json``, ``--path`` where the path is a positional argument, a
subcommand that does not exist, one ``--score`` followed by several files.
Click's own message names the mistake and, at best, a spelling neighbour, so
the agent guesses again. Each hint here names the command that works, derived
from the command's own parameters, so it never drifts from the CLI.
"""

from __future__ import annotations

import re
from difflib import get_close_matches

import click

#: Click before 8.4 has no ``NoSuchCommand``; its message is the only carrier.
_NO_SUCH_COMMAND = re.compile(r"No such command '(.+)'\.")

#: Longer listings are left to ``--help``, which the usage line already names.
_MAX_LISTED = 15


def add_usage_hint(exc: click.UsageError) -> None:
    """Rewrite *exc*'s message to name the right invocation, when one is known."""
    ctx = exc.ctx
    if ctx is None:
        return
    if isinstance(exc, click.NoSuchOption):
        hint = _option_hint(ctx, exc.option_name)
        if hint:
            _replace(exc, f"No such option: {exc.option_name}. {hint}")
        return
    name = getattr(exc, "command_name", None)
    if name is None:
        match = _NO_SUCH_COMMAND.fullmatch(exc.message)
        name = match.group(1) if match else None
    if name is None or not isinstance(ctx.command, click.Group):
        return
    # Matching resolves candidate commands, importing their modules and any
    # plugins. A broken one must not replace the usage error.
    try:
        hint = _command_hint(ctx, name)
    except Exception:
        return
    if hint:
        _replace(exc, f"No such command {name!r}. {hint}")


def _replace(exc: click.UsageError, message: str) -> None:
    exc.message = message
    # Click's spelling neighbours (``--json`` -> ``--scope``) would follow the
    # exact answer and contradict it. Set through ``__dict__``: newer Click
    # declares the attribute final.
    if "possibilities" in vars(exc):
        vars(exc)["possibilities"] = None


def _option_hint(ctx: click.Context, option: str) -> str | None:
    params = ctx.command.params
    if option == "--json":
        for param in params:
            if (
                isinstance(param, click.Option)
                and "--format" in param.opts
                and isinstance(param.type, click.Choice)
                and "json" in param.type.choices
            ):
                return "Use --format json."
    stem = option.lstrip("-").replace("-", "_")
    for param in params:
        if (
            isinstance(param, click.Argument)
            and param.name
            and (param.name == stem or param.name.startswith(f"{stem}_"))
        ):
            usage = " ".join(ctx.command.collect_usage_pieces(ctx))
            name = param.human_readable_name.strip("[].")
            return f"{name} is an argument, not an option: {ctx.command_path} {usage}"
    return None


def _command_hint(ctx: click.Context, name: str) -> str | None:
    group = ctx.command
    assert isinstance(group, click.Group)
    names = group.list_commands(ctx)
    if ctx.parent is None and (hint := _tool_hint(name)):
        return hint
    # Resolving a lazy command imports its module, so only the names about to
    # be shown are checked for ``hidden``, never the whole root listing.
    near = [n for n in get_close_matches(name, names, n=3) if _shown(group, ctx, n)]
    if near:
        return f"Did you mean {', '.join(near)}?"
    repeat = _repeat_hint(ctx)
    if repeat:
        return repeat
    if len(names) <= _MAX_LISTED:
        shown = [n for n in names if _shown(group, ctx, n)]
        if shown:
            return f"Commands: {', '.join(shown)}."
    return None


def _tool_hint(name: str) -> str | None:
    """An MCP tool's name typed as a command: the command that does the same."""
    from repowise.cli.commands._tool_adapters import TOOL_TO_COMMAND
    from repowise.core.registry.tool_selection import DEFAULT_TOOLS

    tool = name.replace("-", "_")
    if tool in TOOL_TO_COMMAND:
        instead = f"In the shell use: {TOOL_TO_COMMAND[tool]}"
    elif tool in DEFAULT_TOOLS:
        instead = "No command does the same."
    else:
        return None
    return f"It is an MCP tool, which your agent calls. {instead}"


def _repeat_hint(ctx: click.Context) -> str | None:
    """A stray positional after a repeatable option was meant as another value.

    ``health --score a.py b.py`` reads ``b.py`` as the next argument, and with
    the group's arguments filled, as a subcommand name.
    """
    for param in ctx.command.params:
        if (
            isinstance(param, click.Option)
            and param.multiple
            and ctx.params.get(param.name or "")
            and param.opts
        ):
            opt = max(param.opts, key=len)
            return f"{opt} takes one value; repeat it for each: {opt} A {opt} B."
    return None


def _shown(group: click.Group, ctx: click.Context, name: str) -> bool:
    cmd = group.get_command(ctx, name)
    return cmd is not None and not cmd.hidden
