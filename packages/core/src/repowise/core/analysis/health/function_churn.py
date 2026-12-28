"""How often each function changed, as the index keeps it between runs.

``function_hotspot`` judges a function against the repository's 80th percentile of
changes per function. A full index counts every function; an update blames only the
files it changed, so the counts of the others are stored and the bar can follow.

A file's counts are one JSON list. A function that no bar can make a hotspot is its
bare count. Any other is ``[count, name, start, end, ccn, nesting]``, plus the
finding's other details unless they only repeat its first line, so a moved bar judges
it again without its source.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from ...ingestion.git_indexer.function_blame import BlameIndex, distinct_commits_in_range
from ...stats import percentile
from .biomarkers.function_hotspot import HotspotCandidate, can_be_hotspot, claim_function
from .complexity import FunctionComplexity
from .finding_identity import SYMBOL_LINE_KEY

#: One file's stored counts.
FileChurn = list[Any]


def function_mod_p80(churn: Mapping[str, FileChurn]) -> int | None:
    """The repository's 80th percentile of changes per changed function."""
    counts = (row if isinstance(row, int) else row[0] for rows in churn.values() for row in rows)
    return percentile(counts, 0.8)


def measure(
    functions: Iterable[FunctionComplexity], judged: Iterable[FunctionComplexity], idx: BlameIndex
) -> tuple[list[int], list[HotspotCandidate]]:
    """The changes of a file's *functions*: bare counts, and those of the *judged* ones
    that some bar makes a hotspot, in the order of *judged*."""
    changes = {
        id(fc): len(distinct_commits_in_range(idx, fc.start_line, fc.end_line)) for fc in functions
    }
    candidates = [
        HotspotCandidate.of(fc, changes.pop(id(fc)))
        for fc in judged
        if can_be_hotspot(changes[id(fc)], fc)
    ]
    return [count for count in changes.values() if count], candidates


def remeasure(
    rows: FileChurn, judged: Iterable[FunctionComplexity]
) -> tuple[list[int], list[HotspotCandidate]]:
    """Stored *rows* under a new walk of the file: its complexity, and the counts as stored."""
    functions = list(judged)
    counts, candidates = [row for row in rows if isinstance(row, int)], []
    claimed: set[int] = set()
    for was in read_candidates(rows):
        fc = claim_function(functions, was.function_name, was.line_start, claimed)
        if fc is not None and can_be_hotspot(was.changes, fc):
            candidates.append(HotspotCandidate.of(fc, was.changes))
        else:
            counts.append(was.changes)
    return counts, candidates


def as_rows(counts: Iterable[int], candidates: Iterable[HotspotCandidate]) -> FileChurn:
    """What the index stores of one file."""
    out: FileChurn = []
    for c in candidates:
        row = [c.changes, c.function_name, c.line_start, c.line_end, c.ccn, c.max_nesting]
        if c.details != {SYMBOL_LINE_KEY: c.line_start}:
            row.append(c.details)
        out.append(row)
    return [*out, *sorted(counts)]


def read_candidates(rows: FileChurn) -> list[HotspotCandidate]:
    """The functions of one file that a bar can make a hotspot."""
    return [
        HotspotCandidate(*row[:6], details=row[6] if len(row) > 6 else {SYMBOL_LINE_KEY: row[2]})
        for row in rows
        if not isinstance(row, int)
    ]
