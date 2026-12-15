"""Splicing a duplication state the repo-wide window budget cut short.

A full run collects files in :func:`collection_order` and stops at the first
one whose windows would overrun the budget; it never reads the files after it.
A splice reproduces that run only when the cut falls on the same file: every
unchanged file keeps its side of the cut, the stop file is unchanged, and the
edited prefix still leaves too little room for the stop file's windows.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from repowise.core.code_origin import code_origin


def collection_order(parsed_files: list[Any]) -> list[Any]:
    """*parsed_files* in the order a run collects them: production, then tests, then the rest.

    A budget cut then lands on generated, vendored, tooling and other
    non-production files first, on tests next, and drops production code
    last. Each group keeps the given order. The full run, the splice and the
    persisted cut all read this one order.

    The origin comes from the path and the stored test flag only, the same
    form the sibling-skeleton filter uses. A splice must rebuild this order
    without reading every file, so the content rules (a generated banner at a
    plain path) do not apply here: such a file sorts with production. Reading
    each file's head would let them apply, at the cost of a full read pass on
    every incremental update.
    """
    groups: dict[str, list[Any]] = {"production": [], "test": [], "rest": []}
    for pf in parsed_files:
        info = pf.file_info
        origin = code_origin(info.path, is_test=getattr(info, "is_test", None))
        groups[origin if origin in groups else "rest"].append(pf)
    return groups["production"] + groups["test"] + groups["rest"]


def index_coverage(index: Any, window_budget: int) -> dict[str, Any]:
    """How much of the repo a clone index holds, by code origin.

    *index* is a loaded pair index. ``complete`` is false when the window
    budget cut the run short: clones with an ``unread`` file (the stop file
    and every file after it) are not in it. Files a gate dropped before the
    stop (minified, too short, over the token cap) count as neither. Origins
    come from the path alone, as the index keeps no file content.
    """
    unread = set(index.unread)
    if index.budget_stop is not None:
        unread.add(index.budget_stop)
    by_origin: dict[str, dict[str, int]] = {}
    for paths, key in ((index.files, "indexed"), (unread, "unread")):
        for path in paths:
            row = by_origin.setdefault(code_origin(path), {"indexed": 0, "unread": 0})
            row[key] += 1
    return {
        "complete": index.budget_stop is None,
        "files_indexed": len(index.files),
        "files_unread": len(unread),
        "by_origin": dict(sorted(by_origin.items())),
        "windows_indexed": index.total_windows,
        "window_budget": window_budget,
    }


@dataclass(frozen=True)
class BudgetCut:
    """Where collection stopped: the stop file, and the paths after it."""

    stop: Any
    unread: frozenset[str]


def cut_of_run(paths: list[str], files_considered: int, budget_hit: bool) -> tuple[str | None, set[str]]:
    """The stop path and unread paths of a full run over *paths* in order.

    Collection counts the stop file as considered before it breaks, so it is
    the last considered path.
    """
    if not budget_hit or files_considered < 1:
        return None, set()
    return paths[files_considered - 1], set(paths[files_considered:])


def splice_scope(
    index: Any, parsed_files: list[Any], changed: set[str], persist: bool = True
) -> tuple[list[Any], BudgetCut | None] | None:
    """The files a splice reads and the cut it must keep; ``None`` when the cut moved.

    An uncut state reads every file. For a cut state, an edited or new file
    after the stop is not read, as the full run would not read it.

    A read-only splice (*persist* false) reads every file it is handed, cut or
    not: it is handed a few files, so it cannot place a cut, and it writes
    nothing a later splice relies on. Its pairs are those files' clones among
    the files the index holds; :func:`index_coverage` says which those are.
    """
    stop_path = index.budget_stop
    if stop_path is None or not persist:
        return parsed_files, None
    parsed_files = collection_order(parsed_files)
    paths = [pf.file_info.path for pf in parsed_files]
    if stop_path not in paths or stop_path in changed:
        return None
    pos = paths.index(stop_path)
    known = set(index.files) | index.nonsurvivors
    for i, path in enumerate(paths):
        if path in changed or path not in known:
            continue
        if (i > pos) != (path in index.unread):
            return None
    return parsed_files[:pos], BudgetCut(parsed_files[pos], frozenset(paths[pos + 1 :]))


def persisted_cut(cut: BudgetCut | None) -> dict[str, Any]:
    """The pair-index fields that record *cut*."""
    if cut is None:
        return {"window_budget_hit": False, "budget_stop": None, "unread": set()}
    return {
        "window_budget_hit": True,
        "budget_stop": cut.stop.file_info.path,
        "unread": set(cut.unread),
    }


def cut_holds(prefix_windows: int, stop_windows: int, stop_alone_overflows: bool, limit: int) -> bool:
    """Whether a run whose prefix holds *prefix_windows* still stops at the stop file."""
    if prefix_windows > limit:
        return False
    return stop_alone_overflows or prefix_windows + stop_windows > limit
