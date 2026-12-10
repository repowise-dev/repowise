"""/api/code-search — grep-style search over the code of every indexed repo.

``/api/search`` answers from the generated wiki; this answers from the
checked-out files, for a word, an identifier, a regular expression or a file
name, across every repository at once (or the ones named in ``repos``).
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import GitMetadata, GraphNode, Repository
from repowise.server.auth import Action, authorize_repo, checks_repo_access
from repowise.server.deps import (
    get_db_session,
    request_principal,
    resolve_session_factory,
    verify_api_key,
)
from repowise.server.routers._repo_listing import load_repositories
from repowise.server.schemas.code_search import (
    CodeSearchFileHit,
    CodeSearchLineMatch,
    CodeSearchRepoStatus,
    CodeSearchResponse,
)
from repowise.server.services.code_search import (
    FileHit,
    InvalidQueryError,
    RepoOutcome,
    SearchOptions,
    compile_matcher,
    env_timeout_seconds,
    is_git_checkout,
    search_repo,
)

router = APIRouter(
    prefix="/api/code-search",
    tags=["search"],
    dependencies=[Depends(verify_api_key)],
)

logger = logging.getLogger(__name__)

# Repositories searched at the same time: each is one git subprocess.
_CONCURRENCY = 4
_INDEX_LOOKUP_NOTICE = "could not read the index, so file links are hidden"


async def _indexed_paths(app_state, repo_id: str, paths: list[str]) -> set[str]:
    """Which of ``paths`` the file page can open (the indexer recorded them)."""
    if not paths:
        return set()
    found: set[str] = set()
    factory = resolve_session_factory(app_state, repo_id)
    async with get_session(factory) as session:
        for start in range(0, len(paths), 500):
            chunk = paths[start : start + 500]
            rows = await session.execute(
                select(GraphNode.node_id).where(
                    GraphNode.repository_id == repo_id,
                    GraphNode.node_type == "file",
                    GraphNode.node_id.in_(chunk),
                )
            )
            found.update(rows.scalars())
            rest = [p for p in chunk if p not in found]
            if rest:
                rows = await session.execute(
                    select(GitMetadata.file_path).where(
                        GitMetadata.repository_id == repo_id,
                        GitMetadata.file_path.in_(rest),
                    )
                )
                found.update(rows.scalars())
    return found


async def _indexed_or_notice(
    app_state, repo: Repository, hits: list[FileHit], outcome: RepoOutcome
) -> set[str]:
    """``_indexed_paths``, or none on a failed lookup, said on the repo's status.

    The hits still stand; only their links to the file page cannot be offered.
    A failure must not read as "not indexed".
    """
    try:
        return await _indexed_paths(app_state, repo.id, [h.file_path for h in hits])
    except Exception:
        logger.warning("code search: index lookup failed for repo %s", repo.id, exc_info=True)
        outcome.notice = "; ".join(filter(None, (outcome.notice, _INDEX_LOOKUP_NOTICE)))
        return set()


def _select_targets(
    all_repos: list[Repository], indexed_ids: set[str], repos: str | None, principal
) -> list[Repository]:
    """Indexed repos with a checkout, narrowed to ``repos`` and the caller's scope."""
    wanted = {r.strip() for r in (repos or "").split(",") if r.strip()}
    scoped = principal is not None and checks_repo_access(principal)

    def keep(repo: Repository) -> bool:
        if repo.id not in indexed_ids or not repo.local_path:
            return False
        if wanted and repo.id not in wanted and repo.name not in wanted:
            return False
        return not scoped or authorize_repo(principal, (repo.id, repo.name), Action.READ)

    return sorted(filter(keep, all_repos), key=lambda r: (r.name or "").casefold())


def _check_query(opts: SearchOptions, targets: list[Repository]) -> None:
    """400 on a malformed regex that no git checkout will get to judge.

    Path mode always matches with Python's ``re``, as does a content search of
    checkouts without git; with nothing to search git never sees the query. A
    content search with at least one git checkout leaves it to git (PCRE): a
    checkout without git that cannot read it reports that on its own status.
    """
    if opts.mode == "content" and any(is_git_checkout(Path(r.local_path)) for r in targets):
        return
    try:
        compile_matcher(opts)
    except InvalidQueryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def _search_all(
    targets: list[Repository], opts: SearchOptions, deadline: float
) -> list[RepoOutcome]:
    """Search every target, at most ``_CONCURRENCY`` at once.

    A malformed query is a 400; any other failure is that repo's ``error``.
    """
    semaphore = asyncio.Semaphore(_CONCURRENCY)

    async def run(repo: Repository) -> RepoOutcome:
        async with semaphore:
            return await search_repo(Path(repo.local_path), opts, deadline)

    raw = await asyncio.gather(*(run(r) for r in targets), return_exceptions=True)
    bad_query = next((o for o in raw if isinstance(o, InvalidQueryError)), None)
    if bad_query is not None:
        raise HTTPException(status_code=400, detail=str(bad_query))
    return [
        RepoOutcome(error=f"{type(o).__name__}: {o}"[:300]) if isinstance(o, BaseException) else o
        for o in raw
    ]


