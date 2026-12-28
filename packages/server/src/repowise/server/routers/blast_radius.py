"""/api/repos/{repo_id}/blast-radius — PR blast radius analysis endpoint."""

from __future__ import annotations

import asyncio
import logging
import os
from collections import Counter
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core import git_refs
from repowise.core.analysis.change_candidates import (
    ChangeCandidate,
    UnknownChangeError,
    change_identity,
    change_request_ref,
    change_revspec,
    deleted_files,
    is_change_request,
    list_change_candidates,
    resolve_change_files,
    resolve_change_request,
)
from repowise.core.analysis.pr_blast import PRBlastRadiusAnalyzer, run_commands
from repowise.core.persistence import crud
from repowise.core.persistence.database import get_session
from repowise.core.persistence.index_cache import IndexStampCache
from repowise.server.auth import read_route
from repowise.server.deps import get_db_session, resolve_request_session_factory, verify_api_key
from repowise.server.managed_checkout import ManagedCheckoutError, fetch_ref, is_managed_checkout
from repowise.server.review_markdown import render_change_markdown
from repowise.server.schemas import BlastRadiusRequest, BlastRadiusResponse
from repowise.server.schemas.blast_radius import (
    ChangeBlastRadiusRequest,
    ChangeBlastRadiusResponse,
    ChangeCandidatesResponse,
    ChangeHealthCheckRequest,
    ChangeHealthCheckResponse,
    ChangeReview,
    ChangeReviewRequest,
    ChangeReviewResponse,
)

if TYPE_CHECKING:
    from repowise.core.analysis.change_health.check import HealthCheck

#: Changed paths analyzed per change. A long-lived branch can touch thousands;
#: past this the picture is the whole repository and the response says so.
MAX_CHANGED_FILES = 400

#: How far the Review page looks on arrival; the change listing warms this depth.
DEFAULT_DEPTH = 3

#: Co-change pairs, recommended tests and per-file test rows a change reply
#: lists, strongest first; the rest are counted. A long branch holds hundreds
#: to thousands of each.
_LIST_ROWS = 100
#: Changed files named per recommended test, with the evidence for each.
_PER_TEST = 10

log = logging.getLogger(__name__)

#: Change analyses kept per (database, repository, index state, analyzed paths,
#: depth), as futures so a request that arrives while the same analysis runs
#: waits for it instead of running it again. The analysis reads the index and
#: the path list; the one checkout fact it adds (whether coverage is stale
#: against the working tree) can lag until the next index run. Ceiling: one
#: process; a host with several workers caches per head sha itself.
_ANALYSES = IndexStampCache(16)
#: Change reviews (score and tests) kept per (database, repository, index
#: state, change), the same way. A commit is keyed by its sha and a branch by
#: its tip and base commits, so a moved branch is reviewed again; uncommitted
#: work moves under any key and is never kept.
_REVIEWS = IndexStampCache(16)
#: Warm-up tasks in flight by (repository, change), held so they are not
#: collected mid-run and so a page refreshed while one runs starts no second.
_WARMING: dict[tuple[str, str, int], asyncio.Task[None]] = {}
#: Checkout folders git has confirmed are inside a work tree. A folder that is
#: copied without its ``.git`` (or never had one) is not a checkout, though it
#: exists. Only a yes is kept: ``git_refs.toplevel`` also answers ``""`` when
#: the git call fails, so a no is asked again on the next request.
_WORK_TREES: set[str] = set()

_T = TypeVar("_T")


async def _shared(
    cache: IndexStampCache,
    key: tuple[Any, ...],
    compute: Callable[[], Awaitable[_T]],
    keep: Callable[[_T], bool] = lambda _answer: True,
) -> _T:
    """*compute*'s answer for *key*, run once while it is kept in *cache*.

    A request that arrives while the same key runs waits for that run. A
    failure, or an answer *keep* refuses, is never kept: the next request
    tries again.
    """
    if key in cache:
        shared: asyncio.Future[_T] = cache.get(key)
        try:
            return await asyncio.shield(shared)
        except asyncio.CancelledError:
            # The request running it went away; this one was not cancelled, so it runs its own.
            if not shared.cancelled():
                raise
    pending: asyncio.Future[_T] = asyncio.get_running_loop().create_future()
    cache.remember(key, pending)
    try:
        result = await compute()
    except BaseException as exc:
        cache.forget(key)
        if isinstance(exc, asyncio.CancelledError):
            pending.cancel()
        else:
            pending.set_exception(exc)
            pending.exception()  # retrieved here, so an unawaited failure is not logged twice
        raise
    if not keep(result):
        cache.forget(key)
    pending.set_result(result)
    return result


