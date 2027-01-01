"""What a run uses, and says, when its clone search failed or was cut short."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .detector import (
    DEFAULT_MIN_LINES,
    DEFAULT_WINDOW_TOKENS,
    ClonePair,
    DuplicationReport,
    _aggregate,
    _content_key,
    _finalize_pairs,
    _read_source,
)
from .limits import DuplicationLimits
from .token_entry import _nloc

SEARCH_FAILED = "Duplicate search failed, so duplicate findings are missing. The next run tries again."
SEARCH_FAILED_KEPT = (
    "Duplicate search failed, so duplicate findings are the last search's, for files that did "
    "not change since. The next run tries again."
)
LAST_SEARCH_CUT = "That search had stopped at its time limit, so some can be missing."
SEARCH_CUT = (
    "Duplicate search stopped at its time limit, so its result is partial: some duplicate "
    "findings can be missing."
)


def last_search(
    parsed_files: Iterable[Any],
    git_meta_map: dict[str, dict[str, Any]] | None,
    cache_dir: Path,
    *,
    source_reader: Any | None = None,
) -> tuple[DuplicationReport, str] | None:
    """The pairs the last search stored between files that hold the bytes it read,
    and what to say of them.

    A pair with an edited file is left out: its stored lines may point elsewhere
    now. ``None`` when no stored search can be read. The report has no
    diagnostics, which says that this run did not search.
    """
    from repowise.core.ingestion.parser import grammar_tag_for

    from .pair_index import load_pair_index

    index = load_pair_index(cache_dir, DEFAULT_WINDOW_TOKENS, DuplicationLimits())
    if index is None:
        return None
    same: dict[str, Any] = {}
    nloc: dict[str, int] = {}
    for pf in parsed_files:
        path = pf.file_info.path
        if path not in index.files:
            continue
        source = _read_source(pf.file_info.abs_path, source_reader)
        if source is None:
            continue
        if _content_key(source, grammar_tag_for(pf.file_info.language, path)) == index.files[path]:
            same[path] = pf
            nloc[path] = _nloc(source)

    merged = [
        ClonePair(a, b, a_start, a_end, b_start, b_end, tokens)
        for a, b, rows in sorted(
            (index.paths[i], index.paths[j], rows) for (i, j), rows in index.merged.items()
        )
        if a in same and b in same
        for a_start, a_end, b_start, b_end, tokens in rows
    ]
    pairs = _finalize_pairs(merged, DEFAULT_MIN_LINES, git_meta_map or {}, same, source_reader)
    by_file, duplication_pct = _aggregate(pairs, nloc)
    report = DuplicationReport(pairs=pairs, duplication_pct=duplication_pct, pairs_by_file=by_file)
    return report, f"{SEARCH_FAILED_KEPT} {LAST_SEARCH_CUT}" if index.timed_out else SEARCH_FAILED_KEPT
