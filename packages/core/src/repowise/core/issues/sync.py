"""Run an ``issue-source`` against a local index: ask about the defect window, store, re-walk.

The host side of the seam for a checkout repowise indexed. A host without a
checkout (a server that keeps only the index) fetches on its own and calls
:func:`~repowise.core.persistence.crud.issue_links.store_issue_links` itself.
A host indexing a checkout that has no index yet fetches with
:func:`fetch_issue_links` and passes the result to ``run_pipeline``, which
counts the links in the walk and stores them with the rest of the index.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from repowise.core.evidence.sources import FetchOutcome

from .sources import (
    DEFECT_TYPES,
    IssueCommit,
    IssueRequest,
    IssueSource,
    StoredLink,
    run_issue_fetch,
)

if TYPE_CHECKING:
    from repowise.core.ingestion.git_indexer.prior_defects import TrackerFixes

logger = structlog.get_logger(__name__)

__all__ = [
    "FetchedIssueLinks",
    "fetch_issue_links",
    "fetched_tracker_fixes",
    "issue_request",
    "store_fetched_issue_links",
    "stored_tracker_fixes",
    "sync_issues",
]


@dataclass(frozen=True)
class FetchedIssueLinks:
    """One source's checked links, held in memory until the index that stores them exists."""

    source: str
    links: tuple[StoredLink, ...]
    #: The commits a complete fetch asked about, so storing drops this source's
    #: links on them that it no longer returns. None for a partial fetch.
    covered: tuple[str, ...] | None


def issue_request(
    repo_path: str | Path,
    repository_id: str,
    *,
    repository_name: str = "",
    settings: Mapping[str, Any] | None = None,
    credentials: Any = None,
    deadline: float | None = None,
) -> IssueRequest:
    """The request for *repo_path*: every commit the fix walk reads, with its change number.

    A host with a time budget passes *deadline* (``time.monotonic()`` plus the
    budget) so the source stops sending once the host stops waiting.
    """
    from repowise.core.forges.changes import change_number
    from repowise.core.forges.detect import read_remote_ref
    from repowise.core.ingestion.git_indexer import GitIndexer

    indexer = GitIndexer(repo_path, read_only=True)
    commits = [
        IssueCommit(sha, subject, body, change_number(subject, body, indexer.forge))
        for sha, subject, body in indexer.fix_window_commits()
    ]
    return IssueRequest(
        repository_id=repository_id,
        repository_name=repository_name,
        commits=commits,
        remote=read_remote_ref(repo_path),
        settings=dict(settings or {}),
        credentials=credentials,
        deadline=deadline,
    )


async def fetch_issue_links(
    repo_path: str | Path,
    source: IssueSource,
    *,
    repository_id: str = "",
    repository_name: str = "",
    settings: Mapping[str, Any] | None = None,
    credentials: Any = None,
) -> tuple[FetchOutcome, FetchedIssueLinks]:
    """Fetch *source*'s links for the defect window without storing them.

    For a host that fetches away from its store, or before one exists. With
    no index yet, pass the links to ``run_pipeline(issue_links=...)`` and
    leave *repository_id* empty, since no repository row exists. Into an
    index that exists, store them with :func:`store_fetched_issue_links`. A
    failed fetch keeps the links it read before failing, as a partial fetch.
    *credentials* are keyed by setting key, as :func:`sync_issues` takes them.
    The fetch holds the event loop as :func:`run_issue_fetch` does, so an
    async host that must stay responsive runs this in a thread of its own.
    """
    request = await asyncio.to_thread(
        issue_request,
        repo_path,
        repository_id,
        repository_name=repository_name,
        settings=settings,
        credentials=credentials,
    )
    held: list[FetchedIssueLinks] = []

    async def _hold(links: list[StoredLink], complete: bool) -> dict[str, Any]:
        covered = tuple(c.sha for c in request.commits) if complete else None
        held.append(FetchedIssueLinks(source.name, tuple(links), covered))
        return {
            "stored": len(links),
            "defect_links": sum(link.type in DEFECT_TYPES for link in links),
        }

    outcome = await run_issue_fetch(source, request, _hold)
    return outcome, held[0] if held else FetchedIssueLinks(source.name, (), None)


def fetched_tracker_fixes(
    fetched: Iterable[FetchedIssueLinks], base: TrackerFixes | None = None
) -> TrackerFixes:
    """*base* (the stored tracker fixes) with every bug or incident link in *fetched* added.

    Ceiling: a stored bug link that a complete fetch no longer returns still
    counts in this walk, and storing the fetch then removes it. A host passes
    fetched links only to an index with no store, where there is none.
    """
    keys: dict[str, set[str]] = {sha: set(found) for sha, found in (base or {}).items()}
    # The last source to name a (commit, issue) decides its type, as storing does.
    latest = {(link.sha, link.key): link.type for batch in fetched for link in batch.links}
    for (sha, key), kind in latest.items():
        if kind in DEFECT_TYPES:
            keys.setdefault(sha, set()).add(key)
    return {sha: frozenset(found) for sha, found in keys.items()}


