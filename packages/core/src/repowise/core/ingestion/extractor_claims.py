"""Which document extractor handled each extension when the index was last written.

An index records the extractor set it was built with in ``state.json``. When the
set moves (a plugin installed, removed or upgraded), the files of the affected
extensions are unchanged in git, so the commit diff alone never reprocesses them.
:class:`ClaimChanges` names the moved extensions and
:meth:`~repowise.core.ingestion.change_detector.ChangeDetector.with_claim_changes`
turns them into file diffs every incremental update path shares.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import structlog

_log = structlog.get_logger(__name__)

#:``state.json`` key: ``{extension: [extractor name, version]}`` at the last index.
EXTRACTOR_CLAIMS_KEY = "document_extractor_claims"

Claims = dict[str, tuple[str, str]]


@dataclass(frozen=True)
class ClaimChanges:
    """Extensions whose owning extractor moved since the stored stamp."""

    #: Claimed now and not before: their files enter the index.
    claimed: frozenset[str] = frozenset()
    #: Claimed before and now, by another extractor or version: re-extracted.
    reclaimed: frozenset[str] = frozenset()
    #: Claimed before and not now: their files leave the index.
    released: frozenset[str] = frozenset()

    @property
    def extensions(self) -> frozenset[str]:
        return self.claimed | self.reclaimed | self.released

    def __bool__(self) -> bool:
        return bool(self.extensions)


def current_extractor_claims() -> Claims:
    """``{extension: (name, version)}`` for every extension an extractor handles now."""
    from .document_extractors import _extension_claims, document_extractor_claims

    impls = _extension_claims()
    return {
        extension: (name, impls[extension][1].version)
        for extension, name in sorted(document_extractor_claims().items())
    }


def stamp_extractor_claims(state: dict[str, Any]) -> None:
    """Record the running extractor set in *state*; call only after a clean persist."""
    state[EXTRACTOR_CLAIMS_KEY] = {
        extension: list(owner) for extension, owner in current_extractor_claims().items()
    }


def _stored_claims(state: Mapping[str, Any]) -> Claims | None:
    """The stamp in *state*, or ``None`` for an index written before the stamp."""
    stored = state.get(EXTRACTOR_CLAIMS_KEY)
    if not isinstance(stored, dict):
        return None
    claims: Claims = {}
    for extension, owner in stored.items():
        if isinstance(owner, (list, tuple)) and len(owner) == 2:
            claims[str(extension)] = (str(owner[0]), str(owner[1]))
    return claims


def compare_claims(stored: Mapping[str, tuple[str, str]], current: Claims) -> ClaimChanges:
    """The extensions that entered, moved owner or version, or left."""
    return ClaimChanges(
        claimed=frozenset(current.keys() - stored.keys()),
        reclaimed=frozenset(
            ext for ext in current.keys() & stored.keys() if current[ext] != stored[ext]
        ),
        released=frozenset(stored.keys() - current.keys()),
    )


def extractor_claims_moved(state: Mapping[str, Any]) -> bool:
    """Whether the extractor set may differ from the stamp: offline, no file reads.

    An unstamped index reads as moved only while some extractor is installed;
    :func:`resolve_claim_changes` then settles what that index already holds.
    """
    stored = _stored_claims(state)
    current = current_extractor_claims()
    if stored is None:
        return bool(current)
    return stored != current


async def resolve_claim_changes(repo_path: Path, state: Mapping[str, Any]) -> ClaimChanges:
    """The claim changes this update owes the index at *repo_path*.

    An index written before the stamp existed records no extractor set. With no
    extractor installed there is nothing to owe. Otherwise an extension the index
    already holds files of is taken as handled by its current extractor (that
    index was built, or last updated, with the plugin in place), and an extension
    with no indexed file is newly claimed. So a plugin installed after an
    unstamped index is picked up, and one that was already there costs no
    re-extraction. Ceiling: an unstamped index cannot show a removal, since
    nothing records an extension no extractor claims now; its rows stay until
    ``init``. Every index this build writes is stamped, so that case ends with
    the first update or init after upgrading.
    """
    current = current_extractor_claims()
    stored = _stored_claims(state)
    if stored is None:
        if not current:
            return ClaimChanges()
        try:
            indexed = await _indexed_extensions(repo_path, current)
        except Exception:
            # Unreadable store: re-adding the claimed files is the safe side,
            # and extraction reads its cache for any file already converted.
            _log.debug("extractor_claims_inference_failed", exc_info=True)
            indexed = set()
        stored = {ext: owner for ext, owner in current.items() if ext in indexed}
    return compare_claims(stored, current)


async def _indexed_extensions(repo_path: Path, extensions: Iterable[str]) -> set[str]:
    """The *extensions* the stored graph holds at least one file node for."""
    from sqlalchemy import func, select

    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import get_repository_by_path
    from repowise.core.persistence.database import has_db_store, resolve_db_url
    from repowise.core.persistence.models import GraphNode

    if not has_db_store(repo_path):
        return set()
    engine = create_engine(resolve_db_url(repo_path))
    found: set[str] = set()
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            if repo is None:
                return found
            for extension in extensions:
                hit = await session.scalar(
                    select(GraphNode.id)
                    .where(
                        GraphNode.repository_id == repo.id,
                        GraphNode.node_type == "file",
                        func.lower(GraphNode.node_id).endswith(extension, autoescape=True),
                    )
                    .limit(1)
                )
                if hit is not None:
                    found.add(extension)
    finally:
        await engine.dispose()
    return found
