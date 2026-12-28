"""Keep one definition of a C++ name written once per ``#if`` arm.

Platform and build-option code writes the same function in each arm::

    #ifdef VIRTUAL_FILTER
    bool Filter::pass(int ref) const { .. }
    #else
    inline bool Filter::pass(int ref) const { .. }
    #endif

Both arms balance their braces, so tree-sitter reads both as live code and the
file defines the name twice. A compiler sees one arm. The parser does the same
here: the twin in the first live arm (the first not inside an ``#if 0``)
keeps the name, and each twin in another arm of the same group, declaration
or definition, is dropped with everything nested in it, so the graph holds no
node, call or edge from an arm that is not the one read. A name defined in one arm only is untouched, and so
are types: an alias in one arm and a fallback class in the other
(``using weekday = std::chrono::weekday;`` / ``class weekday {..}``) both stay,
since receiver typing reads the class when the alias names nothing in the repo.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING

from ..models import CallSite, Symbol
from .preproc_arms import (
    _ARM_SWITCH_RE,
    _DEAD_ARM_RE,
    _NOT_NEWLINE_RE,
    _TOKEN_RE,
    _Arm,
    _Group,
    _GroupScan,
)

if TYPE_CHECKING:
    from ..cpp_active_arms import ArmChooser, MacroFacts

_CALLABLE_KINDS = frozenset({"function", "method"})
#: Each ``#define`` of a source text, by the macro it names.
_MACRO_DEFINITION = re.compile(r"^[ \t]*#[ \t]*define[ \t]+([A-Za-z_]\w*)", re.MULTILINE)
# What hides C code: a comment, or a string, which hides a comment's marks.
_HIDDEN_TEXT = re.compile(r'//[^\n]*|/\*.*?(?:\*/|\Z)|"(?:\\.|[^"\\\n])*"', re.DOTALL)
_LIBRARY_INCLUDE = re.compile(r"^[ \t]*#[ \t]*include[ \t]*<", re.MULTILINE)
_DEFINE_LINE = re.compile(rb"[ \t]*#[ \t]*define\b")
_UNSET_GUARD = re.compile(rb"\s*#[ \t]*if(?:ndef[ \t]+|[ \t]*![ \t]*defined[ \t]*\(?[ \t]*)(\w+)")
_WORD = re.compile(r"[A-Za-z_]\w*")
_HEAD_COMMENT = re.compile(rb"/\*.*?\*/|//[^\n]*")


class _RecordingScan(_GroupScan):
    """The group scan, keeping every settled group."""

    def __init__(self, source: bytes) -> None:
        super().__init__(source)
        self.groups: list[_Group] = []

    def _settle(self, group: _Group) -> None:
        self.groups.append(group)
        super()._settle(group)


def _groups(source: bytes) -> list[_Group]:
    if not _ARM_SWITCH_RE.search(source):
        return []
    scan = _RecordingScan(source)
    for match in _TOKEN_RE.finditer(source):
        scan.token(match)
    return scan.groups


def compiled_text(source: bytes) -> bytes:
    """*source* with its directives, comments, strings and ``#if 0`` arms blanked, at the same offsets."""
    scan = _RecordingScan(source)
    hidden = []
    for match in _TOKEN_RE.finditer(source):
        scan.token(match)
        if match["brace"] is None:
            hidden.append(match.span())
    hidden += [(a.body_start, a.body_end) for g in scan.groups for a in g.arms if _is_dead(a.head)]
    out = bytearray(source)
    for start, end in hidden:
        out[start:end] = _NOT_NEWLINE_RE.sub(b" ", source[start:end])
    return bytes(out)


def macro_definitions(text: str) -> list[str]:
    """The macro each ``#define`` of *text* names, those inside a comment left out."""
    found = list(_MACRO_DEFINITION.finditer(text))
    # Most files leave no ``/*`` open ahead of a ``#define`` and need no scan for comments.
    opened = closed = at = 0
    for m in found:
        opened = max(opened, text.rfind("/*", at, m.start()))
        closed = max(closed, text.rfind("*/", at, m.start()))
        if opened > closed:
            break
        at = m.start()
    else:
        return [m.group(1) for m in found]
    comments = [m.span() for m in _HIDDEN_TEXT.finditer(text) if m.group().startswith("/*")]
    starts = [start for start, _end in comments]
    return [
        m.group(1)
        for m in found
        if not (n := bisect_right(starts, m.start())) or comments[n - 1][1] <= m.start()
    ]


