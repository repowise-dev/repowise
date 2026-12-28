"""Filter selection — pure functions mapping (command, output) to a filter.

Command matching wins over content sniffing: when the caller knows what ran,
trust it. Content sniffing is the fallback for surfaces that only see bytes.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from repowise.core.distill.filters.base import OutputFilter
from repowise.core.distill.registry import filter_registry

# Wrapper prefixes that mask the real command. Stripped repeatedly so
# "uv run python -m pytest" normalizes down to "pytest ...".
_WRAPPER_RE = re.compile(
    r"^(?:"
    r"uv run|uvx|npx|pnpm exec|pnpm dlx|yarn dlx|poetry run|pipenv run|hatch run|"
    r"python3? -m|py -m|"
    r"cmd(?:\.exe)? /c"
    r")\s+",
    re.IGNORECASE,
)

# Leading POSIX-style env assignments: FOO=bar BAZ=1 cmd ...
_ENV_ASSIGN_RE = re.compile(r"^\w+=\S+\s+")

# A command that is one whole quoted string — the typical remainder after
# stripping a ``cmd /c "dir /s /b ..."`` wrapper.
_WHOLE_QUOTED_RE = re.compile(r'^"([^"]*)"$')

# A unified diff's file header and a hunk header, anywhere in an output.
_DIFF_HEADER_RE = re.compile(r'^diff --git "?a/', re.MULTILINE)
_HUNK_HEADER_RE = re.compile(r"^@@ -\d", re.MULTILINE)
#: Filters whose rendering would drop a diff printed by a later command in a
#: chain. Others (a file read, test or search output) keep their own filter
#: even when the text contains a diff.
_DIFF_BLIND_FILTERS = frozenset({"git_log", "git_status", "git_diff_stat"})

# Path prefix on the executable: .venv\Scripts\pytest.exe → pytest
_EXE_PATH_RE = re.compile(r'^(?:"[^"]*[\\/]|\S*[\\/])(?P<exe>[\w.-]+?)(?:\.exe)?(?:")?(?=\s|$)')


def normalize_command(command: str) -> str:
    """Lowercased command with wrappers, env assignments, and exe paths stripped."""
    cmd = command.strip()
    for _ in range(4):
        previous = cmd
        cmd = _ENV_ASSIGN_RE.sub("", cmd)
        # Strip the exe path *inside* the loop and before the wrapper table:
        # a wrapper invoked by path (".venv/Scripts/python.exe -m pytest")
        # only looks like a wrapper once the path is gone. Running this once
        # at the end left "python -m pytest", which no family matches and
        # which the hook's ignore-list then bails on outright.
        cmd = _EXE_PATH_RE.sub(lambda m: m.group("exe"), cmd)
        cmd = _WRAPPER_RE.sub("", cmd)
        quoted = _WHOLE_QUOTED_RE.match(cmd)
        if quoted:
            cmd = quoted.group(1).strip()
        if cmd == previous:
            break
    return cmd.lower()


def select_filter(
    command: str = "",
    output: str = "",
    *,
    disabled: Iterable[str] = (),
) -> OutputFilter | None:
    """Pick the filter for *command*/*output*, or None when nothing applies."""
    disabled_set = set(disabled)
    candidates = [f for f in filter_registry.filters() if f.name not in disabled_set]
    chosen = _by_command(command, candidates) or _by_content(output, candidates)
    # A chain can print a diff after another command's output (`git log --stat
    # && git diff`). The first command's filter would drop the hunks, so a
    # diff anywhere in the output goes to the diff renderer, which keeps the
    # other lines as they are.
    if (
        (chosen is None or chosen.name in _DIFF_BLIND_FILTERS)
        and _DIFF_HEADER_RE.search(output)
        and _HUNK_HEADER_RE.search(output)
    ):
        return next((f for f in candidates if f.name == "git_diff"), chosen)
    return chosen


# A leading ``cd <dir> &&`` (or ``;``, or cmd.exe's ``&``): the shape agents use
# to run a command somewhere else. The matchers anchor at the start of the
# command, so the segment after it is the one to match. cmd.exe's
# ``cd /d <dir>`` (change drive too) is the same shape with a switch, and its
# cd takes an unquoted path with spaces up to the separator.
_CD_PREFIX_RE = re.compile(
    r"""^cd\s+(?:/d\s+)?(?:"[^"]*"|'[^']*'|[^\s;&|][^;&|]*?)\s*(?:&&?|;)\s*"""
)


# Text whose separators do not separate: quoted strings, `find ... \;`, a line
# continuation. A Windows path may end in `\"`, so there both readings of the
# quote are tried. A comment only loses its quotes, which need not be balanced.
_COMMENT = r"(?<!\S)#[^\n]*"
_ESCAPED = r"(?<=\s)\\;|\\(?:\r?\n|['\"])"
_INERT_RES = tuple(
    re.compile(rf"(?P<comment>{_COMMENT})|'[^']*'|{double_quoted}|{_ESCAPED}")
    for double_quoted in (r'"(?:\\[\s\S]|[^"\\])*"', r'"[^"]*"')
)
# A lone `&` backgrounds a command (in cmd.exe it runs the next one); `2>&1`,
# `&>` and `|&` are redirections.
_SEPARATOR_RE = re.compile(r"&&|\|\||;|\n|(?<![<>|&])&(?![>&])")
# Commands that print nothing of their own. Bare `export` and `set` list
# variables, and `cd -` names the folder.
_SILENT_RE = re.compile(
    r"^(?:cd(?=\s|$)(?!\s+-$)|(?:unset|sleep|true|false|exit|:)(?=\s|$)"
    r"|(?:export|set)\s+(?!-p\b)\S|\w+=\S*$"
    r"|(?:source|\.)\s+\S*activate\S*$)"
)
# A command line handed to another shell: its separators sit inside quotes.
_NESTED_SHELL_RE = re.compile(
    r"\b\w*sh(?:\.exe)?\"?\s+-|\bcmd(?:\.exe)?\"?\s+/[ck]\b"
    r"|\b(?:powershell|pwsh|ssh|wsl|eval)\b",
    re.IGNORECASE,
)


def runs_several_commands(command: str) -> bool:
    """True when more than one part of *command* may have printed the output.

    Errs towards True (a loop, a here-document): the cost is a longer output,
    where a wrong False can hide what the other command printed.
    """
    text = command.strip()
    if _NESTED_SHELL_RE.search(text):
        return _printing_parts(re.sub("[\"']", " ", text)) > 1
    text = text.replace('^"', '"')  # how a quote is rendered for cmd.exe
    return any(_printing_parts(inert.sub(_blank, text)) > 1 for inert in _INERT_RES)


def _blank(match: re.Match[str]) -> str:
    comment = match.group("comment")
    return re.sub("[\"']", "", comment) if comment else "_"


def _printing_parts(text: str) -> int:
    parts = (part.strip(" \t\r(){}") for part in _SEPARATOR_RE.split(text))
    return sum(1 for part in parts if part and not _SILENT_RE.match(part))


def _by_command(command: str, candidates: list[OutputFilter]) -> OutputFilter | None:
    normalized = normalize_command(command) if command else ""
    while normalized:
        for f in candidates:
            if f.matches_command(normalized):
                return f
        stripped = _CD_PREFIX_RE.sub("", normalized, count=1)
        if stripped == normalized:
            break
        normalized = normalize_command(stripped)
    return None


def _by_content(output: str, candidates: list[OutputFilter]) -> OutputFilter | None:
    if output:
        for f in candidates:
            if f.matches_content(output):
                return f
    return None
