"""The string literals of a Rust file, and the lines that use the text of each.

Rust's literals need their own scan: a quoted string may span lines, ``r#"..."#`` holds
quotes, and a ``'`` opens a character or a lifetime. The argument of a macro such as
``sqlx::query!`` is a literal like any other.
"""

from __future__ import annotations

import bisect
import re
from collections import Counter
from collections.abc import Iterator

from repowise.core.rust_test_code import rust_test_line_ranges

# Read in one pass, as a comment, a string and a character can each hold what opens another.
_TOKEN_RE = re.compile(
    r"//[^\n]*"
    r"|(?P<comment>/\*)"
    r'|\b[bc]?r(?P<hashes>#*)"(?P<raw>.*?)(?:"(?P=hashes)|\Z)'
    r'|"(?P<string>[^"\\]*(?:\\.[^"\\]*)*)(?:"|\\?\Z)'
    r"|'(?:\\.[^'\n]*|[^\\'\n])'",
    re.DOTALL,
)
# A backslash at the end of a line drops the line break and the indent after it.
_ESCAPE_RE = re.compile(r"\\(?:\r?\n\s*|(.))", re.DOTALL)
_ESCAPES = {"n": "\n", "r": "\r", "t": "\t"}
# SQLite's ``?1``, which the SQL parser does not read. It reads ``?``.
_NUMBERED_RE = re.compile(r"\?\d+")
_NOT_NEWLINE_RE = re.compile(r"[^\n]")
#: ``const NAME: &str =``, or ``= indoc!(``. A bracket ends the search, for ``fn f<const N: usize>(..) {``.
_CONSTANT_RE = re.compile(
    r"\b(?:const|static)\s+([A-Za-z_]\w*)\s*:[^=;{(]{0,200}=(?:\s*[\w:]+!\s*[({\[])?"
)
_NAME_RE = re.compile(r"[A-Za-z_]\w*")
#: ``{NAME}`` or ``{NAME:?}`` in the text of a ``format!``.
_CAPTURE_RE = re.compile(r"(?<!\{)\{([A-Za-z_]\w*)\s*[:}]")
_BLANK_RE = re.compile(r"\s*")


def _unescaped(text: str) -> str:
    return _ESCAPE_RE.sub(lambda m: _ESCAPES.get(m[1], m[1] or ""), text)


def _tokens(content: str) -> Iterator[tuple[re.Match[str], int]]:
    """Each comment, string and character of *content*, with the offset after it."""
    from repowise.core.analysis.security.masking import _block_comment_end

    pos = 0
    while m := _TOKEN_RE.search(content, pos):
        # A block comment holds others, so its end is no pattern.
        pos = _block_comment_end(content, m.end(), True) if m["comment"] else m.end()
        yield m, pos


def rust_literals(content: str) -> Iterator[tuple[str, int]]:
    """``(text, offset)`` of each string literal in Rust *content*, for the SQL reader."""
    for m, _ in _tokens(content):
        raw, string = m.group("raw", "string")
        if raw is not None:
            yield _NUMBERED_RE.sub("?", raw), m.start()
        elif string is not None:
            yield _NUMBERED_RE.sub("?", _unescaped(string)), m.start()


def _blanked(content: str) -> tuple[str, list[tuple[int, int]]]:
    """*content* with comments, strings and characters blanked, and where its strings are."""
    out, copied = [], 0
    strings: list[tuple[int, int]] = []
    for m, end in _tokens(content):
        out += content[copied : m.start()], _NOT_NEWLINE_RE.sub(" ", content[m.start() : end])
        copied = end
        if m["raw"] is not None or m["string"] is not None:
            strings.append((m.start(), end))
    return "".join(out) + content[copied:], strings


def _constant_reads(content: str) -> dict[int, list[int]]:
    """The offset of each literal that is the value of a constant: where that is read."""
    code, strings = _blanked(content)
    constants = list(_CONSTANT_RE.finditer(code))
    declared = Counter(m[1] for m in constants)
    reads: dict[str, list[int]] = {name: [] for name, n in declared.items() if n == 1}
    if not reads:
        return {}
    declarations = {m.start(1) for m in constants}
    names = [m for m in _NAME_RE.finditer(code) if m.start() not in declarations]
    captured = (m for start, end in strings for m in _CAPTURE_RE.finditer(content, start, end))
    for name, at in [(m[0], m.start()) for m in names] + [(m[1], m.start()) for m in captured]:
        if name in reads:
            reads[name].append(at)
    values: dict[int, list[int]] = {}
    for m in constants:
        nearest = bisect.bisect_left(strings, (m.end(), 0))
        # Its literal is blank in *code*, with any comment before it.
        blank = _BLANK_RE.match(code, m.end())
        if m[1] in reads and nearest < len(strings) and blank and strings[nearest][0] < blank.end():
            values[strings[nearest][0]] = reads[m[1]]
    return values


class RustUses:
    """The lines outside test code that use the literals of one Rust file.

    A literal is used where it is written. The literal of a constant is used where this
    file reads the constant, as a constant at the top of a file is in no function. One that no
    production code of this file reads is used where it is written: rustc warns of an
    unused constant, so another file reads it. Limit: so is a constant whose name the
    file declares twice.
    """

    def __init__(self, content: str) -> None:
        self._breaks = [m.start() for m in re.finditer("\n", content)]
        self._tests = rust_test_line_ranges(content)
        self._reads = _constant_reads(content)

    def lines(self, start: int) -> list[int]:
        """The lines that use the literal at offset *start*."""
        return self._outside_tests(self._reads.get(start, [])) or self._outside_tests([start])

    def _outside_tests(self, offsets: list[int]) -> list[int]:
        lines = {bisect.bisect_left(self._breaks, at) + 1 for at in offsets}
        return sorted(line for line in lines if not self._in_test(line))

    def _in_test(self, line: int) -> bool:
        before = bisect.bisect_right(self._tests, line, key=lambda test: test[0])
        return before > 0 and line <= self._tests[before - 1][1]