def macro_calls_itself(lines: list[str], symbol: Symbol) -> bool:
    """Is *symbol*, declared in *lines*, a function macro whose replacement calls its own name?"""
    written = lines[symbol.start_line - 1 : symbol.end_line]
    if not written or not written[0].lstrip().startswith("#"):
        return False
    last = next((i for i, line in enumerate(written) if not line.endswith("\\")), len(written))
    _head, _, body = "\n".join(written[: last + 1]).partition(")")
    code = _HIDDEN_TEXT.sub(" ", body)
    return re.search(rf"(?<![\w.>:]){re.escape(symbol.name)}\s*\(", code) is not None


def macros_an_include_replaces(text: str) -> frozenset[str]:
    """The macros of *text* that another arm of their ``#if`` leaves to a library's header.

    ``#include <pthread.h>`` in one arm and ``#define pthread_mutex_lock(m)`` in
    the other: a build of the first arm calls the library, not the macro.
    """
    if not _LIBRARY_INCLUDE.search(text):
        return frozenset()
    source = text.encode()
    found: set[str] = set()
    for group in _groups(source):
        if len(group.arms) < 2:
            continue
        bodies = [
            source[arm.body_start : arm.body_end].decode()
            for arm in group.arms
            if not _is_dead(arm.head)
        ]
        for i, body in enumerate(bodies):
            if _LIBRARY_INCLUDE.search(body):
                written = set(_WORD.findall(body))
                for other in bodies[:i] + bodies[i + 1 :]:
                    found.update(set(macro_definitions(other)) - written)
    return frozenset(found)


def defined_under_condition(source: bytes, line: int, name: str) -> bool:
    """Is the ``#define`` of *name* on *line* one only some builds read?

    An include guard is no condition, nor is ``#ifndef name``, the default a
    file gives a macro nobody defined before it.
    """
    scan = _RecordingScan(source)
    for match in _TOKEN_RE.finditer(source):
        scan.token(match)
    at = len(b"".join(source.splitlines(keepends=True)[: line - 1]))
    for group in scan.groups:
        arm = _arm_of(group, at)
        if arm is None:
            continue
        unset = _UNSET_GUARD.match(group.arms[arm].head)
        if unset is None:
            return True
        guard = unset.group(1)
        own = re.compile(rb"\s*#[ \t]*define[ \t]+" + guard + rb"\b")
        if guard != name.encode() and own.match(source, group.arms[arm].body_start) is None:
            return True
    return False


def inactive_arm_twins(
    symbols: Iterable[Symbol], source: bytes, build_arm: _BuildArm | None = None
) -> list[Symbol]:
    """The symbols to drop: each twin of a name outside the arm kept, and what nests inside one.

    Ids are compared before any discriminator is added, so twins whose
    parameters differ by arm still count as one name. The first live arm is
    kept, unless *build_arm* names the one a macro's build compiles.
    """
    symbols = list(symbols)
    callables = Counter(s.id for s in symbols if s.kind in _CALLABLE_KINDS)
    if not any(n > 1 for n in callables.values()):
        return []
    every = _groups(source)
    if not any(len(g.arms) > 1 for g in every):
        return []
    line_starts = [0] + [m.end() for m in re.finditer(rb"\n", source)]
    offsets = [line_starts[min(s.start_line, len(line_starts)) - 1] for s in symbols]
    dead_arms = [a for g in every for a in g.arms if _is_dead(a.head)]
    dropped: set[int] = set()
    for group in every:
        if len(group.arms) > 1:
            dropped |= _later_twins(group, symbols, offsets, dead_arms, build_arm)
    spans = [(symbols[i].start_line, symbols[i].end_line) for i in dropped]
    return [
        s
        for i, s in enumerate(symbols)
        if i in dropped or any(lo < s.start_line and s.end_line < hi for lo, hi in spans)
    ]


