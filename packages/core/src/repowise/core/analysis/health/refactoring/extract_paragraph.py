"""Extract Paragraph: Extract Method's spans and placement for COBOL.

A COBOL paragraph takes no arguments and returns nothing: every paragraph of a
program reads and writes the same WORKING-STORAGE, so a span lifted into a new
paragraph and replaced by ``PERFORM`` it needs no signature and no dataflow.
What it needs instead is control flow, which this module proves from the
tree (``complexity/cobol.py`` reads the same flat sibling statements).

**The span.** A run of whole statements at one nesting level of a flagged
procedure: one ``IF`` / ``EVALUATE`` / ``SEARCH`` / inline ``PERFORM`` with its
scope terminator, the body of an ``IF`` branch, ``WHEN`` arm or ``AT END`` /
``INVALID KEY`` handler, or a run of the blocks its author kept together (no
blank or comment line between them) at that level. Inside a scope no period
may fall in the span, since it would end the enclosing sentence; at the top a
span may hold whole sentences. It may not start on an ``ELSE``, ``WHEN`` or
handler, nor end just before a handler of its own last statement. It holds no
``GO TO``, ``ALTER``, ``EXIT``, ``GOBACK``, ``STOP RUN`` or ``NEXT
SENTENCE``, no ``EXEC CICS RETURN`` / ``XCTL`` / ``ABEND``, and no ``COPY``
(the member's text is not read, so its flow is unknown). Where a program
routes conditions by label (``EXEC CICS HANDLE`` with a label, ``EXEC SQL
WHENEVER ... GO TO``), a span with an ``EXEC`` command that could jump to that
label stays put: an abandoned ``PERFORM`` would change where control goes
next. A span that is one of three or more near-identical blocks (the rows of a
screen table) is not offered: one row lifted out is not the fix, a table loop
is.

**Where the paragraph goes.** Inserting a paragraph changes flow when control
can run off the end of the one before it. A boundary after procedure ``P``
(or after the program's opening statements, before its first header) takes
the new paragraph only when ``P`` ends in an unconditional transfer
(``GOBACK``, ``STOP RUN``, ``EXIT PROGRAM``, ``GO TO``, ``EXEC CICS RETURN`` /
``XCTL`` / ``ABEND``), or when nothing falls through ``P`` (it is not on a
fall-through chain from the program's entry, a ``GO TO`` / ``ALTER`` /
``HANDLE`` target, or code a ``COPY`` brings in) and no ``PERFORM ... THRU``
range runs on past it. A range the program is written for counts even where
no ``PERFORM ... THRU`` runs it yet: ``X`` up to its ``X-EXIT`` paragraph,
or up to a later exit paragraph ``X`` jumps to. In a program with
sections the new paragraph is never the last of a section, which would move
the section's end. The nearest such boundary at or after the host is
preferred, else the nearest before it.
Ceilings: a ``PERFORM`` range whose end sits in a copybook makes every boundary
after its start unsafe; ``DECLARATIVES`` and ``ENTRY`` keep the whole program
out.

The chosen span is offered through Extract Method's own gates (``_choose``),
so the offer rule, the impact and the anchors are the same as every other
language's. Plans are ``medium`` confidence: the copybooks a program includes
are not read, so the placement proof is as strong as the visible text.
"""

from __future__ import annotations

import difflib
import re
from bisect import bisect_right
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ....ingestion.cobol import code_view
from ....ingestion.cobol.statements import ExecBlock, copy_statements, exec_blocks
from ...dead_code.cobol_paragraphs import _UNSAFE_PROGRAM, _ends_in_transfer
from ..complexity.cobol import (
    _CLOSERS,
    _HANDLER,
    _HANDLERS,
    _HEADERS,
    _NOT_HANDLERS,
    _STATEMENT,
    _has_option,
    _is_exit,
    _label,
    _measure,
    _performs,
    _procedure_divisions,
    _procedures,
    _program_name,
    _Ranges,
)
from ..dataflow.gating import is_flagged
from ..dataflow.parsing import parse_source
from ..dataflow.slice import Extraction
from ..duplication.detector import union_line_count
from .anchors import Scope, Source

if TYPE_CHECKING:
    from tree_sitter import Node

