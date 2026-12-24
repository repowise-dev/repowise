"""What a docs update stored in the index before its documentation was written.

The index is committed first. If the run stops after that, the store is ahead of
everything ``state.json`` says is done, and what moved it can be undone: a reset
or a revert, a restored file, a removed exclude pattern. No commit range and no
fingerprint then names the rows and pages that have to follow, so this record
does. It is written before the index and dropped when a docs update finishes; an
index-only update settles its half. A state without it is not ahead.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

_KEY = "index_ahead"


@dataclass(frozen=True)
class IndexAhead:
    """Files to treat as changed, and the config hashes the index was written with."""

    paths: list[str] = field(default_factory=list)
    config: dict[str, str] = field(default_factory=dict)


def read_index_ahead(state: dict[str, Any], *, docs: bool) -> IndexAhead | None:
    """The record a run must still act on: a docs run any, an index-only one if unsettled."""
    record = state.get(_KEY)
    if not isinstance(record, dict) or (record.get("settled") and not docs):
        return None
    paths, config = record.get("paths"), record.get("config")
    return IndexAhead(
        [path for path in paths if isinstance(path, str)] if isinstance(paths, list) else [],
        dict(config) if isinstance(config, dict) else {},
    )


def record_index_ahead(
    state: dict[str, Any], file_diffs: Iterable[Any], config: dict[str, str]
) -> None:
    """Name what the index is about to be written from, on top of an earlier record."""
    earlier = read_index_ahead(state, docs=True) or IndexAhead()
    paths = {path for diff in file_diffs for path in (diff.path, diff.old_path) if path}
    state[_KEY] = {
        "paths": sorted(paths.union(earlier.paths)),
        # Two stopped runs with different settings: the empty hash always reads as changed.
        "config": {
            area: value if earlier.config.get(area, value) == value else ""
            for area, value in config.items()
        },
    }


def settle_index_ahead(state: dict[str, Any]) -> None:
    """An index-only update re-read every named file: only the pages still follow."""
    if isinstance(state.get(_KEY), dict):
        state[_KEY] = {**state[_KEY], "settled": True}


def clear_index_ahead(state: dict[str, Any]) -> None:
    state.pop(_KEY, None)
