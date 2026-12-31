"""The files an update read with an uncommitted edit in them.

An update reads the working tree, so a file it redoes because of another file's change
can hold an edit that is in no commit. Undo the edit, and no commit range names that
file again: its findings and edges would stay as they were read. ``state.json`` keeps
these paths until they match ``HEAD`` again, and the next update reads them once more.

``working_tree_paths``, the files a ``--working-tree`` run indexed whole, are owed the same.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

UNCOMMITTED_READS = "uncommitted_reads"


def undone_reads(state: dict[str, Any], detector: Any) -> list[Any]:
    """A diff for each recorded file that is as committed again, or gone."""
    recorded = {p for key in (UNCOMMITTED_READS, "working_tree_paths") for p in state.get(key) or ()}
    # Asks git nothing where nothing is recorded.
    uncommitted = detector.uncommitted_paths() if recorded else None
    return [] if uncommitted is None else detector.stale_working_tree_diffs(sorted(recorded), uncommitted)


def with_undone(file_diffs: list[Any], undone: list[Any]) -> list[Any]:
    """*file_diffs* and those of *undone* that name another file."""
    known = _named(file_diffs)
    return file_diffs + [diff for diff in undone if diff.path not in known]


def _named(file_diffs: Iterable[Any]) -> set[str]:
    return {path for diff in file_diffs for path in (diff.path, diff.old_path) if path}


def redone_paths(
    file_diffs: Iterable[Any], graph_builder: Any, parsed_files: Iterable[Any], report: Any
) -> set[str]:
    """The files whose edges or findings this run took from disk: the changed ones, those
    of the graph build's scope and those of *report*, None when every file is read."""
    changed, scope = _named(file_diffs), graph_builder.external_call_scope
    if scope is None or report is None:
        return changed | {parsed.file_info.path for parsed in parsed_files}
    judged = report.authoritative_paths | report.performance_authoritative_paths
    return changed | scope | judged


def uncommitted_reads(
    state: dict[str, Any], detector: Any, redone: set[str], *, failed: bool = False
) -> list[str]:
    """What to record after a run that redid *redone*, or *failed* to store some of it."""
    recorded = set(state.get(UNCOMMITTED_READS) or ())
    uncommitted = detector.uncommitted_paths()
    if uncommitted is None:
        return sorted(recorded)
    # A tracked file that is gone from disk has no parse to name it.
    redone = redone | {p for p in uncommitted if not (detector.repo_path / p).exists()}
    if failed:
        return sorted(recorded | (uncommitted & redone))
    # One undone while this run was under way was not redone: it is still owed.
    return sorted((recorded - redone) | (uncommitted & (recorded | redone)))
