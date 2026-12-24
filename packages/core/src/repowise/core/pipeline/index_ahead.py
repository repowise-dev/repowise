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
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_KEY = "index_ahead"
#: Settings the index does not depend on: undoing one must not pay for every page again.
_PAGE_AREAS = frozenset({"generation", "state_only"})


@dataclass(frozen=True)
class IndexAhead:
    """Files to treat as changed, and the config hashes the index was written with."""

    paths: list[str] = field(default_factory=list)
    config: dict[str, Any] = field(default_factory=dict)
    #: New path to old, oldest first: rows a person made were moved along.
    renames: dict[str, str] = field(default_factory=dict)
    #: When the first run that never finished began writing; None once settled.
    since: datetime | None = None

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
    renames = record.get("renames")
    return IndexAhead(
        list(paths),
        dict(config),
        dict(renames) if isinstance(renames, dict) else {},
        _moment(record.get("since")),
    )


def _moment(text: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def record_index_ahead(
    state: dict[str, Any], file_diffs: Iterable[Any], config: dict[str, str]
) -> None:
    """Name what the index is about to be written from, on top of an earlier record."""
    earlier = read_index_ahead(state, docs=True)
    file_diffs = list(file_diffs)
    paths = {path for diff in file_diffs for path in (diff.path, diff.old_path) if path}
    renames = {diff.path: diff.old_path for diff in file_diffs if diff.status == "renamed"}
    since = (earlier.since if earlier else None) or datetime.now(UTC)
    state[_KEY] = {
        "paths": sorted(paths.union(earlier.paths if earlier else ())),
        # Two stopped runs with different settings: the empty hash always reads as changed.
        "config": {
            area: value if earlier is None or earlier.config.get(area) == value else ""
            for area, value in config.items()
            if area not in _PAGE_AREAS
        },
        "renames": {**(earlier.renames if earlier else {}), **renames},
        "since": since.isoformat(),
    }


def settle_index_ahead(state: dict[str, Any]) -> None:
    """An index-only update re-read every named file: only the pages still follow."""
    if _KEY in state:
        record = state[_KEY] if isinstance(state[_KEY], dict) else {}
        state[_KEY] = {**record, "settled": True, "since": None}


def follow_renames_back(diffs: list[Any], ahead: IndexAhead, repo_path: Path) -> list[Any]:
    """*diffs* with each recorded rename whose new path is gone turned into the way back.

    The stopped run moved coverage and triaged findings to the new path, and only
    a rename takes them on: to the first name if that file is back, else to the
    name git now gives it. Ceiling: in that second case the first name's page
    loses its redirect, as one diff holds one old path.
    """
    by_path = {diff.path: diff for diff in diffs}
    renamed = {diff.old_path: diff.path for diff in diffs if diff.status == "renamed"}
    # The newest first: it is where the rows are.
    for new, first in reversed(list(ahead.renames.items())):
        if (repo_path / new).is_file():
            continue
        name, seen = first, {new}
        while name in ahead.renames and name not in seen and not (repo_path / name).is_file():
            seen.add(name)
            name = ahead.renames[name]
        now = name if (repo_path / name).is_file() else renamed.get(name)
        target = by_path.get(now) if now else None
        if target is None or target.old_path in ahead.renames:
            continue
        by_path[target.path] = replace(target, status="renamed", old_path=new)
        gone = by_path.get(new)
        if gone is not None and gone.status == "deleted":
            del by_path[new]
        if target.status == "renamed" and target.old_path and target.old_path != new:
            old = target.old_path
            by_path.setdefault(
                old,
                replace(
                    target,
                    path=old,
                    status="deleted",
                    old_path=old,
                    old_parsed=None,
                    new_parsed=None,
                    symbol_diff=None,
                ),
            )
    return list(by_path.values())


def clear_index_ahead(state: dict[str, Any]) -> None:
    state.pop(_KEY, None)
