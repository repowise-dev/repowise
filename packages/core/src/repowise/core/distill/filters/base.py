"""Output-filter base class and shared line-classification helpers.

Filters are pure: they receive raw command output and return a compact
rendering. They never touch the omission store or markers — the engine in
``repowise.core.distill`` owns persistence, marker rendering, savings
accounting, and the fallback-to-raw guarantee.

A filter also says which lines are its command's own (:meth:`OutputFilter.own_runs`);
the engine prints every other line as it is.

The cardinal invariant for every filter: **no error line is ever dropped.**
``is_error_line`` is deliberately greedy — keeping a few extra lines is
cheap, losing the one line that explains a failure is not.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Iterable, Iterator
from typing import ClassVar

# Colours and cursor moves (CSI), and hyperlinks and titles (OSC).
_ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")

# Lines that must survive every filter. Greedy on purpose.
ERROR_LINE_RE = re.compile(
    r"(?i)("
    r"\b(error|errors|failed|failure|failures|fatal|panic|panicked|exception|"
    r"traceback|assert|assertion|assertionerror|denied|refused|unreachable|"
    r"undefined reference|unresolved external|multiple definition|"
    r"no such file|no space left|command not found|cannot|could not|unable to)\b"
    r"|error\[E\d+\]"
    r"|--- FAIL"
    r"|\bFAIL\b"
    r"|(?-i:\w(?:Error|Exception)s?\b)"  # KeyError, java.lang.NullPointerException
    r"|^(?-i:E|>) {3}"  # pytest: the raised error, and the source line it came from
    r"|^\s*[✗✕×✘]"  # jest/vitest failed-test glyphs
    r")"
)


# Where a failure happened: `path.ext:12:`, `path.ext(12,5)`, vitest's `❯`, rustc's
# `--> path:12:5`, a Python frame outside installed packages, terraform's
# `on main.tf line 12`, kotlinc's `e: file:///path.kt:12:5`.
_LOCATION_RE = re.compile(
    r"^\s*(?:(?:❯ )?\S+\.\w{1,6}[(:]\d+(?:[,:)]|\s*$)|--> \S|on \S+ line \d|e: \S+\.kts?[:(]"
    r"|File \"(?![^\"]*(?:site|dist)-packages)[^\"]*\", line \d)"
)


def strip_ansi(text: str) -> str:
    """*text* without terminal escape sequences."""
    return _ANSI_RE.sub("", text) if "\x1b" in text else text


def is_error_line(line: str) -> bool:
    """True when *line* carries failure information and must never be dropped."""
    return bool(ERROR_LINE_RE.search(line))


def is_failure_line(line: str) -> bool:
    """True when *line* says what failed or where.

    Only for text already known to be about a failure: linters print a location
    on every finding, so there it would keep everything.
    """
    return is_error_line(line) or bool(_LOCATION_RE.match(line))


# A line that explains the one above it: indented detail, or the source line
# numbered in a compiler's gutter (`12 | let x = 1;`).
_DETAIL_RE = re.compile(r"^(?:\s+\S|\d+\s+\|)")
_WARNING_RE = re.compile(r"(?i)\bwarn(ing)?\b")
_MAX_DETAIL = 20


def explains_failure(lines: Iterable[str]) -> Iterator[bool]:
    """Whether each line is detail right under a failure line, up to a cap.

    Only an unindented line starts a count: a traceback names an error or a
    location on every other line of its own detail.
    """
    left = 0
    for line in lines:
        detail = left > 0 and bool(_DETAIL_RE.match(line))
        yield detail
        if detail:
            left -= 1
        else:
            starts = not line[:1].isspace() and (
                is_error_line(line)
                or (_LOCATION_RE.match(line) and not _WARNING_RE.search(line))
            )
            left = _MAX_DETAIL if starts else 0


def may_be_cut(command: str) -> bool:
    """Whether a pipe (`| head`) may have cut a part of *command* short.

    A report cut in the middle has no end a filter could look for, so in a
    chain the next command's lines would read as the rest of it.
    """
    return "|" in command.replace("||", "")


def spans(owned: Iterable[bool]) -> list[tuple[int, int]]:
    """The half-open ranges of consecutive true values in *owned*."""
    out: list[tuple[int, int]] = []
    start = end = 0
    for end, flag in enumerate(owned, 1):
        if not flag:
            if end - 1 > start:
                out.append((start, end - 1))
            start = end
    if end > start:
        out.append((start, end))
    return out


def cap_block(lines: list[str], head: int, tail: int) -> list[str]:
    """Cap *lines* to roughly *head* + *tail*, never dropping failure lines.

    Middle lines that say what failed or where stay between the anchors, and an
    inline ellipsis notes how many lines were elided. Returns the input
    unchanged when it already fits.
    """
    if len(lines) <= head + tail:
        return list(lines)
    middle = lines[head : len(lines) - tail]
    kept_middle = [ln for ln in middle if is_failure_line(ln)]
    elided = len(middle) - len(kept_middle)
    capped = lines[:head]
    capped.extend(kept_middle)
    if elided > 0:
        capped.append(f"  ... ({elided} lines elided) ...")
    capped.extend(lines[len(lines) - tail :])
    return capped


class OutputFilter(ABC):
    """One self-contained compaction strategy for a family of command output."""

    #: Registry name; also used as the savings-ledger / store source label.
    name: ClassVar[str]
    #: Lower runs first when several filters match (content sniffing order).
    priority: ClassVar[int] = 100
    #: Outputs shorter than this many lines are never worth distilling.
    min_lines: ClassVar[int] = 8

    def matches_command(self, command: str) -> bool:
        """True when *command* (normalized, lowercase) is in this family."""
        return False

    def matches_content(self, output: str) -> bool:
        """Content sniff for when the command string is absent or ambiguous."""
        return False

    def own_runs(self, lines: list[str], *, command: str, alone: bool) -> list[tuple[int, int]]:
        """The half-open line ranges that are certainly this command's output.

        The engine renders each range and prints the lines between them as they
        are. *alone* is False when *command* ran other commands too: a filter
        that cannot tell their lines from its own claims nothing then, and the
        output stays raw.
        """
        return [(0, len(lines))] if alone else []

    @abstractmethod
    def distill(self, output: str, *, command: str = "", exit_code: int = 0) -> str:
        """Return the compact rendering of *output*.

        May raise on unrecognized input — the engine falls back to raw.
        Must preserve every line for which :func:`is_error_line` is true.
        """
