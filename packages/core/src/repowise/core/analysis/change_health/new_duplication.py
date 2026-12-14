"""The clones a change introduces, matched against the whole index.

``get_change_risk`` compares only the changed files and drops the withheld
``dry_violation``, so a helper pasted from elsewhere in the repo reads clear.
This read asks the index's clone state instead: the changed files' clone
pairs against every file the index holds. A pair counts only when the lines
the change added cover at least half of the clone range on one side, so a
clone that predates the change -- or one the change merely brushes -- stays
out. The result is never a finding: it feeds neither the score nor the verdict.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

import structlog

from ..health.duplication.detector import clones_against_index
from ..health.source_reader import MappingSourceReader
from .models import (
    MAX_NEW_DUPLICATION_PAIRS,
    ChangedSymbol,
    NewDuplication,
    NewDuplicationPair,
)

if TYPE_CHECKING:
    from ...ingestion.models import ParsedFile
    from ..health.duplication.detector import ClonePair, DuplicationReport
    from .sources import FileChange

log = structlog.get_logger(__name__)

#: A side of a clone pair: ``(path, start_line, end_line)`` on the head side.
_Side = tuple[str, int, int]


def find_new_duplication(
    *,
    parsed_files: list[ParsedFile],
    head_sources: Mapping[str, bytes],
    changes: list[FileChange],
    changed_symbols: list[ChangedSymbol],
    index_dir: Path | None,
) -> NewDuplication:
    """The change's new clone pairs, or why the index could not answer."""
    added = _added_lines_in_changed_functions(changes, changed_symbols)
    if not any(added.values()):
        # Nothing the change wrote sits inside a changed function, so no pair
        # could count: the answer does not depend on the index at all.
        return NewDuplication(status="available")
    if index_dir is None:
        return _unavailable("No repository checkout, so no clone index to match against.")
    report = _clones_against_index(parsed_files, head_sources, index_dir)
    if report is None:
        return _unavailable(
            "The index's clone state could not be read (run `repowise update` to rebuild it)."
        )
    pairs = _qualifying_pairs(report.pairs, added)
    coverage = report.coverage
    if coverage is None or coverage.get("complete", True):
        coverage = None
    return NewDuplication(
        status="available",
        pairs=tuple(pairs[:MAX_NEW_DUPLICATION_PAIRS]),
        pairs_total=len(pairs),
        coverage=coverage,
    )


def _added_lines_in_changed_functions(
    changes: list[FileChange], changed_symbols: list[ChangedSymbol]
) -> dict[str, set[int]]:
    """Per changed file, the added lines that sit inside an added or edited function.

    A moved symbol's lines are carried, not written, so they never qualify:
    the duplication they belong to predates the change.
    """
    spans: dict[str, list[tuple[int, int]]] = {}
    for symbol in changed_symbols:
        if symbol.change in ("added", "edited"):
            spans.setdefault(symbol.path, []).append((symbol.start_line, symbol.end_line))
    out: dict[str, set[int]] = {}
    for change in changes:
        if not change.head_path:
            continue
        ranges = spans.get(change.head_path)
        if not ranges:
            continue
        lines = {line for line in change.added_lines if _inside(line, ranges)}
        if lines:
            out[change.head_path] = lines
    return out


def _inside(line: int, ranges: list[tuple[int, int]]) -> bool:
    return any(start <= line <= end for start, end in ranges)


def _clones_against_index(
    parsed_files: list[ParsedFile],
    head_sources: Mapping[str, bytes],
    index_dir: Path,
) -> DuplicationReport | None:
    """The changed files' clone pairs against the index, or ``None``.

    A read that fails must not fail the comparison it decorates: the block
    says the index could not be read, and the log carries the cause.
    """
    try:
        return clones_against_index(
            parsed_files,
            None,
            index_dir,
            source_reader=MappingSourceReader(dict(head_sources)),
        )
    except Exception as exc:  # a defect, not a missing index
        log.warning("change_health_new_duplication_failed", error=repr(exc))
        return None


def _qualifying_pairs(
    pairs: list[ClonePair], added: dict[str, set[int]]
) -> list[NewDuplicationPair]:
    """The pairs the change creates, new side first, most shared lines first."""
    seen: set[tuple[str, int, int, str, int, int]] = set()
    out: list[NewDuplicationPair] = []
    for pair in pairs:
        entry = _as_new_pair(pair, added)
        if entry is None:
            continue
        key = (
            entry.new_file,
            entry.new_start_line,
            entry.new_end_line,
            entry.existing_file,
            entry.existing_start_line,
            entry.existing_end_line,
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(entry)
    out.sort(
        key=lambda e: (
            -e.shared_lines,
            e.new_file,
            e.new_start_line,
            e.existing_file,
            e.existing_start_line,
        )
    )
    return out


def _as_new_pair(pair: ClonePair, added: dict[str, set[int]]) -> NewDuplicationPair | None:
    """The pair oriented new-side first, or ``None`` when the change did not write it.

    A side counts as new only when the added lines cover at least half of its
    clone range: a one-line brush of a pre-existing clone is not a new clone,
    while a pasted helper -- most of whose lines the change wrote -- still is.
    """
    for new_side, existing_side in _orientations(pair):
        shared = _shared_lines(new_side, added)
        if shared and 2 * shared >= new_side[2] - new_side[1] + 1:
            return NewDuplicationPair(
                new_file=new_side[0],
                new_start_line=new_side[1],
                new_end_line=new_side[2],
                existing_file=existing_side[0],
                existing_start_line=existing_side[1],
                existing_end_line=existing_side[2],
                shared_lines=shared,
            )
    return None


def _orientations(pair: ClonePair) -> tuple[tuple[_Side, _Side], tuple[_Side, _Side]]:
    """Both orientations, the lexicographically smaller side first.

    A pair between two changed files qualifies on either side; the smaller
    side leads so the same pair always renders the same way.
    """
    first: _Side = (pair.file_a, pair.a_start_line, pair.a_end_line)
    second: _Side = (pair.file_b, pair.b_start_line, pair.b_end_line)
    if second < first:
        first, second = second, first
    return (first, second), (second, first)


def _shared_lines(side: _Side, added: dict[str, set[int]]) -> int:
    """Added lines inside a changed function that the side's range covers."""
    path, start, end = side
    lines = added.get(path)
    if not lines:
        return 0
    return sum(1 for line in range(start, end + 1) if line in lines)


def _unavailable(reason: str) -> NewDuplication:
    return NewDuplication(status="unavailable", reason=reason)