async def sync_issues(
    session: Any,
    repository_id: str,
    repo_path: str | Path,
    source: IssueSource,
    *,
    repository_name: str = "",
    settings: Mapping[str, Any] | None = None,
    credentials: Any = None,
) -> FetchOutcome:
    """Fetch *source*'s links for the defect window and store them in *session*.

    When a bug or incident link came or went on a commit the index already
    holds, the next ``repowise update`` re-reads git history once, so its fix
    counts match a fresh index; links on newer commits ride the update itself.
    The caller commits *session*.
    """
    from repowise.core.persistence.crud.issue_links import store_issue_links

    request = await asyncio.to_thread(
        issue_request,
        repo_path,
        repository_id,
        repository_name=repository_name,
        settings=settings,
        credentials=credentials,
    )
    covered = [c.sha for c in request.commits]

    async def _store(links: list[StoredLink], complete: bool) -> dict[str, Any]:
        return await store_issue_links(
            session,
            repository_id,
            links,
            source=source.name,
            covered_shas=covered if complete else None,
        )

    outcome = await run_issue_fetch(source, request, _store)
    changed = [sha for stored in outcome.stored for sha in stored.get("defect_changed", ())]
    await _reread_changed(session, repository_id, repo_path, changed)
    return outcome


async def store_fetched_issue_links(
    session: Any, repository_id: str, repo_path: str | Path, fetched: FetchedIssueLinks
) -> dict[str, Any]:
    """Store links :func:`fetch_issue_links` held, as :func:`sync_issues` stores its own fetch.

    Returns what ``store_issue_links`` returned. The caller commits *session*.
    """
    from repowise.core.persistence.crud.issue_links import store_issue_links

    stored = await store_issue_links(
        session,
        repository_id,
        fetched.links,
        source=fetched.source,
        covered_shas=fetched.covered,
    )
    await _reread_changed(session, repository_id, repo_path, stored["defect_changed"])
    return stored


async def _reread_changed(
    session: Any, repository_id: str, repo_path: str | Path, changed: list[str]
) -> None:
    """After a store moved what counts as a fix on *changed*, have the index read it again."""
    if changed:
        from repowise.core.changes.collect import forget_kept_outcomes

        # What counts as a fix moved with HEAD in place: kept outcomes reread.
        await forget_kept_outcomes(session, repository_id)
    if changed and await _any_indexed(session, repository_id, repo_path, changed):
        from repowise.core.ingestion.git_indexer import (
            GIT_HISTORY_ISSUE_LINKS_REWALK,
            request_history_rewalk,
        )

        request_history_rewalk(repo_path, GIT_HISTORY_ISSUE_LINKS_REWALK)


async def _any_indexed(
    session: Any, repository_id: str, repo_path: str | Path, shas: list[str]
) -> bool:
    """Whether any of *shas* is in the indexed commit's history; True when that is unknown."""
    from repowise.core.persistence.models import Repository

    repo_row = await session.get(Repository, repository_id)
    head = getattr(repo_row, "head_commit", None)
    if not head:
        return True
    return await asyncio.to_thread(_reachable_any, repo_path, head, shas)


def _reachable_any(repo_path: str | Path, head: str, shas: list[str]) -> bool:
    from repowise.core.git_repo import Repo

    try:
        repo = Repo(repo_path, search_parent_directories=True)
    except Exception:
        return True
    try:
        for sha in shas:
            try:
                repo.git.merge_base("--is-ancestor", sha, head)
                return True
            except Exception:
                continue
        return False
    finally:
        with contextlib.suppress(Exception):
            repo.close()


async def stored_tracker_fixes(repo_path: str | Path) -> TrackerFixes:
    """The tracker fixes stored in *repo_path*'s index, read before a git walk.

    Empty when there is no index, no repository row or no ``issue_links``
    table yet: the walk then counts exactly what the git rule finds.
    """
    from repowise.core.persistence.database import (
        create_engine,
        create_session_factory,
        get_session,
        has_db_store,
        resolve_db_url,
    )

    root = Path(repo_path)
    if not has_db_store(root):
        return {}
    url = resolve_db_url(root)
    # A configured SQLite file that does not exist yet stays that way: opening
    # it would create the store a dry run or a first index has not written.
    if url.startswith("sqlite") and not Path(url.split(":///", 1)[-1]).is_file():
        return {}
    engine = create_engine(url)
    try:
        from repowise.core.persistence.crud import get_repository_by_path
        from repowise.core.persistence.crud.issue_links import load_tracker_fixes

        async with get_session(create_session_factory(engine)) as session:
            # The lookup every reader shares, so a moved checkout still finds its row.
            repo = await get_repository_by_path(session, str(root))
            if repo is None:
                return {}
            return await load_tracker_fixes(session, repo.id)
    except Exception as exc:
        # An index older than the table, or a locked store: count by git alone.
        logger.warning("stored_tracker_fixes_failed", error=type(exc).__name__)
        return {}
    finally:
        await engine.dispose()