#: Nodes a span may not start on: they belong to the statement around them.
_STRUCTURAL = frozenset(
    {"else_header", "else_if_header", "when", "when_other", "period", "."}
    | _HANDLERS
    | _NOT_HANDLERS
    | set(_CLOSERS)
)
#: Statements that leave the span other than by falling off its end.
_JUMPS = frozenset(
    {
        "goto_statement",
        "alter_statement",
        "exit_statement",
        "goback_statement",
        "stop_statement",
        "next_sentence_statement",
    }
)
#: ``EXEC CICS`` commands that end the program's turn, as ``GOBACK`` does.
_CICS_TERMINATORS = frozenset({"RETURN", "XCTL", "ABEND"})
#: Nodes that open a body whose statements are a container of their own.
_ARM_OPENERS = frozenset(
    {"if_header", "else_header", "else_if_header", "when", "when_other"} | _HANDLERS | _NOT_HANDLERS
)
_PERIODS = frozenset({"period", "."})
#: Near-identical blocks: three or more at this similarity are a table's rows.
_REPEAT_SIMILARITY = 0.8
_REPEAT_COUNT = 3
_DIGITS = re.compile(r"\d+")
_PAREN_WORD = re.compile(r"\(\s*([A-Z0-9][A-Z0-9-]*)\s*\)", re.IGNORECASE)
_RESP = re.compile(r"\b(?:RESP|NOHANDLE)\b", re.IGNORECASE)
_WHENEVER_TARGET = re.compile(r"\bGO\s*TO\s+([A-Z0-9][A-Z0-9-]*)", re.IGNORECASE)
#: Statements that open a decision a flat paragraph may not hold, even unguarded.
_LOOPS = frozenset({"perform_statement_loop", "search_statement"})
#: A PERFORM chain this deep reads as logic rather than being followed further.
_MAX_PERFORM_DEPTH = 64
#: Why a flagged procedure got no plan (``extract_method.REFUSED_DETAIL``).
REFUSED_COPYBOOK = "copybook_procedure"
REFUSED_PLACEMENT = "no_safe_placement"
REFUSED_REPEATED = "repeated_blocks"
#: A span copied into other programs: the fix is a shared copybook, not a
#: paragraph in each copy.
REFUSED_COPIED = "copied_block"
#: The same refusal Extract Method gives a flat record builder (``declarative``).
REFUSED_FLAT = "declarative_flat"
#: Statements that only set a field: a flat paragraph's decisions guard these.
_ASSIGNS = frozenset(
    {"move_statement", "set_statement", "initialize_statement", "string_statement", "END_STRING"}
)
#: A ``COMPUTE`` that only converts one field (``= FUNCTION NUMVAL-C(X)``)
#: copies it; any other arithmetic is logic.
_CONVERSION = re.compile(
    rb"^COMPUTE\s+[\w-]+(?:\s+OF\s+[\w-]+)?\s*=\s*FUNCTION\s+NUMVAL(?:-C)?\s*"
    rb"\(\s*[\w-]+(?:\s+OF\s+[\w-]+)?\s*\)(?:\s+END-COMPUTE)?$",
    re.IGNORECASE,
)
#: Control flow a flat paragraph may have: decisions that only read, and their ends.
_FLAT_CONTROL = frozenset(
    {"if_header", "else_header", "else_if_header", "END_IF", "evaluate_header", "END_EVALUATE"}
    | {"when", "when_other"}
    | _PERIODS
)


@dataclass
class _Program:
    """One procedure division: its headers, ranges, the text facts spans and
    placement read, and the new paragraph names already claimed."""

    name: str
    ranges: _Ranges
    lines: list[str]
    source: Source
    execs: list[ExecBlock]
    copy_lines: frozenset[int]
    label_jumps: bool
    sql_whenever: bool
    closed: bool
    #: The line of each header, by header index.
    rows: list[int] = field(default_factory=list)
    #: Header index -> (name, last line) of each procedure, -1 the leading statements.
    ends: dict[int, tuple[str, int]] = field(default_factory=dict)
    sealed: list[int] = field(default_factory=list)
    taken: set[str] = field(default_factory=set)
    #: Header index -> the procedure's body, for :func:`flat` to follow a PERFORM.
    bodies: dict[int, list[Any]] = field(default_factory=dict)
    #: Header index -> whether that procedure is flat, once known.
    flat: dict[int, bool] = field(default_factory=dict)
    #: 0-based rows where an ``EXEC`` block starts (it parses as ``CONTINUE``).
    exec_rows: frozenset[int] = frozenset()


@dataclass(frozen=True)
class CobolProcedure:
    """A flagged paragraph or section, in the shape Extract Method reads."""

    name: str
    start_line: int
    end_line: int
    ccn: int
    nloc: int
    index: int
    body: tuple[Any, ...]
    program: _Program
    fn_node: Any = None


@dataclass(frozen=True)
class Placement:
    """The procedure the new paragraph goes after, and its last line."""

    after: str
    line: int


# -- the procedures ------------------------------------------------------------