def _repo_status(repo: Repository, outcome: RepoOutcome) -> CodeSearchRepoStatus:
    return CodeSearchRepoStatus(
        repo_id=repo.id,
        repo_name=repo.name,
        files=len(outcome.hits),
        matches=outcome.match_count if outcome.hits else 0,
        truncated=outcome.truncated,
        error=outcome.error,
        notice=outcome.notice,
    )


def _file_hit(repo: Repository, hit: FileHit, indexed: set[str]) -> CodeSearchFileHit:
    return CodeSearchFileHit(
        repo_id=repo.id,
        repo_name=repo.name,
        file_path=hit.file_path,
        indexed=hit.file_path in indexed,
        path_ranges=hit.path_ranges,
        matches=[CodeSearchLineMatch(line=n, text=t, ranges=r) for n, t, r in hit.lines],
        match_count=hit.match_count,
        more_matches=hit.more_lines,
    )


async def _assemble(
    app_state, targets: list[Repository], outcomes: list[RepoOutcome], limit: int
) -> tuple[list[CodeSearchFileHit], list[CodeSearchRepoStatus], bool]:
    """Results in repository order up to ``limit`` files, a status per repo,
    and whether any cap cut the answer."""
    results: list[CodeSearchFileHit] = []
    truncated = any(o.truncated for o in outcomes)
    for repo, outcome in zip(targets, outcomes, strict=True):
        room = limit - len(results)
        truncated = truncated or len(outcome.hits) > max(room, 0)
        hits = outcome.hits[: max(room, 0)]
        if not hits:
            continue
        indexed = await _indexed_or_notice(app_state, repo, hits, outcome)
        results.extend(_file_hit(repo, hit, indexed) for hit in hits)
    # After the lookups: a failed one adds its notice to the repo's status.
    statuses = [_repo_status(repo, o) for repo, o in zip(targets, outcomes, strict=True)]
    return results, statuses, truncated


@router.get("", response_model=CodeSearchResponse)
async def code_search(
    request: Request,
    q: str = Query(..., min_length=1, max_length=500, description="Text, regex or file name"),
    mode: Literal["content", "path"] = Query(
        "content", description="content: search inside files; path: search file names"
    ),
    regex: bool = Query(False, description="Read the query as a regular expression"),
    case_sensitive: bool = Query(False),
    whole_word: bool = Query(False),
    path_glob: str | None = Query(
        None, max_length=300, description="Only paths matching this glob, e.g. *.py or src/**"
    ),
    repos: str | None = Query(
        None, description="Comma-separated repository ids or names; omit for every repo"
    ),
    limit: int = Query(100, ge=1, le=500, description="Maximum files returned"),
    max_lines_per_file: int = Query(10, ge=1, le=100),
    session: AsyncSession = Depends(get_db_session),
) -> CodeSearchResponse:
    """Search the checked-out source of every indexed repository.

    Tracked files only in a git checkout (``git grep`` / ``git ls-files``),
    with the repo's exclusion rules and credential files left out. Results
    are grouped by file, ordered by repository then path; ``truncated`` says
    a cap or the time budget cut the answer short.
    """
    started = time.monotonic()
    app_state = request.app.state
    all_repos, indexed_ids = await load_repositories(
        session, getattr(app_state, "workspace_sessions", {}) or {}
    )
    targets = _select_targets(all_repos, indexed_ids, repos, request_principal(request))
    opts = SearchOptions(
        query=q,
        mode=mode,
        regex=regex,
        case_sensitive=case_sensitive,
        whole_word=whole_word,
        path_glob=path_glob or None,
        max_files=limit,
        max_lines_per_file=max_lines_per_file,
    )
    _check_query(opts, targets)
    outcomes = await _search_all(targets, opts, started + env_timeout_seconds())
    results, statuses, truncated = await _assemble(app_state, targets, outcomes, limit)

    return CodeSearchResponse(
        query=q,
        mode=mode,
        results=results,
        repos=statuses,
        total_files=len(results),
        total_matches=sum(r.match_count or 1 for r in results),
        truncated=truncated,
        elapsed_ms=int((time.monotonic() - started) * 1000),
    )
