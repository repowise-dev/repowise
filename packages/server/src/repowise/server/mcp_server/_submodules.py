"""Say when a path or a question names a git submodule the index skipped.

The traverser skips ``.gitmodules`` entries unless ``--include-submodules``,
so their code is absent from every store. Without this an agent reads the
absence as "no such code" and guesses another path. The list is the one the
last index wrote on the repository row (``crud.unindexed_submodules``).
"""

from __future__ import annotations

import logging
import re
from typing import Any

from repowise.core.persistence.crud import unindexed_submodules

_log = logging.getLogger(__name__)

#: Shorter basenames ("ui", "db") name too much else to match in prose.
_MIN_NAME = 3
#: Submodules one get_answer line names.
_NAMED_CAP = 3


#: Submodules get_overview lists; ``submodules_not_indexed_total`` counts the rest.
_OVERVIEW_CAP = 10


def overview_fields(repository: Any) -> dict[str, Any]:
    """get_overview's ``submodules_not_indexed`` block; empty when there are none."""
    skipped = unindexed_submodules(repository)
    if not skipped:
        return {}
    fields: dict[str, Any] = {
        "submodules_not_indexed": [
            {"path": s["path"], "url": s.get("url") or ""} for s in skipped[:_OVERVIEW_CAP]
        ]
    }
    if len(skipped) > _OVERVIEW_CAP:
        fields["submodules_not_indexed_total"] = len(skipped)
    return fields


def _described(submodule: dict[str, str]) -> str:
    url = submodule.get("url") or ""
    return f"{submodule['path']} ({url})" if url else submodule["path"]


def submodule_at(repository: Any, target: str) -> dict[str, str] | None:
    """The skipped submodule *target* is, sits under, or names by basename."""
    path = target.strip().replace("\\", "/").removeprefix("./").strip("/")
    if not path:
        return None
    for submodule in unindexed_submodules(repository):
        root = submodule["path"].strip("/")
        name = root.rsplit("/", 1)[-1]
        if path == root or path.startswith(root + "/") or (len(name) >= _MIN_NAME and path == name):
            return submodule
    return None


def submodule_miss(target: str, submodule: dict[str, str]) -> dict[str, Any]:
    """get_context's reply for a target inside a skipped submodule."""
    url = submodule.get("url") or ""
    where = f" ({url})" if url else ""
    return {
        "target": target,
        "error": f"{submodule['path']} is a git submodule{where} that is not indexed",
    }


def _named(name: str, text: str) -> bool:
    """*name* as a whole token of *text*: not inside a longer word or path."""
    return re.search(rf"(?<![\w./-]){re.escape(name)}(?![\w-]|\.\w)", text) is not None


def submodules_named_line(repository: Any, question: str) -> str | None:
    """One line naming the skipped submodules *question* mentions, or None."""
    text = question.lower()
    hits = []
    for submodule in unindexed_submodules(repository):
        root = submodule["path"].strip("/").lower()
        names = {root, root.rsplit("/", 1)[-1]}
        if any(len(name) >= _MIN_NAME and _named(name, text) for name in names):
            hits.append(submodule)
    if not hits:
        return None
    named = ", ".join(_described(s) for s in hits[:_NAMED_CAP])
    more = f" and {len(hits) - _NAMED_CAP} more" if len(hits) > _NAMED_CAP else ""
    verb = "is a git submodule" if len(hits) == 1 else "are git submodules"
    return f"{named}{more} {verb} that this index does not include."


async def attach_submodules_note(payload: dict[str, Any], repo: str | None, question: str) -> None:
    """Add ``submodules_note`` when *question* names a skipped submodule. Never raises."""
    if repo == "all" or payload.get("error"):
        return
    from repowise.core.persistence.database import get_session
    from repowise.server.mcp_server._helpers import _get_repo, _resolve_repo_context

    try:
        ctx = await _resolve_repo_context(repo)
        async with get_session(ctx.session_factory) as session:
            line = submodules_named_line(await _get_repo(session), question)
    except Exception:
        _log.debug("get_answer: submodule note skipped", exc_info=True)
        return
    if line:
        payload["submodules_note"] = line