def flagged_procedures(abs_path: str, source: bytes | None) -> list[CobolProcedure]:
    """The file's procedures a size marker can flag (``gating.is_flagged``),
    in source order, each with its program's facts."""
    if source is None:
        return []
    parsed = parse_source(abs_path, "cobol", source)
    if parsed is None:
        return []
    root, _ = parsed
    code = code_view(source)
    lines = code.split("\n")
    text = source.decode("utf-8", errors="replace")
    raw = Source(text, text.split("\n"))
    execs = exec_blocks(code)
    copies = [c.line for c in copy_statements(code) if not c.include]
    out: list[CobolProcedure] = []
    for division in _procedure_divisions(root):
        procedures = _procedures(division)
        program = _program(division, procedures, lines, raw, execs, copies)
        for name, header, body in procedures:
            measured = _measure(name, header, body, lines)
            if not is_flagged(ccn=measured.ccn, nloc=measured.nloc):
                continue
            out.append(
                CobolProcedure(
                    name=name,
                    start_line=measured.start_line,
                    end_line=measured.end_line,
                    ccn=measured.ccn,
                    nloc=measured.nloc,
                    index=program.ranges.at(header),
                    body=tuple(body),
                    program=program,
                )
            )
    out.sort(key=lambda p: p.start_line)
    return out


def _program(
    division: Node,
    procedures: list[tuple[str, Node, list[Node]]],
    lines: list[str],
    source: Source,
    execs: list[ExecBlock],
    copies: list[int],
) -> _Program:
    first, last = division.start_point[0] + 1, division.end_point[0] + 1
    mine = [e for e in execs if first <= e.line <= last]
    program = _Program(
        name=_program_name(division),
        ranges=_Ranges(division),
        lines=lines,
        source=source,
        execs=mine,
        copy_lines=frozenset(n for n in copies if first <= n <= last),
        label_jumps=any(_handles_label(e) for e in mine) or any(_whenever_jumps(e) for e in mine),
        sql_whenever=any(_cics_verb(e) == "WHENEVER" for e in mine if e.kind == "SQL"),
        closed=_closed(lines, first, last),
        rows=[c.start_point[0] + 1 for c in division.named_children if c.type in _HEADERS],
    )
    program.taken = {name for name, _, _ in program.ranges.order}
    program.bodies = {program.ranges.at(header): body for _, header, body in procedures}
    program.exec_rows = frozenset(e.line - 1 for e in mine)
    if program.name and not program.closed:
        program.sealed = _sealed(program, division, procedures)
    return program


def _closed(lines: list[str], first: int, last: int) -> bool:
    """``DECLARATIVES``, an ``ENTRY`` point or a ``REPLACE`` in lines *first*..
    *last* of the code text (the parser never sees an ``ENTRY``): flow this
    module does not follow. The rule dead code's paragraph pass reads."""
    return _UNSAFE_PROGRAM.search("\n".join(lines[first - 1 : last])) is not None


def _cics_verb(block: ExecBlock) -> str:
    words = block.body.split()
    return words[0].upper() if words else ""


def _handles_label(block: ExecBlock) -> bool:
    """``EXEC CICS HANDLE CONDITION / AID / ABEND`` naming a label to jump to."""
    return (
        block.kind == "CICS"
        and _cics_verb(block) == "HANDLE"
        and _PAREN_WORD.search(block.body) is not None
    )


def _whenever_jumps(block: ExecBlock) -> bool:
    return (
        block.kind == "SQL"
        and _cics_verb(block) == "WHENEVER"
        and re.search(r"\bGO\s*TO\b", block.body, re.IGNORECASE) is not None
    )


# -- the scope walk --------------------------------------------------------------


@dataclass(frozen=True)
class _Walk:
    """Per node of a body: the depth before it, the lowest depth while it runs
    and the depth after it (open scopes, as ``complexity/cobol.py`` reads them)."""

    before: list[int]
    low: list[int]
    after: list[int]


def _walk(body: tuple[Any, ...] | list[Any]) -> _Walk:
    stack: list[str] = []
    before: list[int] = []
    low: list[int] = []
    after: list[int] = []
    verb = ""
    for node in body:
        kind = node.type
        before.append(len(stack))
        if kind.endswith(_STATEMENT):
            verb = kind[: -len(_STATEMENT)].upper()
        low.append(_apply(stack, kind, verb))
        after.append(len(stack))
    return _Walk(before, low, after)


def _pop_to(stack: list[str], owners: frozenset[str] | set[str], *, keep: bool) -> int:
    """Pop to the innermost scope in *owners* (kept, or popped with *keep*
    False); the lowest depth reached, or -1 when no such scope is open."""
    for i in range(len(stack) - 1, -1, -1):
        if stack[i] in owners:
            del stack[i + 1 if keep else i :]
            return len(stack)
    return -1


