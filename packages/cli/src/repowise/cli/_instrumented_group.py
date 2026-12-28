"""The root Click group, instrumented for anonymous telemetry.

A single seam wraps every CLI invocation: it shows the one-time opt-out notice,
times the command, classifies the outcome, and records exactly one
``command_run`` event. Doing it here (rather than in each command) guarantees
uniform, complete coverage and keeps telemetry out of business logic.

Privacy: only the command name, a known subcommand name, option *names*, the
outcome, and a duration are captured. Positional arguments (which may be file
paths) are never recorded — a subcommand is only logged when it matches a real
registered subcommand of a group.
"""

from __future__ import annotations

import contextlib
import errno
import os
import re
import sys
import time

import click

from repowise.cli.exit_codes import IntendedExit


def _stdout_closed(exc: BaseException) -> bool:
    """True when *exc* is a write to a stdout pipe whose reader has exited.

    POSIX raises ``BrokenPipeError``. Windows raises a plain ``OSError`` with
    ``EINVAL`` from the flush instead (seen on ``repowise config list | head``),
    so that form counts too, but only when it names no file: an ``EINVAL`` from
    opening a bad path carries its filename. Either way stdout must not be a
    terminal, since only a redirected stdout can lose its reader.
    """
    windows_form = (
        sys.platform == "win32"
        and isinstance(exc, OSError)
        and exc.errno == errno.EINVAL
        and exc.filename is None
    )
    if not (isinstance(exc, BrokenPipeError) or windows_form):
        return False
    try:
        return not sys.stdout.isatty()
    except (OSError, ValueError):
        return False


def _record_group_leaves(exc: BaseException) -> None:
    """Record the class names a task-group crash stamped on its raised leaf.

    Read off the exception or its direct cause, so a command that turns the
    leaf into a reasoned exit keeps the siblings it was raised beside.
    """
    from repowise.core.platform.telemetry import GROUP_LEAF_TYPES_ATTR

    leaves = getattr(exc, GROUP_LEAF_TYPES_ATTR, None) or getattr(
        exc.__cause__, GROUP_LEAF_TYPES_ATTR, None
    )
    if isinstance(leaves, tuple) and leaves:
        from repowise.cli.platform import telemetry

        telemetry.add_command_outcome(error_leaves=",".join(leaves), error_leaf_count=len(leaves))


#: A well-formed long option name, e.g. ``--provider`` or ``--no-cost-tracking``.
_LONG_OPT = re.compile(r"--[A-Za-z][\w-]*")


def _option_name(token: str) -> str:
    """Reduce a CLI token to a bare option *name*, never a value.

    Critical for privacy: option *values* (which can be file paths or exclude
    globs) must never be recorded. This handles every shape Click accepts:

    * ``--name=value``      -> ``--name``
    * ``--name``            -> ``--name``
    * ``-xVALUE`` (attached) -> ``-x``   (drops the attached short-option value)
    * ``-x`` / ``-vv``      -> ``-x`` / ``-v``
    * anything malformed     -> the leading dash run only
    """
    if token.startswith("--"):
        head = token.split("=", 1)[0]
        m = _LONG_OPT.fullmatch(head)
        return m.group(0) if m else "--"
    # Single-dash: keep only the dash and the first option letter, dropping any
    # attached value (``-p/secret/path`` -> ``-p``) or extra combined letters.
    return token[:2]


#: A reason is a short snake_case slug. Anything else (a path, a message) a
#: command put in ``reason`` by mistake is dropped, never sent.
_REASON = re.compile(r"[a-z][a-z0-9_]{0,47}")
#: The statuses an ``Exit`` may name for itself (:func:`repowise.cli.errors.with_reason`).
_EXIT_STATUSES = frozenset({"check_failed"})


