"""The files an index just walked, for the steps after it that read the whole repository.

The route table and the statement sites each read every source file. An index
hands them its file list, with the bytes it still holds, in place of a walk of
their own. Those bytes are also what the stored symbols were parsed from: a file
edited while the index ran is read as indexed, and the next update reads it again.

The answer is None when that walk may have taken other files than such a step's
own would, and the step then walks.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from repowise.core.workspace.repo_contracts import WalkedTree

#: Repo-relative path to bytes; None for a file to read from disk.
HeldFiles = dict[str, bytes | None]


def held_by_result(result: Any) -> HeldFiles | None:
    """The files of a full index (:class:`~.orchestrator.PipelineResult`)."""
    return _held(
        getattr(result, "repo_path", None),
        getattr(result, "walk_excludes", None),
        (info.path for info in getattr(result, "file_infos", None) or ()),
        getattr(result, "source_map", None),
        getattr(result, "traversal_stats", None),
    )


def held_by_run(run: Any) -> HeldFiles | None:
    """The files of a full index still running (:class:`~._run.state.PipelineRun`)."""
    return _held(
        run.repo_path,
        run.walk_excludes,
        (info.path for info in run.file_infos),
        run.source_map,
        run.traversal_stats,
    )


def held_by_build(graph_builder: Any, source_map: Mapping[str, bytes] | None) -> HeldFiles | None:
    """The files of an update's graph build, which notes its walk on the builder."""
    return _held(
        getattr(graph_builder, "_repo_path", None),
        getattr(graph_builder, "walk_excludes", None),
        getattr(graph_builder, "traversed_file_paths", None) or (),
        source_map,
        getattr(graph_builder, "traversal_stats", None),
    )


def tree_of_result(result: Any) -> WalkedTree | None:
    """:func:`held_by_result` with the listing that tells whether the files still stand."""
    return _tree(getattr(result, "traversal_stats", None), lambda: held_by_result(result))


def tree_of_build(graph_builder: Any, source_map: Mapping[str, bytes] | None) -> WalkedTree | None:
    """:func:`held_by_build`, the same way."""
    stats = getattr(graph_builder, "traversal_stats", None)
    return _tree(stats, lambda: held_by_build(graph_builder, source_map))


def _tree(stats: Any, held: Callable[[], HeldFiles | None]) -> WalkedTree | None:
    from repowise.core.workspace.repo_contracts import WalkedTree

    if stats is None or stats.listed is None or (files := held()) is None:
        return None
    return WalkedTree(files, stats.listed)


def _held(
    repo_path: Any,
    walk_excludes: list[str] | None,
    paths: Iterable[str],
    source_map: Mapping[str, bytes] | None,
    stats: Any,
) -> HeldFiles | None:
    from repowise.core.ingestion.traverser import walk_order
    from repowise.core.workspace.repo_contracts import _repo_exclude_patterns

    if not repo_path or walk_excludes is None or not source_map or stats is None:
        return None
    # A step's own walk drops the config's patterns from what it found, so a
    # ``!`` pattern, which makes an index enter a folder, never adds a file there.
    if walk_excludes != _repo_exclude_patterns(Path(repo_path)) or any(
        pattern.strip().startswith("!") for pattern in walk_excludes
    ):
        return None
    # In the order of a walk: some readers take the first file that names a thing.
    walked = sorted({*paths, *stats.repo_read_files}, key=walk_order)
    return {path: source_map.get(path) for path in walked}