def _apply(stack: list[str], kind: str, verb: str) -> int:
    """Apply one node to *stack*; the lowest depth it reached (-1: malformed)."""
    if kind in _PERIODS:
        stack.clear()
        return 0
    if kind in ("if_header", "else_header", "else_if_header"):
        low = len(stack) if kind == "if_header" else _pop_to(stack, {"IF"}, keep=True)
        if kind == "else_if_header":
            stack.append("ARM")
            stack.append("IF")
        stack.append("IF" if kind == "if_header" else "ARM")
        if kind == "if_header":
            stack.append("ARM")
        return low
    if kind in ("when", "when_other"):
        low = _pop_to(stack, {"EVAL", "SEARCH"}, keep=True)
        stack.append("ARM")
        return low
    if kind in ("evaluate_header", "search_statement", "perform_statement_loop"):
        stack.append({"evaluate_header": "EVAL", "search_statement": "SEARCH"}.get(kind, "LOOP"))
        return len(stack) - 1
    if kind in _HANDLERS or kind in _NOT_HANDLERS:
        return _handler(stack, kind, verb)
    if kind in _CLOSERS:
        opener = _CLOSERS[kind]
        scope = {"if_header": "IF", "evaluate_header": "EVAL", "search_statement": "SEARCH"}.get(
            opener, "LOOP" if opener == "perform_statement_loop" else opener
        )
        if scope in stack:
            return _pop_to(stack, {scope}, keep=False)
        return len(stack)
    return len(stack)


def _handler(stack: list[str], kind: str, verb: str) -> int:
    """``AT END`` and the rest: an arm of an enclosing ``SEARCH``, else a body
    of the statement before it; a ``NOT`` side replaces its handler's body."""
    if stack and stack[-1] == "SEARCH":
        low = _pop_to(stack, {"SEARCH"}, keep=True)
        stack.append("ARM")
        return low
    scope = _HANDLER + verb
    low = len(stack)
    if kind in _NOT_HANDLERS and stack and stack[-1].startswith(_HANDLER):
        stack.pop()
        low = len(stack)
    stack.append(scope)
    return low


# -- candidate spans -----------------------------------------------------------


def _items(walk: _Walk, lo: int, base: int) -> list[tuple[int, int]]:
    """The whole statements at depth *base* from node *lo* on, each the
    smallest run that opens and closes there, until the level ends."""
    items: list[tuple[int, int]] = []
    i, n = lo, len(walk.before)
    while i < n and walk.before[i] == base:
        j = i
        while j < n and walk.low[j] >= base and walk.after[j] != base:
            j += 1
        if j >= n or walk.low[j] < base:
            break
        items.append((i, j))
        i = j + 1
    return items


def _containers(walk: _Walk, body: tuple[Any, ...]) -> list[list[tuple[int, int]]]:
    """Each level's statements: the procedure's own, and every branch, arm and
    handler body's."""
    out = [_items(walk, 0, 0)]
    for a, node in enumerate(body):
        if node.type in _ARM_OPENERS and a + 1 < len(body):
            items = _items(walk, a + 1, walk.after[a])
            if items:
                out.append(items)
    return out


def _end_row(program: _Program, node: Any) -> int:
    """The 0-based last row of *node*: a masked ``EXEC`` block parses as a
    ``CONTINUE`` on its first line, so its ``END-EXEC`` line is read off the text."""
    row = node.end_point[0]
    if node.type == "continue_statement":
        for e in program.execs:
            if e.line == node.start_point[0] + 1:
                return max(row, e.end_line - 1)
    return row


def _separated(lines: list[str], end_row: int, start_row: int) -> bool:
    """A blank or comment-only line between two statements (rows 0-based)."""
    return any(not lines[r].strip() for r in range(end_row + 1, start_row) if r < len(lines))


def _groups(
    items: list[tuple[int, int]], body: tuple[Any, ...], lines: list[str]
) -> list[tuple[int, int]]:
    """*items* joined into the blocks their author kept together."""
    groups: list[tuple[int, int]] = []
    for i, j in items:
        if groups and not _separated(
            lines, body[groups[-1][1]].end_point[0], body[i].start_point[0]
        ):
            groups[-1] = (groups[-1][0], j)
        else:
            groups.append((i, j))
    return groups


def _runs(
    items: list[tuple[int, int]], body: tuple[Any, ...], lines: list[str]
) -> set[tuple[int, int]]:
    """Every item alone, and every run of whole author blocks."""
    runs = set(items)
    groups = _groups(items, body, lines)
    for a in range(len(groups)):
        for b in range(a, len(groups)):
            runs.add((groups[a][0], groups[b][1]))
    return runs


def _shape(body: tuple[Any, ...], i: int, j: int) -> list[str]:
    """The block's words, upper-cased, digits as ``#``: rows differ by number."""
    text = " ".join((body[k].text or b"").decode("utf-8", "replace") for k in range(i, j + 1))
    return _DIGITS.sub("#", text.upper()).split()


def _repeated(
    containers: list[list[tuple[int, int]]], body: tuple[Any, ...]
) -> dict[int, frozenset[tuple[int, int]]]:
    """Items with two or more near-identical siblings, by container, keyed by
    the first node of each item: a table's rows."""
    out: dict[int, frozenset[tuple[int, int]]] = {}
    for items in containers:
        blocks = [(i, j) for i, j in items if j > i]
        shapes = [_shape(body, i, j) for i, j in blocks]
        family = {
            blocks[x] for x in range(len(shapes)) if _alike(shapes, x) + 1 >= _REPEAT_COUNT
        }
        if family:
            frozen = frozenset(family)
            for i, _ in family:
                out[i] = frozen
    return out