def _later_twins(
    group: _Group,
    symbols: list[Symbol],
    offsets: list[int],
    dead_arms: list[_Arm],
    build_arm: _BuildArm | None = None,
) -> set[int]:
    """The positions of the callables of *group* whose twin sits in the arm that is kept."""
    by_id: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for index, offset in enumerate(offsets):
        arm = _arm_of(group, offset) if symbols[index].kind in _CALLABLE_KINDS else None
        if arm is not None:
            by_id[symbols[index].id].append((arm, index))
    dropped: set[int] = set()
    for found in by_id.values():
        if len({arm for arm, _ in found}) < 2:
            continue
        found.sort()
        choice = build_arm.pick([symbols[i] for _arm, i in found]) if build_arm else None
        if choice is not None:
            keep = found[choice][0]
        else:
            live = [arm for arm, i in found if not _inside_any(offsets[i], dead_arms)]
            keep = min(live or [arm for arm, _ in found])
        dropped.update(index for arm, index in found if arm != keep)
    return dropped


def _is_dead(head: bytes) -> bool:
    """Is the arm opened by *head* ``#if 0`` / ``#elif 0``, a trailing comment allowed?"""
    return _DEAD_ARM_RE.match(_HEAD_COMMENT.sub(b"", head).rstrip()) is not None


def _inside_any(offset: int, arms: list[_Arm]) -> bool:
    return any(arm.body_start <= offset < arm.body_end for arm in arms)


def _arm_of(group: _Group, offset: int) -> int | None:
    """The index of the arm of *group* whose body holds *offset*, or None."""
    starts = [arm.body_start for arm in group.arms]
    index = bisect_right(starts, offset) - 1
    if index < 0 or offset >= group.arms[index].body_end:
        return None
    return index


class _BuildArm:
    """Names the ``#define`` twin a build compiles, reading the facts only when asked."""

    def __init__(self, original: bytes, facts_for: Callable[[], MacroFacts | None]) -> None:
        self._lines: list[bytes] | None = None
        self._original = original
        self._facts_for = facts_for
        self._chooser: ArmChooser | None | bool = False

    def pick(self, twins: list[Symbol]) -> int | None:
        if not all(self._is_define(s.start_line) for s in twins):
            return None
        if self._chooser is False:
            from ..cpp_active_arms import ArmChooser

            facts = self._facts_for()
            text = self._original.decode("utf-8", errors="replace")
            self._chooser = ArmChooser(text, facts) if facts is not None else None
        return self._chooser.pick(twins) if self._chooser else None

    def _is_define(self, line: int) -> bool:
        if self._lines is None:
            self._lines = self._original.split(b"\n")
        return 0 < line <= len(self._lines) and _DEFINE_LINE.match(self._lines[line - 1]) is not None


def without_inactive_arm_twins(
    language: str,
    symbols: list[Symbol],
    source: bytes,
    *,
    original: bytes | None = None,
    macro_facts: Callable[[], MacroFacts | None] | None = None,
) -> tuple[list[Symbol], list[Symbol]]:
    """``(kept, dropped)``: a C++ file's symbols split by :func:`inactive_arm_twins`.

    *macro_facts* returns the repo's :class:`MacroFacts` (or None); it is called
    only when a macro has twins. *original* is the unsanitized source its
    ``#if`` conditions are read from.
    """
    build_arm = (
        _BuildArm(original if original is not None else source, macro_facts)
        if macro_facts is not None
        else None
    )
    dropped = inactive_arm_twins(symbols, source, build_arm) if language == "cpp" else []
    if not dropped:
        return symbols, []
    gone = {id(s) for s in dropped}
    return [s for s in symbols if id(s) not in gone], dropped


def outside_dropped(sites: list[CallSite], dropped: list[Symbol]) -> list[CallSite]:
    """*sites* without those inside a *dropped* symbol's lines."""
    if not dropped:
        return sites
    return [c for c in sites if not any(s.start_line <= c.line <= s.end_line for s in dropped)]
