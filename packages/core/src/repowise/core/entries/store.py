"""The entry list as the index stores it, in ``kg_project_meta.entry_candidates_json``.

``{"version": 1, "counts": {kind: n}, "entries": [...]}``. The column held a
plain list of paths before, and holds ``[]`` until a list is written: both read
as None, "not computed", which is not the same as an empty list.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from .model import Entry, EntryList

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

ENTRY_LIST_VERSION = 1
#: Most entries stored. The largest kinds are cut; ``counts`` keeps the full numbers.
MAX_STORED = 5000

_FIELDS = ("kind", "name", "node", "file", "line", "program", "source")


def _cut(entries: Sequence[Entry], limit: int) -> list[Entry]:
    """At most *limit* entries: the largest kinds give way, so a kind with few keeps all."""
    if len(entries) <= limit:
        return list(entries)
    share: dict[str, int] = {}
    left = limit
    sizes = sorted(Counter(e.kind for e in entries).items(), key=lambda kv: (kv[1], kv[0]))
    for i, (kind, size) in enumerate(sizes):
        share[kind] = min(size, left // (len(sizes) - i))
        left -= share[kind]
    seen: Counter[str] = Counter()
    kept = []
    for entry in entries:
        seen[entry.kind] += 1
        if seen[entry.kind] <= share[entry.kind]:
            kept.append(entry)
    return kept


def dump_entries(listed: EntryList) -> str:
    return json.dumps(
        {
            "version": ENTRY_LIST_VERSION,
            "counts": dict(listed.counts),
            "entries": [
                {k: getattr(e, k) for k in _FIELDS} for e in _cut(listed.entries, MAX_STORED)
            ],
        }
    )


def parse_entries(text: str | None) -> EntryList | None:
    """The stored list, or None when this version did not write one."""
    data: Any = json.loads(text) if text else None
    if not isinstance(data, dict) or data.get("version") != ENTRY_LIST_VERSION:
        return None
    return EntryList(tuple(Entry(**e) for e in data["entries"]), data["counts"])


async def load_entries(session: AsyncSession, repo_id: str) -> EntryList | None:
    """The repository's stored entries, or None when they were not computed yet."""
    from repowise.core.persistence.crud import get_kg_project_meta

    meta = await get_kg_project_meta(session, repo_id)
    return parse_entries(meta.entry_candidates_json) if meta is not None else None


async def save_entries(session: AsyncSession, repo_id: str, listed: EntryList) -> None:
    from repowise.core.persistence.crud import upsert_kg_project_meta

    await upsert_kg_project_meta(session, repo_id, entry_candidates_json=dump_entries(listed))