def _alike(shapes: list[list[str]], x: int) -> int:
    """How many other blocks are near-identical to block *x*."""
    alike = 0
    for y, other in enumerate(shapes):
        if x == y:
            continue
        matcher = difflib.SequenceMatcher(None, shapes[x], other, autojunk=False)
        if matcher.real_quick_ratio() >= _REPEAT_SIMILARITY and (
            matcher.ratio() >= _REPEAT_SIMILARITY
        ):
            alike += 1
    return alike


def _splits_family(
    i: int, j: int, repeated: dict[int, frozenset[tuple[int, int]]]
) -> bool:
    """Whether the run holds some but not all rows of a repeated family."""
    for start, family in repeated.items():
        if i <= start <= j and not all(i <= a and b <= j for a, b in family):
            return True
    return False


@dataclass(frozen=True)
class _Prefix:
    """Running sums over a body: decision points per node, and code lines."""

    points: list[int]
    code: list[int]

    def ccn(self, i: int, j: int) -> int:
        return self.points[j + 1] - self.points[i]

    def nloc(self, first_row: int, last_row: int) -> int:
        return self.code[last_row + 1] - self.code[first_row]


def _prefix(proc: CobolProcedure) -> _Prefix:
    """CCN adds per node (``complexity/cobol.py`` charges each node alone), so
    a span's decision points are a difference of running sums."""
    points = [0]
    lines = proc.program.lines
    for node in proc.body:
        points.append(points[-1] + _measure("", node, [node], lines).ccn - 1)
    code = [0]
    for line in lines:
        code.append(code[-1] + (1 if line.strip() else 0))
    return _Prefix(points, code)


def paragraph_spans(
    proc: CobolProcedure,
    refused: set[str],
    copied: list[tuple[int, int]] | tuple[()] = (),
) -> list[Extraction]:
    """The spans of *proc* a paragraph can take, best first (most decision
    points, then most code lines), as Extract Method ranks its own. Why a
    span was dropped goes in *refused*. A span at least half inside *copied*
    (the file's cross-file clone ranges) is dropped: lifting a block every
    program carries into a paragraph of each copy is not the fix."""
    body = proc.body
    walk = _walk(body)
    containers = _containers(walk, body)
    repeated = _repeated(containers, body)
    prefix = _prefix(proc)
    out: dict[tuple[int, int], Extraction] = {}
    for items in containers:
        for i, j in _runs(items, body, proc.program.lines):
            if (i, j) in out or not _movable(proc, walk, i, j):
                continue
            if _splits_family(i, j, repeated):
                if prefix.ccn(i, j) >= 2:
                    refused.add(REFUSED_REPEATED)
                continue
            first, last = body[i].start_point[0], _end_row(proc.program, body[j])
            if copied and _copied_share(first + 1, last + 1, copied) >= 0.5:
                refused.add(REFUSED_COPIED)
                continue
            out[(i, j)] = Extraction(
                start_line=first + 1,
                end_line=last + 1,
                params=(),
                returns=(),
                slice_nloc=prefix.nloc(first, last),
                ccn_removed=prefix.ccn(i, j),
            )
    return sorted(out.values(), key=lambda x: (-x.ccn_removed, -x.slice_nloc, x.start_line))


def _copied_share(start: int, end: int, copied: list[tuple[int, int]] | tuple[()]) -> float:
    """The share of lines *start*..*end* inside the *copied* ranges."""
    inside = union_line_count(
        [(max(a, start), min(b, end)) for a, b in copied if a <= end and b >= start]
    )
    return inside / (end - start + 1)


def _movable(proc: CobolProcedure, walk: _Walk, i: int, j: int) -> bool:
    """Whether nodes *i*..*j* can leave for a paragraph of their own."""
    body, program = proc.body, proc.program
    if body[i].type in _STRUCTURAL:
        return False
    if j + 1 < len(body) and (
        body[j + 1].type in (_HANDLERS | _NOT_HANDLERS)
        # An END-x that closes no scope around the span is its last
        # statement's own terminator (``CALL ... END-CALL``): it stays with it.
        or (body[j + 1].type in _CLOSERS and walk.low[j + 1] >= walk.before[i])
    ):
        return False
    end = _end_row(program, body[j])
    if not _whole_lines(proc, i, j, end):
        return False
    if any(body[k].type in _JUMPS for k in range(i, j + 1)):
        return False
    span = range(i, j + 1)
    if any(_next_sentence(body[k]) or _opaque(program, body[k]) for k in span):
        return False
    # A NEXT SENTENCE elsewhere runs to the next period: one moved into the
    # new paragraph would send it past the PERFORM instead.
    if any(body[k].type in _PERIODS for k in span) and any(_next_sentence(n) for n in body):
        return False
    first, last = body[i].start_point[0] + 1, end + 1
    if any(first <= n <= last for n in program.copy_lines):
        return False
    return all(_exec_movable(program, e) for e in program.execs if first <= e.line <= last)