async def _deleted(checkout: str | None, *change_id: str) -> frozenset[str]:
    """The paths the change removes, so no deleted test is one to run.

    Uncommitted work when no change is named.
    """
    if checkout is None:
        return frozenset()
    try:
        return await asyncio.to_thread(deleted_files, checkout, *change_id)
    except Exception:  # an indexed commit this clone does not hold: the analysis stands without it
        log.debug("deleted files not read", exc_info=True)
        return frozenset()


async def _analyze_cached(
    session: AsyncSession,
    repo_id: str,
    files: list[str],
    depth: int,
    checkout: str | None,
    change_id: str,
) -> dict[str, Any]:
    deleted = await _deleted(checkout, change_id)
    # Futures belong to one event loop, so the loop is part of the key.
    key = await _ANALYSES.key(
        session, repo_id, tuple(files), deleted, depth, id(asyncio.get_running_loop())
    )
    return await _shared(
        _ANALYSES,
        key,
        lambda: PRBlastRadiusAnalyzer(session=session, repo_id=repo_id).analyze_files(
            changed_files=files, max_depth=depth, with_graph=True, deleted=deleted
        ),
    )


async def _review_key(
    session: AsyncSession, repo_id: str, checkout: str | None, change_id: str
) -> tuple[Any, ...] | None:
    """The key a change's review is kept under; ``None`` when it is never kept."""
    if checkout is None:
        return None
    try:
        identity = await asyncio.to_thread(change_identity, checkout, change_id)
    except UnknownChangeError:
        return None
    if identity is None:
        return None
    return await _REVIEWS.key(session, repo_id, identity, id(asyncio.get_running_loop()))


def _keep_review(answer: tuple[ChangeReview | None, str | None]) -> bool:
    """A review is kept unless it failed or its tests waited on another change's selection.

    A selection that ran past its budget is kept: the same change on the same
    index runs past it again, and a reader should not wait the budget out on
    every visit.
    """
    review, _ = answer
    return review is not None and review.tests.status != "busy"


async def _review_cached(
    key: tuple[Any, ...] | None, factory: Any, repo_id: str, checkout: str | None, change_id: str
) -> tuple[ChangeReview | None, str | None]:
    """:func:`_review`, kept per index state and change commits when *key* is set."""
    if key is None:
        return await _review(factory, repo_id, checkout, change_id)
    return await _shared(
        _REVIEWS, key, lambda: _review(factory, repo_id, checkout, change_id), _keep_review
    )


async def _warm_default(factory: Any, repo_id: str, checkout: str | None, change_id: str) -> None:
    """Analyze and review the change the Review page opens on, so its request finds both ready."""
    try:
        async with get_session(factory) as session:
            files = await resolve_change_files(session, repo_id, checkout, change_id)
            key = await _review_key(session, repo_id, checkout, change_id)
            reviewing = asyncio.ensure_future(
                _review_cached(key, factory, repo_id, checkout, change_id)
            )
            try:
                await _analyze_cached(
                    session,
                    repo_id,
                    files[:MAX_CHANGED_FILES],
                    DEFAULT_DEPTH,
                    checkout,
                    change_id,
                )
            finally:
                await reviewing  # never raises: a failed review is an answer
    except Exception:  # best-effort warm-up: any failure here is the real request's to report
        log.debug("blast radius warm-up failed", exc_info=True)
        return


router = APIRouter(
    prefix="/api/repos",
    tags=["blast-radius"],
    dependencies=[Depends(verify_api_key)],
)


