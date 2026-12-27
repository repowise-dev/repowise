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
#: Settings the index does not depend on: undoing one must not pay for every page again.
_PAGE_AREAS = frozenset({"generation", "state_only"})


@dataclass(frozen=True)
class IndexAhead:
    """Files to treat as changed, and the config hashes the index was written with."""

    paths: list[str] = field(default_factory=list)
    config: dict[str, Any] = field(default_factory=dict)

    def undone(self, config: dict[str, str]) -> set[str]:
        """The settings areas the index holds with other values than *config*'s."""
        return {area for area, value in self.config.items() if config.get(area) != value}


_UNREADABLE = IndexAhead(config={"traversal": "", "generation": ""})


def read_index_ahead(state: dict[str, Any], *, docs: bool) -> IndexAhead | None:
    """The record a run must still act on: a docs run any, an index-only one if unsettled.

    One that cannot be read whole names no files to trust, so it reads as written
    with other settings, which re-reads every file.
    """
    if _KEY not in state:
        return None
    record = state[_KEY] if isinstance(state[_KEY], dict) else {}
    if record.get("settled") is True and not docs:
        return None
    paths, config = record.get("paths"), record.get("config")
    if not isinstance(config, dict) or not config:
        return _UNREADABLE
    if not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
        return _UNREADABLE
    return IndexAhead(list(paths), dict(config))


def record_index_ahead(
    state: dict[str, Any], file_diffs: Iterable[Any], config: dict[str, str]
) -> None:
    """Name what the index is about to be written from, on top of an earlier record."""
    earlier = read_index_ahead(state, docs=True)
    paths = {path for diff in file_diffs for path in (diff.path, diff.old_path) if path}
    state[_KEY] = {
        "paths": sorted(paths.union(earlier.paths if earlier else ())),
        # Two stopped runs with different settings: the empty hash always reads as changed.
        "config": {
            area: value if earlier is None or earlier.config.get(area) == value else ""
            for area, value in config.items()
            if area not in _PAGE_AREAS
        },
    }


def settle_index_ahead(state: dict[str, Any]) -> None:
    """An index-only update re-read every named file: only the pages still follow."""
    if _KEY in state:
        record = state[_KEY] if isinstance(state[_KEY], dict) else {}
        state[_KEY] = {**record, "settled": True}


def carry_index_ahead(state: dict[str, Any], prior_state: dict[str, Any]) -> None:
    """A full index that left the pages alone settles *prior_state*'s record in *state*."""
    if _KEY in prior_state:
        state[_KEY] = prior_state[_KEY]
        settle_index_ahead(state)


def clear_index_ahead(state: dict[str, Any]) -> None:
    state.pop(_KEY, None)