def _whole_lines(proc: CobolProcedure, i: int, j: int, end: int) -> bool:
    """Nodes *i*..*j* (last row *end*) own their lines: the call replaces them,
    so nothing else may share them, the header's line included."""
    body = proc.body
    if body[i].start_point[0] + 1 == proc.start_line:
        return False
    if i > 0 and _end_row(proc.program, body[i - 1]) >= body[i].start_point[0]:
        return False
    return not (j + 1 < len(body) and body[j + 1].start_point[0] <= end)


def _opaque(program: _Program, node: Any) -> bool:
    """A statement the parser was shown as ``CONTINUE`` that is neither an
    ``EXEC`` block nor a ``CONTINUE`` in the source (an ``XML`` statement):
    its flow is unknown."""
    if node.type != "continue_statement":
        return False
    row = node.start_point[0]
    if row in program.exec_rows:
        return False
    text = program.source.rows[row] if row < len(program.source.rows) else ""
    return re.search(r"(?<![\w-])CONTINUE(?![\w-])", text, re.IGNORECASE) is None


def _next_sentence(node: Any) -> bool:
    return re.search(rb"\bNEXT\s+SENTENCE\b", (node.text or b"").upper()) is not None


def _exec_movable(program: _Program, block: ExecBlock) -> bool:
    verb = _cics_verb(block)
    if block.kind == "CICS":
        if verb in _CICS_TERMINATORS:
            return False
        # A routed condition jumps to its label out of the PERFORM.
        return not (program.label_jumps and not _RESP.search(block.body))
    if block.kind == "SQL":
        # WHENEVER governs the statements after it in the text, not in flow.
        return verb != "WHENEVER" and not (program.sql_whenever or program.label_jumps)
    return True


# -- placement -----------------------------------------------------------------


def _terminal(program: _Program, body: list[Any]) -> bool:
    """Whether a procedure's last sentence always transfers control away:
    ``GOBACK``, ``STOP RUN``, ``GO TO`` or ``EXEC CICS RETURN`` / ``XCTL`` with
    no ``RESP`` (the rule dead code's paragraph pass reads)."""
    first, last = body[0].start_point[0], _end_row(program, body[-1])
    return _ends_in_transfer("\n".join(program.lines[first : last + 1]))


def _sealed(
    program: _Program, division: Node, procedures: list[tuple[str, Node, list[Node]]]
) -> list[int]:
    """Header indices a new paragraph may follow (see the module doc)."""
    ranges = program.ranges
    count = len(ranges.order)
    terminal: dict[int, bool] = {}
    for name, header, body in procedures:
        at = ranges.at(header)
        terminal[at] = _terminal(program, body)
        program.ends[at] = (name, _end_row(program, body[-1]) + 1)
    blocked = _fall_through(program, procedures, terminal) - {
        i for i, ends in terminal.items() if ends
    }
    blocked |= _range_overrun(ranges, division)
    blocked |= _exit_pairs(ranges, procedures)
    sections = any(kind == "section_header" for _, kind, _ in ranges.order)
    # -1 is the program's opening statements: before its first header, a new
    # paragraph is safe once they end in a transfer.
    return [
        i
        for i in range(-1, count)
        if i in program.ends
        and i not in blocked
        and not _copy_after(program, i)
        and _fits_boundary(ranges, i, sections, ends_in_transfer=terminal.get(i, False))
    ]


def _fits_boundary(ranges: _Ranges, i: int, sections: bool, *, ends_in_transfer: bool) -> bool:
    """Whether the structure lets a paragraph follow procedure *i*: not inside
    a ``PERFORM ... THRU`` range (even after a terminal procedure the range
    would hold a paragraph it never runs) and, in a program with sections,
    never the last of a section, nor after opening statements that do not end
    in a transfer."""
    if i < 0:
        return ends_in_transfer and not sections
    if ranges.bound.get(i, i) > i:
        return False
    return not sections or (
        i + 1 < len(ranges.order)
        and ranges.order[i + 1][1] == "paragraph_header"
        and ranges.order[i + 1][2] == ranges.order[i][2]
    )


def _copy_after(program: _Program, i: int) -> bool:
    """A COPY between procedure *i*'s last statement and the next header: the
    member's text may continue the procedure."""
    end = program.ends[i][1]
    limit = program.rows[i + 1] if i + 1 < len(program.rows) else len(program.lines) + 1
    return any(end < n < limit for n in program.copy_lines)


def _fall_through(
    program: _Program,
    procedures: list[tuple[str, Node, list[Node]]],
    terminal: dict[int, bool],
) -> set[int]:
    """Procedures control can run off the end of: those on a chain from the
    program's entry, a jump target, or a COPY's text, up to a terminal one."""
    count = len(program.ranges.order)
    reached: set[int] = set()
    for start in _flow_starts(program, procedures, terminal):
        i = start
        while i < count and i not in reached:
            reached.add(i)
            if terminal.get(i):
                break
            i += 1
    return reached


