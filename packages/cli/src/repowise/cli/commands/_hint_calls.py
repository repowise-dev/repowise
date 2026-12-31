"""An MCP tool call quoted in a hint, as the command to type instead.

The tools end a message with the next call to make, such as
``get_context(targets=["a.py"], include=["skeleton"])``. Here that becomes
``repowise context a.py --include skeleton``. The names alone are
``_tool_adapters.as_cli_prose``'s part.
"""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Iterator
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class CallForm:
    """How one tool's arguments are spelled on its command."""

    #: What the command takes without a flag; the first is also the tool's
    #: first argument, which a call may leave unnamed.
    positional: tuple[str, ...]
    #: The rest that the command can say. A list repeats its flag.
    flags: dict[str, str] = field(default_factory=dict)
    #: ``{argument: (the value that needs saying, its flag)}``.
    switches: dict[str, tuple[str, str]] = field(default_factory=dict)


#: An argument that is not here has no option on the command, so it is left out.
CALL_FORMS = {
    "get_answer": CallForm(("question",), {"scope": "--scope", "repo": "--repo"}),
    "get_context": CallForm(
        ("targets",),
        {"include": "--include", "symptom": "--symptom", "repo": "--repo"},
        {"compact": ("False", "--no-compact")},
    ),
    "get_symbol": CallForm(
        ("symbol_id", "id"),
        {"context_lines": "--context-lines", "query": "--query", "repo": "--repo"},
    ),
    "get_why": CallForm(("query",), {"targets": "--target", "repo": "--repo"}),
    "search_codebase": CallForm(
        ("query",),
        {"mode": "--mode", "limit": "--limit", "repo": "--repo"},
        {"repo": ("all", "--all")},
    ),
}

_TOKEN = re.compile(
    r"""\s*(?:(?P<text>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')"""
    r"""|(?P<word>\.\.\.|[\w.-]+)|(?P<mark>[(),=\[\]]))""",
    re.DOTALL,
)
#: Only what a Python literal escapes to hold itself: a hint may also carry a
#: regex as written, whose ``\b`` is no backspace.
_ESCAPED = re.compile(r"""\\([\\"'])""")
#: Read as one word by a POSIX shell, PowerShell and cmd alike.
_PLAIN_WORD = re.compile(r"[\w./:=+-]+")
#: Not literal inside double quotes in a POSIX shell.
_NEEDS_SINGLE_QUOTES = re.compile(r'["$`!]|\\\\|\\$')
#: The same for PowerShell.
_NEEDS_POWERSHELL_QUOTES = re.compile(r'["$`]')
_ON_WINDOWS = os.name == "nt"


class _UnreadableCallError(Exception):
    """The text after a tool name is not a call this module can read."""


def command_for_call(tool: str, command: str, text: str, at: int) -> tuple[str, int] | None:
    """The command for the call whose ``(`` is at ``text[at]``, and where the call ends.

    ``None`` when no call starts there, or its arguments cannot be read.
    """
    form = CALL_FORMS.get(tool)
    if form is None or not text.startswith("(", at):
        return None
    try:
        arguments, end = _arguments(text, at + 1)
    except _UnreadableCallError:
        return None
    if sum(name is None for name, _ in arguments) > 1:
        return None
    positional, options = [], []
    for name, values in arguments:
        name = name or form.positional[0]
        said, flag = form.switches.get(name, (None, ""))
        if name in form.positional:
            positional += values
        elif values == [said]:
            options.append(flag)
        elif name == "repo" and values == ["all"]:
            continue  # only ``search`` reads every repo at once
        elif name in form.flags:
            options += [part for value in values for part in (form.flags[name], value)]
    return " ".join([command, *map(_shell_word, positional), *map(_shell_word, options)]), end


def _arguments(text: str, at: int) -> tuple[list[tuple[str | None, list[str]]], int]:
    """``[(name or None, values)]`` up to the closing ``)``, and where that ends."""
    tokens = _tokens(text, at)
    found: list[tuple[str | None, list[str]]] = []
    kind, value, end = next(tokens)
    while value != ")" or kind != "mark":
        name = None
        after = next(tokens)
        if kind == "word" and after[:2] == ("mark", "="):
            name = value
            kind, value, end = next(tokens)
            after = next(tokens)
        if (kind, value) == ("mark", "["):
            values = []
            while after[:2] != ("mark", "]"):
                values.append(_scalar(*after[:2]))
                after = next(tokens)
                if after[:2] == ("mark", ","):
                    after = next(tokens)
            after = next(tokens)
        else:
            values = [_scalar(kind, value)] if value != "None" else []
        found.append((name, values))
        if after[:2] == ("mark", ","):
            after = next(tokens)
        elif after[:2] != ("mark", ")"):
            raise _UnreadableCallError
        kind, value, end = after
    return found, end


def _tokens(text: str, at: int) -> Iterator[tuple[str, str, int]]:
    while match := _TOKEN.match(text, at):
        at = match.end()
        kind = match.lastgroup or ""
        yield kind, match[kind], at
    raise _UnreadableCallError


def _scalar(kind: str, value: str) -> str:
    if kind == "text":
        return _ESCAPED.sub(r"\1", value[1:-1])
    if kind != "word":
        raise _UnreadableCallError
    if value.isidentifier() and value not in ("True", "False", "None"):
        return f"<{value}>"  # ``targets=[file]``: a name for the reader to fill in
    return value


def _shell_word(value: str) -> str:
    if _PLAIN_WORD.fullmatch(value):
        return value
    if _ON_WINDOWS:
        return _windows_word(value)
    return shlex.quote(value) if _NEEDS_SINGLE_QUOTES.search(value) else f'"{value}"'


def _windows_word(value: str) -> str:
    """*value* in double quotes, which cmd and PowerShell both read; cmd has no others.

    No spelling of ``$``, a backtick or ``"`` is literal in both, so a value with
    one of those takes PowerShell's own quotes: it is the default shell there.
    """
    if _NEEDS_POWERSHELL_QUOTES.search(value):
        return "'" + value.replace("'", "''") + "'"
    # The program would read a ``\"`` at the end as a quote in the value.
    return '"' + re.sub(r"(\\+)$", r"\1\1", value) + '"'