@router.post("/{repo_id}/blast-radius", response_model=BlastRadiusResponse)
@read_route
async def analyze_blast_radius(
    repo_id: str,
    body: BlastRadiusRequest,
    session: AsyncSession = Depends(get_db_session),
) -> BlastRadiusResponse:
    """Compute blast radius for a proposed PR given its changed files.

    Returns raw per-file structural scores, transitive structural reach, historical
    co-change warnings, reviewers, compatibility test gaps, a canonical typed
    test-impact population with evidence/availability state, and an uncalibrated
    0–10 structural-impact heuristic. None is a runtime-breakage probability.
    """
    analyzer = PRBlastRadiusAnalyzer(session=session, repo_id=repo_id)
    result = await analyzer.analyze_files(
        changed_files=body.changed_files,
        max_depth=body.max_depth,
        with_graph=body.with_graph,
        deleted=await _deleted(await _checkout(session, repo_id)) if body.with_graph else (),
    )
    return BlastRadiusResponse(**result)


async def _checkout(session: AsyncSession, repo_id: str) -> str | None:
    """The repository's checkout on this server, ``None`` when it has none."""
    repo = await crud.get_repository(session, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    path = repo.local_path
    if not path or not os.path.isdir(path):
        return None
    if path not in _WORK_TREES:
        if not await asyncio.to_thread(git_refs.toplevel, path):
            return None
        _WORK_TREES.add(path)
    return path


@router.get("/{repo_id}/blast-radius/changes", response_model=ChangeCandidatesResponse)
async def list_blast_radius_changes(
    repo_id: str,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    warm: bool = True,
) -> ChangeCandidatesResponse:
    """Changes to pick for a blast radius: uncommitted work, branches ahead of
    the default branch, and recent indexed commits. Without a checkout on this
    server, only the commits.

    The default change is reviewed ahead of the page's request for it;
    ``warm=false`` (a page opening another change) skips that, since one test
    selection runs at a time per repository and the page's own would wait."""
    checkout = await _checkout(session, repo_id)
    candidates = await list_change_candidates(session, repo_id, checkout)
    # Tasks belong to one event loop, so the loop is part of the key.
    warm_key = (repo_id, candidates.default_id or "", id(asyncio.get_running_loop()))
    if warm and candidates.default_id and warm_key not in _WARMING:
        # The page analyzes the default change next; start it now in its own session.
        task = asyncio.create_task(
            _warm_default(
                resolve_request_session_factory(request), repo_id, checkout, candidates.default_id
            )
        )
        _WARMING[warm_key] = task
        task.add_done_callback(lambda _t, k=warm_key: _WARMING.pop(k, None))
    # The health check reads both sides of a change from git, so it needs the checkout.
    return ChangeCandidatesResponse(
        **candidates.to_dict(), health_check_supported=candidates.working_tree_supported
    )


async def _review(
    factory: Any, repo_id: str, checkout: str | None, change_id: str
) -> tuple[ChangeReview | None, str | None]:
    """``(review, None)`` for the change, or ``(None, why it has none)``.

    The score is ``score_live_change`` and the tests ``scored_change_tests``,
    the calls behind ``repowise risk`` and ``get_change_risk``, on the revspec
    the change names.
    """
    from repowise.core.analysis.change_risk import change_risk_payload, score_live_change
    from repowise.server.mcp_server._test_selection import (
        committed_change_tests,
        scored_change_tests,
    )

    if checkout is None:
        return None, "This server has no checkout to read the change from."
    selecting: asyncio.Future[dict[str, Any]] | None = None
    try:
        revspec = await asyncio.to_thread(change_revspec, checkout, change_id)
        if revspec is not None:
            # A commit's tests need nothing from its score, so both run at once.
            selecting = asyncio.ensure_future(
                committed_change_tests(checkout, factory, revspec, repo=repo_id)
            )
        scored = await asyncio.to_thread(score_live_change, checkout, revspec)
    except Exception as exc:  # git could not read the change; the blast radius still stands
        if selecting is not None:
            selecting.cancel()
        log.debug("change score failed", exc_info=True)
        return None, f"The change could not be scored: {exc}"
    except BaseException:
        if selecting is not None:
            selecting.cancel()
        raise
    if revspec is None and not scored.working_tree:
        # The score fell back to HEAD, which is not the change being read.
        return None, "No uncommitted change the score reads."
    try:
        tests = (
            await selecting
            if selecting is not None
            else await scored_change_tests(checkout, factory, revspec, scored, repo=repo_id)
        )
        commands = await _test_commands(factory, repo_id, tests)
        review = ChangeReview(
            revspec=revspec, risk=change_risk_payload(scored), tests=tests, test_commands=commands
        )
        return review, None
    except Exception as exc:  # a review bug must not take the blast radius with it
        log.warning("change review failed", exc_info=True)
        return None, f"The change review failed unexpectedly: {exc!r}"


def _change_request(checkout: str, change_id: str) -> ChangeCandidate:
    """The merge or pull request *change_id* names, pinned to its commits.

    A checkout the server owns fetches the forge's ref: every time for
    ``mr:<n>``, so it reads the request's latest head, and for a pinned id
    only when its commits are missing. A developer's clone is never fetched.
    """
    ref = change_request_ref(checkout, change_id)
    managed = bool(ref) and is_managed_checkout(checkout)
    pinned = "@" in change_id
    fetch_failed: ManagedCheckoutError | None = None
    if managed and not pinned:
        try:
            fetch_ref(checkout, ref)
        except ManagedCheckoutError as exc:  # a ref fetched earlier still answers
            fetch_failed = exc
    try:
        return resolve_change_request(checkout, change_id)
    except UnknownChangeError:
        if fetch_failed is not None:
            raise UnknownChangeError(str(fetch_failed)) from fetch_failed
        if not (managed and pinned):
            raise
    try:
        fetch_ref(checkout, ref)
    except ManagedCheckoutError as exc:
        raise UnknownChangeError(str(exc)) from exc
    return resolve_change_request(checkout, change_id)


async def _resolve_change(
    session: AsyncSession, repo_id: str, change_id: str
) -> tuple[str | None, ChangeCandidate | None, str, list[str]]:
    """``(checkout, merge or pull request, pinned id, changed paths)`` for *change_id*; 404 when unknown.

    A merge or pull request is pinned to its two commits here, once.
    """
    checkout = await _checkout(session, repo_id)
    change = None
    try:
        if is_change_request(change_id):
            if checkout is None:
                raise UnknownChangeError("this server has no checkout to read the change from")
            change = await asyncio.to_thread(_change_request, checkout, change_id)
            change_id = change.id
        files = await resolve_change_files(session, repo_id, checkout, change_id)
    except UnknownChangeError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return checkout, change, change_id, files


async def _change_analysis(
    session: AsyncSession,
    request: Request,
    repo_id: str,
    body: ChangeBlastRadiusRequest,
    *,
    review: bool,
) -> ChangeBlastRadiusResponse:
    """One page of the files a listed change reaches (``via`` on each with
    ``with_graph``), the per-file signals for the changed files and that page,
    and with *review* its score and tests (``review``).

    A merge or pull request (``mr:<n>``, ``pr:<n>``) is read once and pinned,
    so its files and its review describe the same two commits."""
    checkout, change, change_id, files = await _resolve_change(session, repo_id, body.change_id)
    analyzed = files[:MAX_CHANGED_FILES]
    scored: ChangeReview | None = None
    unavailable: str | None = None
    reviewing: asyncio.Future[tuple[ChangeReview | None, str | None]] | None = None
    if review:
        key = await _review_key(session, repo_id, checkout, change_id)
        # The review reads git and opens its own sessions, so it runs beside the analysis.
        reviewing = asyncio.ensure_future(
            _review_cached(
                key, resolve_request_session_factory(request), repo_id, checkout, change_id
            )
        )
    try:
        result = await _analyze_cached(
            session, repo_id, analyzed, body.max_depth, checkout, change_id
        )
    except BaseException:
        if reviewing is not None:
            reviewing.cancel()
        raise
    if reviewing is not None:
        scored, unavailable = await reviewing
    return ChangeBlastRadiusResponse(
        **_page(result, analyzed, body),
        change_id=change_id,
        change=change.to_dict() if change else None,
        changed_files=analyzed,
        changed_files_total=len(files),
        review=scored,
        review_unavailable=unavailable,
    )


async def _test_commands(factory: Any, repo_id: str, tests: dict[str, Any]) -> list[str]:
    """Commands that run the selected tests; none for a run-all verdict, or when
    the runners cannot be read (the score and the list stand without them)."""
    if tests["run_all"] or not tests["tests_to_run"]:
        return []
    try:
        async with get_session(factory) as session:
            return await run_commands(session, repo_id, tests["tests_to_run"], tests["total"])
    except Exception:
        log.warning("test commands failed", exc_info=True)
        return []


@router.post("/{repo_id}/blast-radius/change", response_model=ChangeBlastRadiusResponse)
@read_route
async def analyze_change_blast_radius(
    repo_id: str,
    body: ChangeBlastRadiusRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> ChangeBlastRadiusResponse:
    """Blast radius of one listed change: one page of the files it reaches
    (``via`` on each with ``with_graph``), the per-file signals for the changed
    files and that page, and on a first page read without ``with_graph`` its
    score and tests (``review``)."""
    # The review rides on the first page unless the page reads it on its own;
    # a later page or the map's edges reuse the one shown.
    return await _change_analysis(
        session,
        request,
        repo_id,
        body,
        review=body.review and body.offset == 0 and not body.with_graph,
    )


@router.post("/{repo_id}/blast-radius/change/review", response_model=ChangeReviewResponse)
@read_route
async def review_change(
    repo_id: str,
    body: ChangeReviewRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> ChangeReviewResponse:
    """One listed change's score and tests (``review``), the block a first change
    page carries, read on its own so the page can show the blast radius first.

    Kept and shared with that page and the listing's warm-up, so the same change
    is reviewed once per index state and commits."""
    checkout, _, change_id, _ = await _resolve_change(session, repo_id, body.change_id)
    key = await _review_key(session, repo_id, checkout, change_id)
    review, unavailable = await _review_cached(
        key, resolve_request_session_factory(request), repo_id, checkout, change_id
    )
    return ChangeReviewResponse(change_id=change_id, review=review, review_unavailable=unavailable)


def _module_of(path: str, module: str | None) -> str:
    """The index's module for a file, else its folder two levels down (as the Review page groups)."""
    if module:
        return module
    parts = path.split("/")
    return "/".join(parts[: min(2, len(parts) - 1)]) if len(parts) > 1 else "(root)"


def _reach_summary(rows: list[dict[str, Any]], signals: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Counts over every reached file, tests apart, as the Review page counts them."""
    source = [(r, signals.get(r["path"]) or {}) for r in rows]
    source = [(r, s) for r, s in source if not s.get("is_test")]
    depths = Counter(r["depth"] for r, _ in source)
    return {
        "files": len(source),
        "tests": len(rows) - len(source),
        "direct": sum(1 for r, _ in source if r["depth"] == 1),
        "modules": len({_module_of(r["path"], s.get("module")) for r, s in source}),
        "max_depth": max((r["depth"] for r, _ in source), default=0),
        "imported": sorted({r["via"] for r, _ in source if r["depth"] == 1 and r.get("via")}),
        "by_depth": [depths[d] for d in range(1, max(depths, default=0) + 1)],
    }


def _cut_test(rec: dict[str, Any]) -> dict[str, Any]:
    """One recommended test with its evidence cut to the first few changed files it reaches."""
    return rec | {
        "source_files": rec["source_files"][:_PER_TEST],
        "source_files_total": len(rec["source_files"]),
        "evidence": rec["evidence"][:_PER_TEST],
    }


def _cut_lists(result: dict[str, Any]) -> dict[str, Any]:
    """The co-change pairs and the test impact cut to what a page reads, with what was cut counted.

    Each of these grows with the changed files, up to hundreds of rows on a
    long branch; the totals (``files_total``, the coverage counts,
    ``recommendations_total``) stay whole.
    """
    cochange = result["cochange_warnings"]
    tests = result["test_impact"]
    kept = tests["recommendations"][:_LIST_ROWS]
    return {
        # Strongest first, so the cut keeps the pairs most worth a look.
        "cochange_warnings": cochange[:_LIST_ROWS],
        "missing_partners_total": len({w["missing_partner"] for w in cochange}),
        "test_impact": tests
        | {
            "recommendations": [_cut_test(rec) for rec in kept],
            "recommendations_emitted": len(kept),
            "recommendations_truncated": len(kept) < len(tests["recommendations"]),
            "recommendations_omitted": len(tests["recommendations"]) - len(kept),
            "files": tests["files"][:_LIST_ROWS],
            "files_without_measured_tests": tests["files_without_measured_tests"][:_LIST_ROWS],
            "unknown_files": tests["unknown_files"][:_LIST_ROWS],
        },
    }


def _page(result: dict[str, Any], changed: list[str], body: ChangeBlastRadiusRequest) -> dict[str, Any]:
    """One page of the reached files, with counts over all of them.

    The analysis is kept whole (with ``via`` and a signal per file); a reply
    carries ``limit`` reached files from ``offset``, ``via`` only when asked
    for, and the signals and test gaps of the changed files and that page.
    """
    rows = result["transitive_affected"]
    window = rows[body.offset : body.offset + body.limit]
    shown = set(changed).union(r["path"] for r in window)
    signals = {s["path"]: s for s in result.get("affected_signals") or []}
    end = body.offset + len(window)
    return {
        **result,
        **_cut_lists(result),
        "transitive_affected": window if body.with_graph else [r | {"via": None} for r in window],
        "affected_signals": [s for p, s in signals.items() if p in shown],
        "test_gaps": [p for p in result["test_gaps"] if p in shown],
        "transitive_total": len(rows),
        "next_offset": end if end < len(rows) else None,
        "reach_summary": _reach_summary(rows, signals),
    }


@router.get("/{repo_id}/blast-radius/change.md", response_class=PlainTextResponse)
async def change_review_markdown(
    repo_id: str,
    change_id: str = Query(min_length=1, max_length=300),
    max_depth: int = Query(default=DEFAULT_DEPTH, ge=1, le=10),
    health_check: bool = False,
    *,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> PlainTextResponse:
    """The Review page for one listed change as Markdown, for a coding agent.

    ``health_check=true`` also runs the health check (seconds on a large
    change) and adds its verdict and findings; without a checkout the section
    says why it could not run.
    """
    from repowise.core.analysis.change_health.check import HealthCheckUnavailable

    # The nearest page of reached files with how each is reached; counts over
    # every reached file come from ``reach_summary``.
    page = ChangeBlastRadiusRequest(change_id=change_id, max_depth=max_depth, with_graph=True)
    response = await _change_analysis(session, request, repo_id, page, review=True)
    health = None
    if health_check:
        root = await _checkout(session, repo_id)
        if root is None:
            health = "this server has no checkout to read the change from"
        else:
            try:
                health = await asyncio.to_thread(_run_check, root, response.change_id)
            except (UnknownChangeError, HealthCheckUnavailable) as exc:
                health = str(exc)
            except Exception as exc:  # git timeouts, unreadable blobs: the review still renders
                health = f"it failed unexpectedly: {exc!r}"
    return PlainTextResponse(
        render_change_markdown(response, health), media_type="text/markdown; charset=utf-8"
    )


def _run_check(root: str, change_id: str) -> HealthCheck:
    from repowise.core.analysis.change_health.check import run_health_check

    return run_health_check(root, change_revspec(root, change_id))


def _health_check(root: str, change_id: str) -> ChangeHealthCheckResponse:
    doc = _run_check(root, change_id).as_json()
    return ChangeHealthCheckResponse(
        change_id=change_id,
        revspec=doc["revspec"],
        status=doc["status"],
        explanation=doc.get("explanation"),
        scope=doc["scope"],
        skipped=doc["skipped"],
        findings=doc["findings"],
        gate=doc["gate"],
    )


@router.post("/{repo_id}/blast-radius/health-check", response_model=ChangeHealthCheckResponse)
@read_route
async def check_change_health(
    repo_id: str,
    body: ChangeHealthCheckRequest,
    session: AsyncSession = Depends(get_db_session),
) -> ChangeHealthCheckResponse:
    """``repowise health check`` on one listed change, read from git (no index).

    On demand only: it parses both sides of every changed file, so it can take
    seconds on a large change. Needs a checkout on this server.
    """
    from repowise.core.analysis.change_health.check import HealthCheckUnavailable

    root = await _checkout(session, repo_id)
    if root is None:
        raise HTTPException(
            status_code=404, detail="This server has no checkout to read the change from."
        )
    try:
        return await asyncio.to_thread(_health_check, root, body.change_id)
    except UnknownChangeError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except HealthCheckUnavailable as exc:
        raise HTTPException(status_code=422, detail=f"{exc} ({exc.code})") from exc
    except Exception as exc:  # git timeouts, unreadable blobs: say so, as the CLI does
        raise HTTPException(
            status_code=500,
            detail=f"The health check failed unexpectedly: {exc!r} (internal_error)",
        ) from exc