def _flow_starts(
    program: _Program,
    procedures: list[tuple[str, Node, list[Node]]],
    terminal: dict[int, bool],
) -> set[int]:
    """Where control may enter procedures other than by PERFORM: the program's
    entry, a jump, ``HANDLE`` or ``WHENEVER`` target, and the header after a
    ``COPY``."""
    ranges = program.ranges
    starts = {-1 if -1 in terminal else 0}
    for _, header, body in procedures:
        at = ranges.at(header)
        for node in body:
            starts |= _jump_targets(ranges, header, at, node)
    for e in program.execs:
        if _handles_label(e):
            words = _PAREN_WORD.findall(e.body)
        elif _whenever_jumps(e):
            words = _WHENEVER_TARGET.findall(e.body)
        else:
            continue
        for word in words:
            starts.update(ranges.where.get(word.upper(), []))
    for row in program.copy_lines:
        starts.add(next((i for i, r in enumerate(program.rows) if r > row), len(ranges.order)))
    return starts


def _jump_targets(ranges: _Ranges, header: Node, at: int, node: Node) -> set[int]:
    """Headers a ``GO TO`` or ``ALTER`` sends control to, apart from a jump
    forward to its own range's exit."""
    if node.type not in ("goto_statement", "alter_statement"):
        return set()
    labels = [_label(c) for c in node.named_children if c.type == "label"]
    if (
        node.type == "goto_statement"
        and len(labels) == 1
        and b"DEPENDING" not in (node.text or b"").upper()
        and at in ranges.bound
        and ranges.exits_to(header, labels[0])
    ):
        # Only from inside a PERFORMed range is a jump to its exit a return.
        return set()
    found = {ranges.find(*label, at=at) for label in labels}
    return {i for i in found if i is not None}


def _range_overrun(ranges: _Ranges, division: Node) -> set[int]:
    """Headers a ``PERFORM ... THRU`` may run past because one end of it is
    not in this text (a copybook paragraph): all from its start on, or all
    before its end."""
    count = len(ranges.order)
    unsafe: set[int] = set()
    for perform in _performs(division):
        labels = [_label(c) for c in perform.named_children if c.type == "label"]
        if len(labels) < 2:
            continue
        at = bisect_right(ranges.starts, perform.start_byte) - 1
        start = ranges.find(*labels[0], at=at)
        end = ranges.find(*labels[-1], at=at if start is None else start)
        if start is not None and end is None:
            unsafe.update(range(start, count))
        elif start is None and end is not None:
            unsafe.update(range(0, end))
    return unsafe


def _exit_pairs(ranges: _Ranges, procedures: list[tuple[str, Node, list[Node]]]) -> set[int]:
    """Headers inside a range the program is written for even where no
    ``PERFORM ... THRU`` runs it yet: from a procedure to its ``X-EXIT``
    paragraph, or to a later exit paragraph it jumps to. A paragraph placed in
    between would run whenever that range is performed."""
    inside: set[int] = set()
    for name, header, body in procedures:
        at = ranges.at(header)
        if at < 0:
            continue
        ends = _exits_jumped_to(ranges, at, body)
        ends.add(ranges.find(f"{name}-EXIT", "", at=at))
        last = max((e for e in ends if e is not None and e > at), default=at)
        inside.update(range(at, last))
    return inside


def _exits_jumped_to(ranges: _Ranges, at: int, body: list[Node]) -> set[int | None]:
    """The exit paragraphs a ``GO TO`` in the body of header *at* names. One
    not in this text (a copybook's) runs to the program's end, as
    :func:`_range_overrun` reads a ``THRU`` end out of sight."""
    ends: set[int | None] = set()
    for node in body:
        if node.type == "goto_statement":
            labels = [_label(c) for c in node.named_children if c.type == "label"]
            found = (ranges.find(*label, at=at) for label in labels if _is_exit(label[0]))
            ends |= {len(ranges.order) if e is None else e for e in found}
    return ends


def placement(proc: CobolProcedure) -> Placement | None:
    """Where the new paragraph goes: after the nearest safe procedure of its
    section at or after *proc*, else before it; None when there is none."""
    program = proc.program
    # In a program with sections a moved PERFORM must resolve the same names:
    # the new paragraph stays in the host's section.
    section = program.ranges.order[proc.index][2] if proc.index >= 0 else ""
    sealed = [i for i in program.sealed if i < 0 or program.ranges.order[i][2] == section]
    if not sealed:
        return None
    after = [i for i in sealed if i >= proc.index]
    i = after[0] if after else sealed[-1]
    name, line = program.ends[i]
    return Placement(name, line)


def claim_name(proc: CobolProcedure, names: Iterable[str]) -> str | None:
    """The first of *names* no procedure of the program uses, claimed."""
    taken = proc.program.taken
    for name in names:
        if name.upper() not in taken:
            taken.add(name.upper())
            return name
    return None


