"""The files an index or update run read with an uncommitted edit in them.

A run reads the working tree, so a file it redoes because of another file's change
can hold an edit that is in no commit. Undo the edit, and no commit range names that
file again: its findings and edges would stay as they were read. ``state.json`` keeps
these paths until they match ``HEAD`` again, and the next update reads them once more.
One deleted without a commit is listed as False once its rows have left.

``working_tree_paths``, the files a ``--working-tree`` run indexed whole, are owed the same.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from repowise.core.ingestion.change_detector import ChangeDetector

UNCOMMITTED_READS = "uncommitted_reads"


def undone_reads(state: dict[str, Any], detector: Any) -> list[Any]:
    """A diff for each recorded file that is as committed again, or gone."""
    recorded = _recorded(state)
    # Asks git nothing where nothing is recorded.
    uncommitted = detector.uncommitted_paths() if recorded else None
    if uncommitted is None:
        return []
    # A deletion no commit has: the rows of the edited text leave once.
    gone = {path for path, held in recorded.items() if held and not _on_disk(detector, path)}
    diffs = detector.stale_working_tree_diffs(sorted(recorded), uncommitted - gone)
    for diff in diffs:
        diff.unindexable = diff.unindexable or diff.path in gone
    return diffs


def _recorded(state: dict[str, Any]) -> dict[str, bool]:
    indexed = dict.fromkeys(state.get("working_tree_paths") or (), True)
    return {**indexed, **(state.get(UNCOMMITTED_READS) or {})}


def _on_disk(detector: Any, path: str) -> bool:
    return (detector.repo_path / path).exists()


def with_undone(file_diffs: list[Any], undone: list[Any]) -> list[Any]:
    """*file_diffs* and those of *undone* that name another file."""
    known = _named(file_diffs)
    gone = {diff.path for diff in undone if diff.unindexable}
    for diff in file_diffs:
        if diff.status == "deleted" and diff.path in gone:
            diff.unindexable = True
    return file_diffs + [diff for diff in undone if diff.path not in known]


def store_reads(state: dict[str, Any], reads: dict[str, bool]) -> None:
    """*reads* on *state*, with no key for none: a fresh index has none either."""
    state.pop(UNCOMMITTED_READS, None)
    if reads:
        state[UNCOMMITTED_READS] = reads


def uncommitted_files(repo_path: Any) -> dict[str, bool]:
    """Every path not as committed, and whether it is on disk. None known without git."""
    detector = ChangeDetector(repo_path)
    return {path: _on_disk(detector, path) for path in detector.uncommitted_paths() or ()}


def store_index_reads(state: dict[str, Any], repo_path: Any, result: Any) -> None:
    """Record on *state* what a run that read every file read uncommitted. An edit undone
    while it ran counts: the index holds the text it had at the start."""
    parsed = {file.file_info.path for file in getattr(result, "parsed_files", None) or ()}
    began = getattr(result, "uncommitted_at_start", None) or {}
    began = {path: held for path, held in began.items() if not held or path in parsed}
    # Without a commit on this state, a git that cannot answer owes no whole re-read.
    store_reads(
        state,
        uncommitted_reads(
            {UNCOMMITTED_READS: began}, ChangeDetector(repo_path), parsed, failed=True
        ),
    )


def _named(file_diffs: Iterable[Any]) -> set[str]:
    return {path for diff in file_diffs for path in (diff.path, diff.old_path) if path}


def redone_paths(
    file_diffs: Iterable[Any], graph_builder: Any, parsed_files: Iterable[Any], report: Any
) -> set[str]:
    """The files whose edges or findings this run took from disk: the changed ones, those
    of the graph build's scope and those of *report*, None when every file is read."""
    changed, scope = _named(file_diffs), getattr(graph_builder, "external_call_scope", None)
    if scope is None or report is None:
        return changed | {parsed.file_info.path for parsed in parsed_files}
    judged = report.authoritative_paths | report.performance_authoritative_paths
    return changed | scope | judged


def uncommitted_reads(
    state: dict[str, Any], detector: Any, redone: set[str], *, failed: bool = False
) -> dict[str, bool]:
    """What to record after a run that redid *redone*, or *failed* to store some of it:
    each path, and whether the index can hold its uncommitted text."""
    recorded = state.get(UNCOMMITTED_READS) or {}
    uncommitted = detector.uncommitted_paths()
    if uncommitted is None:
        # A folder without git has no commit to go back to.
        unknown = redone if state.get("last_sync_commit") else ()
        return dict(sorted({**recorded, **dict.fromkeys(unknown, True)}.items()))
    # A tracked file that is gone from disk has no parse to name it.
    read = {p: _on_disk(detector, p) for p in uncommitted}
    read = {p: held for p, held in read.items() if not held or p in redone}
    # One undone while this run was under way was not redone: it is still owed.
    owed = {
        p: held or read.get(p, False)
        for p, held in recorded.items()
        if failed or p not in redone
    }
    return dict(sorted({**read, **owed}.items()))