def _failure_reason(exc: BaseException) -> str | None:
    """The coarse reason slug *exc* ends the command with, or None.

    A ``reason`` attached at the raise site (:mod:`repowise.cli.errors`) wins.
    Otherwise a refused or missing option names itself by its parameter's
    declared name (``invalid_runs``, ``missing_workload``): that name comes from
    the command's code, never from what was typed. An unknown option has no
    reason, since its name is the user's text.
    """
    reason = getattr(exc, "reason", None)
    if isinstance(reason, str) and _REASON.fullmatch(reason):
        return reason
    if isinstance(exc, click.BadParameter) and exc.param is not None and exc.param.name:
        prefix = "missing" if isinstance(exc, click.MissingParameter) else "invalid"
        return f"{prefix}_{exc.param.name}"
    return None


def _report_reason(exc: BaseException) -> None:
    """Record *exc*'s :func:`_failure_reason` on this run's event, when it has one."""
    reason = _failure_reason(exc)
    if reason:
        from repowise.cli.platform import telemetry

        telemetry.add_command_outcome(failure_reason=reason)


def _plain_stop(exc: BaseException, ctx: click.Context) -> Exception | None:
    """The message alone for a failure that says what to do, else ``None``.

    A folder the walk could not list, a damaged index, or a dependency that
    ``PYTHONPATH`` hides. A traceback would bury it. A run that owes stdout a JSON
    document gets the message as one, already printed.
    """
    # Imported here: only a failed run pays for loading them.
    from repowise.cli._hidden_dependency import hidden_dependency
    from repowise.cli.errors import failed_exit, reasoned_error
    from repowise.cli.output import emit_json, owes_document
    from repowise.core.damaged_index import damaged_index
    from repowise.core.fs_walk import UnlistableDirectoryError

    if isinstance(exc, UnlistableDirectoryError):
        return reasoned_error(str(exc), reason="unlistable_folder")
    if damage := damaged_index(exc):
        if owes_document(ctx):
            emit_json({"error": damage[0], "remedy": damage[1]})
            return failed_exit("store_unreadable")
        return reasoned_error(damage[0], reason="store_unreadable", next_step=damage[1])
    if hidden := hidden_dependency(exc):
        what = f"Repowise cannot run this command: {hidden[0]}"
        if owes_document(ctx):
            emit_json({"error": what, "remedy": hidden[1]})
            return failed_exit("missing_dependency")
        return reasoned_error(what, reason="missing_dependency", next_step=hidden[1])
    return None


def _option_names(cmd: click.Command | None) -> set[str]:
    """Every option name *cmd* declares, both halves of a ``--x/--no-x`` pair."""
    return {
        name
        for param in getattr(cmd, "params", ())
        for name in (*param.opts, *param.secondary_opts)
        if name.startswith("-")
    }


def _own_args(argv: list[str]) -> list[str]:
    """*argv* up to and including the first bare ``--``.

    What follows ``--`` is another program's command line (``perf measure --
    pytest -k slow``): its option names are the user's, not repowise's, so
    they are never recorded. The ``--`` itself stays, as the sign one was given.
    """
    return argv[: argv.index("--") + 1] if "--" in argv else argv


#: What a first-time user runs, in order, shown above the full listing.
START_HERE = (
    ("init", "Index this repo and build its documentation"),
    ("agents add", "Connect your coding agent"),
    ("status", "See what the index holds"),
    ("next", "See what is worth doing first"),
    ("serve", "Open the dashboard in a browser"),
    ("doctor", "Check the install when something is wrong"),
)