def paragraph_scope(proc: CobolProcedure) -> Scope:
    """*proc*'s lines in its file, for the span's text anchors."""
    source = proc.program.source
    rows = source.rows[proc.start_line - 1 : proc.end_line]
    return Scope(source, proc.start_line, proc.end_line, "\n".join(rows))


def refusal(proc: CobolProcedure) -> str | None:
    """Why no paragraph can be written for *proc* at all: a procedure copybook
    has no program to place it in, the program no safe place, or *proc* only
    sets fields (:func:`flat`)."""
    if not proc.program.name:
        return REFUSED_COPYBOOK
    if flat(proc):
        return REFUSED_FLAT
    if placement(proc) is None:
        return REFUSED_PLACEMENT
    return None


def flat(proc: CobolProcedure) -> bool:
    """Whether *proc* earns its CCN one field at a time: every statement
    inside an ``IF`` / ``EVALUATE`` only sets a field (:func:`_flat_node`).
    Unguarded statements around the decisions (the ``RECEIVE`` before a
    screen's fields are copied, the ``SEND`` after its attributes are set) add
    no decision, so they may be anything but a jump. A screen's attribute,
    message and input setup, or a row's field mapping, is this shape: a
    paragraph lifted out of it moves part of the list and simplifies neither
    half (Extract Method's ``declarative_flat``)."""
    program = proc.program
    walk = _walk(proc.body)
    # A COPY's text is not read (a screen often sets attributes through
    # ``COPY ... REPLACING``): reading it as flat only withholds a plan, and no
    # span ever holds a COPY, so this cannot turn into a wrong edit.
    return all(
        _flat_node(program, proc.index, node, frozenset())
        for k, node in enumerate(proc.body)
        if walk.before[k] > 0 or _decides(node)
    )


def _decides(node: Any) -> bool:
    """A jump, or a loop or search that adds a decision even unguarded."""
    return (
        node.type in ("goto_statement", "alter_statement")
        or node.type in _LOOPS
        or (node.type == "perform_statement_call_proc" and _has_option(node))
    )



def _flat_at(program: _Program, at: int, open_: frozenset[int]) -> bool:
    """Whether every statement of the procedure at *at* only sets a field: a
    ``PERFORM`` of it is then a field set too. *open_* holds the procedures
    being judged up the PERFORM chain: one PERFORMed again reads as logic, and
    an answer reached inside such a chain is not kept, so it never depends on
    which procedure was asked first."""
    known = program.flat.get(at)
    if known is not None:
        return known
    if at in open_ or len(open_) >= _MAX_PERFORM_DEPTH:
        return False
    # A header with no statements (a section that opens on its first
    # paragraph) sets nothing and decides nothing.
    body = program.bodies.get(at, [])
    inner = open_ | {at}
    result = all(_flat_node(program, at, node, inner) for node in body)
    if not open_:
        program.flat[at] = result
    return result


def _flat_node(program: _Program, at: int, node: Any, open_: frozenset[int]) -> bool:
    kind = node.type
    if kind in _ASSIGNS or kind in _FLAT_CONTROL or "comment" in kind:
        return True
    if kind == "continue_statement":
        return node.start_point[0] not in program.exec_rows and not _opaque(program, node)
    if kind == "compute_statement":
        return _CONVERSION.match(b" ".join((node.text or b"").split())) is not None
    if kind == "exit_statement":
        # A bare EXIT, an ``-EXIT`` paragraph's no-op; EXIT PROGRAM leaves.
        return (node.text or b"").upper().split() == [b"EXIT"]
    if kind == "goto_statement":
        labels = [_label(c) for c in node.named_children if c.type == "label"]
        return (
            len(labels) == 1
            and b"DEPENDING" not in (node.text or b"").upper()
            and program.ranges.exits_at(at, labels[0])
        )
    if kind == "perform_statement_call_proc" and not _has_option(node):
        target = next((c for c in node.named_children if c.type == "perform_procedure"), None)
        span = program.ranges._span(target) if target is not None else None
        return span is not None and all(
            _flat_at(program, i, open_) for i in range(span[0], span[1] + 1)
        )
    return False


def ends_sentence(proc: CobolProcedure, extraction: Extraction) -> bool:
    """Whether the span's last statement is a period, which its PERFORM keeps."""
    last = next(
        (n for n in reversed(proc.body) if n.end_point[0] + 1 == extraction.end_line), None
    )
    return last is not None and last.type in _PERIODS


__all__ = [
    "REFUSED_COPIED",
    "REFUSED_COPYBOOK",
    "REFUSED_FLAT",
    "REFUSED_PLACEMENT",
    "REFUSED_REPEATED",
    "CobolProcedure",
    "Placement",
    "claim_name",
    "ends_sentence",
    "flagged_procedures",
    "flat",
    "paragraph_scope",
    "paragraph_spans",
    "placement",
    "refusal",
]
