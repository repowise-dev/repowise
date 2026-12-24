"""The entry list as the index stores it, in ``kg_project_meta.entry_candidates_json``.

``{"version": 1, "counts": {kind: n}, "entries": [...]}``. The column held a
plain list of paths before, and holds ``[]`` until a list is written: both read
as None, "not computed", which is not the same as an empty list.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from .model import Entry, EntryList

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

ENTRY_LIST_VERSION = 1
#: Most entries stored. The cut takes the last kinds first; ``counts`` keeps the full numbers.
MAX_STORED = 5000

_FIELDS = ("kind", "name", "node", "file", "line", "program", "source")


def dump_entries(listed: EntryList) -> str:
    return json.dumps(
        {
            "version": ENTRY_LIST_VERSION,
            "counts": dict(listed.counts),
            "entries": [{k: getattr(e, k) for k in _FIELDS} for e in listed.entries[:MAX_STORED]],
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