class InstrumentedGroup(click.Group):
    """Root group that emits one telemetry event per invocation.

    Also the lazy half of the CLI registry: a command can be registered
    as a ``"module:attr"`` string and is imported only when it is the one
    being run. Dispatching ``repowise status`` used to import all ~35
    command modules; now it imports one.

    ``--help`` still resolves everything, because Click needs each
    command's ``short_help`` to render the listing. That is deliberate:
    the alternative is a duplicated static help map that drifts, and
    ``--help`` is human-interactive while hooks, MCP and scripts never
    call it.
    """

    def __init__(self, *args, discover_plugins: bool = False, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        #: name -> "module:attr", for commands not yet imported.
        self._lazy_commands: dict[str, str] = {}
        #: Only the real root discovers plugins; True once it has.
        self._plugins_pending = discover_plugins

    def _load_plugin_commands(self) -> bool:
        """Load installed plugins once and attach any commands they registered.

        Deferred to an unknown name or a listing because discovery costs
        about 100 ms, which every hook fire would otherwise pay.
        """
        if not self._plugins_pending:
            return False
        self._plugins_pending = False
        from repowise.core.registry import cli_registry
        from repowise.core.registry.plugins import load_plugins

        load_plugins()
        cli_registry.apply(self, replace=False)
        return True

    def main(self, *args, **kwargs):
        # Click expands wildcards in arguments on Windows by default, so a
        # quoted ``--report "artifacts/**/lcov.info"`` arrived as several
        # arguments, without the pruning the commands apply. A command that
        # takes a glob expands it itself, the same on every platform.
        kwargs.setdefault("windows_expand_args", False)
        return super().main(*args, **kwargs)

    def add_lazy_command(self, name: str, target: str) -> None:
        """Register *name* without importing the module that defines it."""
        # Last registration wins, which is what ``click.Group.add_command``
        # does and therefore what plugin overrides have always relied on.
        # Without this drop, an already-resolved (or eagerly registered)
        # command of the same name would keep winning in ``get_command``,
        # silently inverting precedence between a plugin and the OSS CLI.
        self.commands.pop(name, None)
        self._lazy_commands[name] = target

    def add_command(self, cmd: click.Command, name: str | None = None) -> None:
        """Attach *cmd*, superseding any lazy registration of the same name."""
        super().add_command(cmd, name)
        self._lazy_commands.pop(name or cmd.name or "", None)

    def list_commands(self, ctx: click.Context) -> list[str]:
        """Every command name, resolved and unresolved, importing nothing."""
        self._load_plugin_commands()
        return sorted({*super().list_commands(ctx), *self._lazy_commands})

    def format_commands(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        """The full listing, after the few commands to start with."""
        names = self.list_commands(ctx)
        start = [(f"repowise {cmd}", text) for cmd, text in START_HERE if cmd.split()[0] in names]
        if start:
            with formatter.section("Start here"):
                formatter.write_dl(start)
        super().format_commands(ctx, formatter)

    def get_command(self, ctx: click.Context, name: str) -> click.Command | None:
        """Resolve one command, importing its module on first use."""
        resolved = super().get_command(ctx, name)
        if resolved is not None:
            return resolved
        target = self._lazy_commands.get(name)
        if target is None:
            if self._load_plugin_commands():
                return self.get_command(ctx, name)
            return None
        from repowise.core.registry import LazyCommand

        command = LazyCommand(name, target).load()
        # Cached on the group, so a second lookup in the same process
        # (``--help`` after dispatch, telemetry's tail match) is free.
        self.add_command(command, name)
        return command

    def invoke(self, ctx: click.Context):
        from repowise.cli.platform import telemetry

        # Not for ``uninstall``. Reading the consent state resolves
        # ``~/.repowise/``, and that resolution creates the directory even on a
        # pure read, so this ran before any command code and put back the
        # directory the previous ``uninstall --all`` had deleted. The command
        # then reported machine-wide state ``removed`` on every run, forever.
        #
        # Two other writes to the same directory had to be stopped for the same
        # reason (the spool on the way out, the self-heal stamp in ``main``).
        # This is the earliest of the three, which is why it survived them.
        # Read from the unparsed args, not from ``ctx.invoked_subcommand``:
        # Click sets that inside ``MultiCommand.invoke``, which is the call we
        # are wrapping, so up here it is still None for every command and the
        # guard silently never fired.
        pending = getattr(ctx, "protected_args", None) or ctx.args
        if not pending or pending[0] != "uninstall":
            telemetry.maybe_show_notice()

        # The unparsed tail (subcommand + its args) is captured now, before
        # ``super().invoke`` may consume it.
        tail = list(ctx.args)

        start = time.monotonic()
        status = "ok"
        error_type: str | None = None
        try:
            return super().invoke(ctx)
        except click.exceptions.Exit as exc:
            # click's ctx.exit(): code 0 is a clean success (must NOT read as an
            # error), 130 is a Ctrl-C exit, anything else is a real failure.
            code = getattr(exc, "exit_code", 0)
            if code in (0, None):
                status = "ok"
            elif code == 130:
                status = "interrupted"
            else:
                # A verdict the command reached names its own status.
                named = getattr(exc, "status", None)
                status = named if named in _EXIT_STATUSES else "error"
                error_type = None if named in _EXIT_STATUSES else "Exit"
                _report_reason(exc)
            raise
        except SystemExit as exc:
            if exc.code in (0, None):
                status = "ok"
            elif exc.code == 130:
                status = "interrupted"
            elif isinstance(exc, IntendedExit):
                status = exc.status
                _report_reason(exc)
            else:
                # Mirror the ``Exit`` branch above and name the class, or this
                # bucket records a failure with no error type at all. Commands
                # that raise ``SystemExit`` directly rather than via
                # ``ctx.exit()`` all land here, so leaving it unset loses the
                # only diagnostic the event carries. Prefer the chained cause
                # when there is one: a bare ``SystemExit(1)`` says nothing on
                # its own, whereas the exception that forced the exit does.
                # ``from None`` is honoured — a suppressed context is the
                # author saying it is not the explanation.
                cause = exc.__cause__
                if cause is None and not exc.__suppress_context__:
                    cause = exc.__context__
                # A task group's wrapper is not an explanation either: the exit
                # is the leaf that ended the run, and its siblings are recorded
                # below.
                if isinstance(cause, BaseExceptionGroup):
                    cause = None
                if cause is not None and _stdout_closed(cause):
                    # Rich's console catches a closed pipe itself: it points
                    # stdout at devnull and raises ``SystemExit(1)`` while
                    # handling the ``BrokenPipeError``. Same outcome as the
                    # closed-pipe branch below, so record it the same way.
                    telemetry.add_command_outcome(pipe_closed=True)
                else:
                    status = "error"
                    error_type = type(cause).__name__ if cause else "SystemExit"
                    _report_reason(exc)
                    _record_group_leaves(exc)
            raise
        except (KeyboardInterrupt, click.exceptions.Abort):
            # User cancelled (Ctrl-C / declined a prompt). Not a failure — long-
            # running commands (serve/watch/init) are routinely Ctrl-C'd, and
            # counting that as "error" made success rates uninterpretable.
            status = "interrupted"
            raise
        except click.UsageError as exc:
            # Bad/unknown option, missing or malformed argument: the user
            # mis-invoked the command (a typo, a wrong flag), not a product
            # failure. Kept out of the ``error`` bucket so the real crash rate
            # is readable — a UsageError subclasses ClickException, so this
            # branch must sit *before* the ClickException one below.
            status = "usage_error"
            error_type = type(exc).__name__  # class name only, never the message
            _report_reason(exc)
            from repowise.cli._usage_hints import add_usage_hint

            add_usage_hint(exc)
            raise
        except click.ClickException as exc:
            status = "error"
            error_type = type(exc).__name__  # class name only, never the message
            # Only the exception that actually ends the command reports its
            # reason. Recording at the raise site instead attributed a failure
            # to runs that caught it and went on to succeed.
            _record_group_leaves(exc)
            from repowise.core.damaged_index import damaged_index

            # A command may have put its own message around the damage.
            stop = _plain_stop(exc, ctx) if damaged_index(exc) else None
            _report_reason(stop or exc)
            if stop is not None:
                raise stop from exc
            raise
        except Exception as exc:
            if _stdout_closed(exc):
                # The reader went away (``repowise status | head``): the command
                # did its job. Python's documented fix: point stdout at devnull
                # so the flush at exit cannot raise again, then exit 1.
                telemetry.add_command_outcome(pipe_closed=True)
                with contextlib.suppress(OSError, ValueError):
                    os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
                raise SystemExit(1) from None
            status = "error"
            error_type = type(exc).__name__
            # A task-group crash raises one leaf and stamps the class names of
            # its siblings on it. `error_type` can only name the one, which
            # cannot say whether a crash-looping server has a single fault or
            # several. Read here rather than in the command, so every host of a
            # task group is covered and an interrupt - handled above, and not a
            # failure - never lands in the failure dimension.
            _record_group_leaves(exc)
            stop = _plain_stop(exc, ctx)
            if stop is not None:
                _report_reason(stop)
                raise stop from exc
            raise
        finally:
            # ``invoked_subcommand`` is only populated once ``super().invoke``
            # has parsed and dispatched, so it is read here, not before. It is
            # ``None`` for bare ``--help``/``--version`` (nothing to record).
            command = self._command_and_missing_module(ctx, pending, status)
            if command and command != "*":
                duration_ms = int((time.monotonic() - start) * 1000)
                subcommand, flags = self._subcommand_and_flags(ctx, command, tail)
                telemetry.record_command_run(
                    command=command,
                    subcommand=subcommand,
                    flags=flags,
                    status=status,
                    error_type=error_type,
                    duration_ms=duration_ms,
                    extra=telemetry.drain_command_outcome(),
                )

    def _command_and_missing_module(
        self, ctx: click.Context, pending: list[str], status: str
    ) -> str | None:
        """The command this run names, after stashing which module a failed import lacked.

        The module is a fixed label: the class alone cannot say what a partial
        install lacks. Only on a failed run, since one that handled an optional
        import and exited on purpose did not fail for lack of that module. Read
        while the exception is still propagating.
        """
        from repowise.cli.platform import telemetry

        command = ctx.invoked_subcommand
        if status != "error":
            return command
        missing = telemetry.missing_module_label(sys.exc_info()[1])
        if missing is not None:
            telemetry.add_command_outcome(missing_module=missing)
        if command is None:
            # A command whose own module failed to load is never dispatched,
            # so Click never names it. Only a registered name is taken.
            named = pending[0] if pending else None
            command = named if named in self.list_commands(ctx) else None
        return command

    def _subcommand_and_flags(
        self, ctx: click.Context, command: str, tail: list[str]
    ) -> tuple[str | None, list[str]]:
        """Extract a safe subcommand name and the option *names* of this run.

        Flags come from ``sys.argv`` reduced to bare option names by
        :func:`_option_name`, so no value (incl. attached short-option values
        like ``-p/path``) is ever recorded. The subcommand is taken from the
        unparsed tail and only returned when it matches a real registered
        subcommand of a group — so positional arguments (which may be file
        paths) are never logged.
        """
        subcommand: str | None = None
        declared = set(ctx.help_option_names) | {"--"} | _option_names(self)
        try:
            cmd = self.get_command(ctx, command)
            declared |= _option_names(cmd)
            if isinstance(cmd, click.MultiCommand):
                known = set(cmd.list_commands(ctx))
                for tok in tail:
                    if tok.startswith("-"):
                        continue
                    if tok in known:
                        subcommand = tok
                        declared |= _option_names(cmd.get_command(ctx, tok))
                    break
        except Exception:
            pass
        # Only names the commands declare: an option-shaped value (``--workload
        # --x``) or a timed command's own option is the user's text.
        names = (_option_name(tok) for tok in _own_args(sys.argv[1:]) if tok.startswith("-"))
        return subcommand, [name for name in names if name in declared]
