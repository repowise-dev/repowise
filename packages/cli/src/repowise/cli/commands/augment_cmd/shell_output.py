"""PostToolUse shell: shorten a command's output after it ran.

The rewrite hook wraps a command before it runs, so it must stay out wherever
the wrapped text could be judged differently from the one the agent wrote: in
auto mode that is every test, build and path outside the repo. This surface
never touches the command. It ran exactly as it was approved, and only the text
handed to the agent changes, so no permission rule is involved.

Filters, omission store and marker are ``repowise distill``'s own
(:func:`repowise.core.distill.engine.distill_output`); the capability probe,
wire payload and ledger write are :mod:`.replacement`'s.

Left alone:

* failed commands, which arrive as ``PostToolUseFailure``: that event has no
  field that replaces the output;
* output Claude Code already cut to a preview and a file path. The replacement
  would lose the path, and can be longer than the preview;
* anything that went through repowise already;
* commands where more than one part prints. A filter reads one command's
  output, and could drop what the other one said;
* ``cat`` of a source file: the rewrite hook lets a repeat of it through raw on
  purpose, and the agent asked for the file.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

from ._shared import MAX_OUTPUT_CHARS, HookResult, _find_repo_root
from .replacement import Offer, can_replace, offer

if TYPE_CHECKING:  # pragma: no cover
    from repowise.cli.agent_adapters import AgentAdapter

SAVINGS_SOURCE = "hook-shell"

#: Below this many characters the saving is not worth a Python start. The shell
#: entry gates on the same number (``claude_config._CAPTURE_GATE``), against the
#: whole payload, so it never holds back an output this module would take.
MIN_OUTPUT_CHARS = 4_000

#: Response fields that mean "not one finished command's plain text".
_LEAVE_ALONE = (
    "interrupted",
    "isImage",
    "backgroundTaskId",
    "persistedOutputPath",
    "timedOutAfterMs",
    "hiddenRunFailure",
)

#: ``repowise`` as the command itself, or ``repowise distill``/``expand`` anywhere
#: (behind ``env``, ``uv run``, a full path). A folder of that name does not match.
_REPOWISE_COMMAND_RE = re.compile(
    r"""(?:^|[;&|(\n])\s*["']?(?:[^\s"']*[\\/])?repowise(?:\.exe)?["']?(?:\s|$)"""
    r"""|\brepowise(?:\.exe)?["']?\s+(?:distill|expand)\b"""
)


def shorten_shell_output(
    tool_name: str,
    tool_input: dict,
    tool_response: object,
    cwd: str,
    session_id: str,
    adapter: AgentAdapter,
) -> HookResult:
    """The shortened result, or an empty one to leave the output as it is."""
    try:
        command = tool_input.get("command")
        if not isinstance(command, str) or not _is_candidate(tool_response, command):
            return HookResult()
        if not can_replace(adapter):
            return HookResult()
        family = _single_family(command, tool_name)
        repo_path = _find_repo_root(Path(cwd)) if family and cwd else None
        settings = _settings(repo_path, family) if repo_path is not None else None
        if settings is None:
            return HookResult()
        served, on_emitted = offer(
            repo_path,
            adapter,
            flag=None,
            source=SAVINGS_SOURCE,
            tool_name=tool_name,
            tool_response=tool_response,
            build=lambda: _build(tool_response["stdout"], command, cwd, *settings),
            session_id=session_id,
        )
    except Exception:
        return HookResult()
    if served is None:
        return HookResult()
    return HookResult(replacement=served.payload, on_emitted=on_emitted)


def _is_candidate(tool_response: object, command: str) -> bool:
    """Whether this is a finished command's own text, long enough and not ours."""
    if not isinstance(tool_response, dict) or any(tool_response.get(k) for k in _LEAVE_ALONE):
        return False
    stdout = tool_response.get("stdout")
    if not isinstance(stdout, str) or len(stdout) < MIN_OUTPUT_CHARS:
        return False
    return "[repowise#" not in stdout and not _REPOWISE_COMMAND_RE.search(command)


def _fills_host_window(stdout: str, cap: int) -> bool:
    """Whether *stdout* is as long as Claude Code reads back, so probably cut.

    A hook never sees past that window, and the payload may not name the file
    that holds the rest. ``BASH_MAX_OUTPUT_LENGTH`` can make the window smaller.
    """
    configured = os.environ.get("BASH_MAX_OUTPUT_LENGTH", "")
    return len(stdout) >= (min(int(configured), cap) if configured.isdecimal() else cap)


def _single_family(command: str, tool_name: str) -> str | None:
    """The distill family of *command* when only that one part of it prints.

    The rewrite hook's own table and shape rules, so both surfaces agree on
    which commands distill knows.
    """
    from repowise.cli import rewrite_hook

    powershell = tool_name == "PowerShell"
    shell = rewrite_hook.SHELL_POWERSHELL if powershell else rewrite_hook.SHELL_POSIX
    family = rewrite_hook.classify(command, shell)
    if family is None or family == "file_read":
        return None
    segments = rewrite_hook._approval_segments(command)
    if segments is None:
        return None
    printing = [words for words, piped in segments if words and not piped and words[0] != "cd"]
    if len(printing) != 1:
        return None
    if powershell and printing[0][0].lower() in rewrite_hook._PS_ALIAS_TOKENS:
        return None
    return family


def _settings(
    repo_path: Path, family: str
) -> tuple[tuple[str, ...], tuple[float, float]] | None:
    """``(disabled filters, store limits)``, or None when this repo has it off.

    On only where the hooks question was answered yes, which writes
    ``distill.commands.enabled: true``: a missing key is no answer, and nothing
    that replaces a tool result runs without one.
    """
    from repowise.cli import rewrite_hook
    from repowise.core.distill.config import omission_store_settings

    config_path = str(repo_path / ".repowise" / "config.yaml")
    distill = rewrite_hook._read_distill_block(config_path) or {}
    commands = distill.get("commands")
    if not isinstance(commands, dict) or commands.get("enabled") is None:
        return None
    enabled, _permission, families = rewrite_hook._read_commands_config(config_path)
    if not enabled or families.get(family) in rewrite_hook._OFF_VALUES:
        return None
    disabled = commands.get("disabled_filters") or ()
    if isinstance(disabled, str):
        disabled = (disabled,)
    return tuple(str(name) for name in disabled), omission_store_settings(distill)


def _build(
    stdout: str,
    command: str,
    cwd: str,
    disabled: tuple[str, ...],
    limits: tuple[float, float],
) -> Offer | None:
    from repowise.cli._helpers.paths import find_repowise_repo_root
    from repowise.core.distill.engine import HOST_OUTPUT_CAP_CHARS, distill_output
    from repowise.core.distill.store import OmissionStore, default_store_path

    if _fills_host_window(stdout, HOST_OUTPUT_CAP_CHARS):
        return None

    # Where `repowise expand` run from *cwd* looks, which in a worktree that
    # borrows its main checkout's index is not that checkout's store.
    store_root = find_repowise_repo_root(Path(cwd)) or Path.home()
    ttl_days, max_mb = limits
    store = OmissionStore(default_store_path(store_root), ttl_days=ttl_days, max_mb=max_mb)
    try:
        result = distill_output(
            stdout,
            command=command,
            source=SAVINGS_SOURCE,
            store=store,
            disabled_filters=disabled,
            record=False,
        )
    finally:
        store.close()
    if not result.distilled or len(result.text) > MAX_OUTPUT_CHARS:
        return None
    return Offer(
        key=command,
        text=result.text,
        raw_tokens=result.raw_tokens,
        new_tokens=result.distilled_tokens,
        category="output_shortened",
        filter_name=result.filter_name or "",
        omission_ref=result.ref,
    )
