"""Coverage routes: the measured map, and the graph-inferred one behind it.

``test_coverage`` is filled only by an ingested report, and most repositories
have none. Rather than answering "no coverage" the routes fall back to the
graph-inferred test map, tagged ``basis: "inferred"`` so a consumer can never
mistake it for a measurement.

The two bases never share a field. On the inferred basis ``summary``, ``files``
and ``modules`` come back empty and the answer rides in ``inferred``, so a UI
cannot render derived data through the measured code path by accident. Nothing
here derives a percentage from the inferred map: it has no line attribution, so
any ratio built from it would be a coverage figure the data cannot support.

Both inferred routes share one definition of "a test reaches this file":
:func:`any_tests_reaching` (call graph, then import graph, then a test-only
helper or package entry file, then a test named for it). A file only the longer
import closure connects to a test is ``cannot_tell``. The Tests tab and the file
page can therefore never disagree about a file. A walk that fails answers
``basis: "unavailable"``, never ``"none"``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.test_reachability import (
    any_tests_reaching,
    cached_hub_files,
    cached_test_files,
    read_under,
    stored_reach_states,
    tests_reaching_by_tier,
    type_only_files,
)
from repowise.core.code_origin import owes_a_test
from repowise.core.persistence import crud
from repowise.core.persistence.models import Repository
from repowise.server.deps import get_db_session
from repowise.server.routers._local_git import resolve_local_repo, revision_exists
from repowise.server.schemas.coverage import CoverageResponse
from repowise.server.schemas.patch_coverage import PatchCoverageResponse

from ._router import router

_log = logging.getLogger(__name__)


def _score(m: Any) -> float | None:
    """A file's health score; ``None`` where health has no dialect for it."""
    return round(m.score, 2) if m.score is not None else None


@router.get(
    "/api/repos/{repo_id}/health/coverage",
    response_model=CoverageResponse,
    response_model_exclude_unset=True,
)
async def health_coverage(
    repo_id: str,
    file_path: str | None = Query(None),
    limit: int = Query(500, ge=1, le=5000),
    module_limit: int = Query(1000, ge=0, le=5000),
    include_inferred: bool = Query(True),
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Coverage summary + per-file rows.

    Pass ``file_path`` to fetch a single file's full covered-line set.
    Without ``file_path`` we return the summary + a list of per-file
    rows trimmed by ``limit`` (covered_lines arrays stripped).

    ``limit`` caps ``files``; ``module_limit`` caps ``modules``. Separate
    parameters because they bound unrelated things — one is a page of files, the
    other a rollup as long as the repo's covered-directory count — and one
    ``limit`` governing both meant a caller asking for a single file row was
    told the repo had a single module.

    ``modules_total`` is always the full count, so a trimmed rollup can never be
    read as the whole repo. ``module_limit=0`` returns none of them, for callers
    that want the summary and nothing else.

    ``include_inferred=false`` declines the graph-inferred fallback. It is not a
    third cap: the fallback costs a read of every call edge in the repository
    plus every health metric, which is the right price for the tab and the wrong
    one for the tab *badge*, whose whole point is that it asks for one file row
    and no modules. A declined response omits ``basis`` rather than reporting
    ``"none"`` - the graph was not consulted, which is not the same as the graph
    having nothing to say.

    ``summary.freshness`` compares the measurement's commit with the indexed
    one, the tree every other figure on the page describes.
    """
    repo = await crud.get_repository(session, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")

    # One narrow read of the whole table, shared by all three blocks below.
    # ``summary`` and ``modules`` are both repo-wide aggregates, so this cannot
    # be scoped by ``file_path`` or trimmed by ``limit`` — and none of the three
    # reads ``covered_lines_json``, which is most of the table's bytes.
    all_rows = await crud.load_coverage_for_repo(
        session, repo_id, include_covered_lines=False
    )
    if not all_rows:
        # No report was ever ingested. The graph can still answer "does a test
        # reach this", so answer that instead of an empty measured shape.
        if not include_inferred:
            return {
                "summary": crud.empty_coverage_summary(),
                "files": [],
                "modules": [],
                "modules_total": 0,
            }
        return await _inferred_coverage(session, repo_id, limit)
    summary = await crud.get_coverage_summary(
        session, repo_id, rows=all_rows, reference_commit=repo.head_commit
    )
    if summary.get("ingested_at") is not None:
        summary = {**summary, "ingested_at": summary["ingested_at"].isoformat()}
    history = await _history_block(session, repo_id, badge=bool(file_path) or module_limit == 0)

    if file_path:
        # The one caller that wants the covered-line set, for one file.
        detail = await crud.load_coverage_for_repo(
            session, repo_id, file_paths=[file_path], include_covered_lines=True
        )
        files = [crud.coverage_row_dict(r, include_covered_lines=True) for r in detail]
    else:
        rows_sorted = sorted(all_rows, key=lambda r: r.line_coverage_pct)
        files = [
            crud.coverage_row_dict(r, include_covered_lines=False) for r in rows_sorted[:limit]
        ]
        # Attach per-file health score so the UI can render a coverage
        # x score matrix without a second request. Scoped to the rows we are
        # actually returning: a repo-wide read hydrates every metric row and
        # pays for the grouped deduction aggregate behind its worst-first
        # ordering, neither of which this join uses.
        metrics = await crud.get_health_metrics(
            session, repo_id, file_paths=[f["file_path"] for f in files]
        )
        metric_by_path = {m.file_path: m for m in metrics}
        for f in files:
            m = metric_by_path.get(f["file_path"])
            if m is not None:
                f["health_score"] = _score(m)
                f["nloc"] = m.nloc

    # Always over the repo-wide read, never over ``files``: this is what the
    # repo's coverage looks like by directory, not what this page of it does.
    module_rows = crud.coverage_by_module(all_rows)

    # The hybrid gap. A single stored row is enough to select the measured
    # basis for the whole repository, but most files in most repos have no
    # measured row at all (the lcov report never mentioned them) - here that is
    # 2,209 of 3,608 files. Those files are not unindexed and not untested: the
    # graph-inferred map has an answer for them and the all-or-nothing basis
    # rule currently withholds it. Serve the inferred map for exactly the files
    # with no measured row, so a partial ingest stops hiding the files it did
    # not mention. ``basis`` stays ``measured`` and ``inferred`` reports only
    # the non-measured set - a file is never in both, and measured rows never
    # wear inferred percentages (none are derived here).
    if include_inferred and not file_path:
        measured_paths = frozenset(r.file_path for r in all_rows)
        inferred = await _inferred_coverage(
            session, repo_id, limit, excluded_paths=measured_paths
        )
        if inferred.get("basis") == "inferred":
            inferred["inferred"]["measured_file_count"] = len(measured_paths)
            return {
                "basis": "measured",
                "summary": summary,
                "files": files,
                "modules": module_rows[:module_limit] if module_limit else [],
                "modules_total": len(module_rows),
                "inferred": inferred["inferred"],
                **history,
            }

    return {
        "basis": "measured",
        "summary": summary,
        "files": files,
        "modules": module_rows[:module_limit] if module_limit else [],
        "modules_total": len(module_rows),
        **history,
    }


async def _history_block(session: AsyncSession, repo_id: str, *, badge: bool) -> dict[str, Any]:
    """One point per ingested report, oldest first; measured basis only.

    Left off the one-file and no-module reads (the tab badge), which never
    draw it.
    """
    if badge:
        return {}
    return {"history": await crud.load_coverage_history(session, repo_id)}


async def _inferred_coverage(
    session: AsyncSession,
    repo_id: str,
    limit: int,
    *,
    excluded_paths: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """The graph-inferred test map, in the shape the measured one leaves empty.

    Reached means :func:`any_tests_reaching`, the same answer the file page
    gives, so a file listed here as unreached never shows tests on its own
    page. One batched reverse walk, cached per index state.

    ``excluded_paths`` scopes the answer to the files *not* carrying a measured
    coverage row. On the hybrid basis the measured branch already answers those
    files; this map fills the gap for the rest, so a file is never in both.

    Counts are repo-wide over the scoped set even when ``files`` is trimmed,
    matching the measured branch's ``modules_total``: a truncated page must
    never read as the repo.

    ``basis: "none"`` means there are no test files to walk from. A walk that
    raises is logged and answers ``basis: "unavailable"``: failing the tab over
    a secondary signal is the wrong trade, and so is passing a failure off as
    the graph having nothing to say.
    """
    try:
        test_files = await cached_test_files(session, repo_id)
        if not test_files:
            return {
                "basis": "none",
                "summary": crud.empty_coverage_summary(),
                "files": [],
                "modules": [],
                "modules_total": 0,
            }
        # Health metrics are the file list: already exclusion-filtered and
        # already worst-first, which is the order the ranked list wants, and
        # they carry the score and NLOC the chart plots. Test files are dropped
        # - "is this tested" is not a question about a test. ``excluded_paths``
        # (measured rows) are dropped too: those files are already answered by
        # the measured map.
        metrics = await crud.get_health_metrics(session, repo_id)
        rows = [
            m
            for m in metrics
            if m.file_path not in test_files and m.file_path not in excluded_paths
        ]
        if not rows:
            # No gap: every health row also carries a measured coverage row.
            # Return the empty shape without paying for the graph walk - a
            # fully-measured repo should not read every call edge on the tab
            # just to learn there is nothing to add.
            return {
                "basis": "inferred",
                "summary": crud.empty_coverage_summary(),
                "files": [],
                "modules": [],
                "modules_total": 0,
                "inferred": {
                    "files": [],
                    "files_total": 0,
                    "files_reached": 0,
                    "files_not_reached": 0,
                    "files_cannot_tell": 0,
                    "files_not_applicable": 0,
                    "test_file_count": len(test_files),
                },
            }
        # Code that owes no test (generated, vendored, build, tooling, docs
        # example, migration) is listed as such, never as unreached: the rule
        # ``pr_blast.file_tests`` and the health biomarkers apply.
        exempt = {m.file_path for m in rows if not owes_a_test(m.file_path, m.code_origin)}
        states = await stored_reach_states(
            session, repo_id, [m.file_path for m in rows if m.file_path not in exempt]
        )
        # A file of only types has nothing a test could run: not a gap.
        repo = await session.get(Repository, repo_id)
        # Reads and parses files: off the event loop.
        types = await asyncio.to_thread(
            type_only_files,
            [
                m.file_path
                for m in rows
                if m.file_path not in exempt and states.get(m.file_path) in (None, "cannot_tell")
            ],
            read_under(repo.local_path if repo else None),
        )
        rows = [m for m in rows if m.file_path not in types]
    except Exception:
        _log.exception("inferred test map failed for repository %s", repo_id)
        return {
            "basis": "unavailable",
            "summary": crud.empty_coverage_summary(),
            "files": [],
            "modules": [],
            "modules_total": 0,
        }

    unknown = {p for p, state in states.items() if state == "cannot_tell"}
    reached = states.keys() - unknown
    reached_count = sum(1 for m in rows if m.file_path in reached)
    unknown_count = sum(1 for m in rows if m.file_path in unknown)
    exempt_count = sum(1 for m in rows if m.file_path in exempt)
    files = [
        {
            "file_path": m.file_path,
            "reached": m.file_path in reached,
            "health_score": _score(m),
            "nloc": m.nloc,
            **({"cannot_tell": True} if m.file_path in unknown else {}),
            **({"not_applicable": True} if m.file_path in exempt else {}),
        }
        for m in rows[:limit]
    ]
    return {
        "basis": "inferred",
        "summary": crud.empty_coverage_summary(),
        "files": [],
        "modules": [],
        "modules_total": 0,
        "inferred": {
            "files": files,
            "files_total": len(rows),
            "files_reached": reached_count,
            "files_not_reached": len(rows) - reached_count - unknown_count - exempt_count,
            "files_cannot_tell": unknown_count,
            "files_not_applicable": exempt_count,
            "test_file_count": len(test_files),
        },
    }


#: The core labels every import route ``import-graph``; past the first hop the
#: page names it apart.
_ROUTE_NAMES = {"import-graph": "indirect-import"}


@router.get("/api/repos/{repo_id}/health/tests-reaching")
async def health_tests_reaching(
    repo_id: str,
    file_path: str = Query(...),
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Which test files reach one file, and which tier of the graph found them.

    The same definition as the Tests tab, :func:`any_tests_reaching`. ``via``
    says which claim the file page is making: ``call-graph`` (a test's calls run
    into this file), the weaker ``import-graph`` (a test imports it), or
    ``indirect-import`` (a test imports a file that imports it: a test-only
    helper or a package entry file). ``name-match`` is a test named for the
    file that the graph does not connect to it. The core labels
    every import route ``import-graph``; ``indirect-import`` is this route's
    name for the routes past the first hop. ``mocked-only`` names a file whose
    only reaching tests replace it with a double: the tab counts it as
    reached, so the page lists those tests and says what they do.

    ``tests`` is capped at ``MAX_TESTS_PER_TARGET``; ``total`` is what the walk
    found and ``truncated`` says whether the two differ. A file reached by 124
    tests would otherwise report 50 as though that were the number.

    Always inferred; there is no measured form of this question, because a
    coverage report attributes lines to tests and this attributes files. A file
    nothing reaches returns ``basis: "none"`` rather than an empty ``inferred``
    answer, so "no test reaches this" stays distinguishable from "the graph had
    nothing to say". ``cannot_tell`` marks a file only a longer chain of
    imports connects to a test: it may be tested. A walk that raises answers ``basis: "unavailable"``.
    """
    repo = await crud.get_repository(session, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")

    empty = {
        "file_path": file_path,
        "basis": "none",
        "reached": False,
        "tests": [],
        "via": None,
        "total": 0,
        "truncated": False,
    }
    try:
        row = (await any_tests_reaching(session, repo_id, [file_path])).get(file_path)
        listing = None
        if row is not None and row.reached is not None:
            test_files = set(await cached_test_files(session, repo_id))
            # The direct tiers, only to name the tier and order the list: tests
            # that reach the file only through a hub go last.
            hubs = await cached_hub_files(session, repo_id)
            listing = (
                await tests_reaching_by_tier(
                    session, repo_id, [file_path], test_files=test_files, hubs=hubs
                )
            ).get(file_path)
    except Exception:
        _log.exception("tests reaching %s failed for repository %s", file_path, repo_id)
        return {**empty, "basis": "unavailable"}
    if row is None:
        return empty
    if row.state == "cannot_tell":
        # Only a chain of imports leads here: those tests load the file, and
        # nothing shown runs it, so none is listed as reaching it.
        return {**empty, "basis": "inferred", "cannot_tell": True}
    if row.reached is None:
        # ``mocked_only``: the only tests reaching the file replace it with a
        # double. The tab counts it as reached, so the page names those tests.
        tests = sorted(row.mocked_by)
        via = "mocked-only"
        total = len(tests)
    else:
        # The shared answer decides which tests count; the direct tiers only
        # order them. A test the direct walk names but the shared one masks
        # (it replaces the file) is left out.
        allowed = list(row.reached.all_tests or row.reached.tests)
        keep = set(allowed)
        direct = [t for t in (listing.all_tests or listing.tests) if t in keep] if listing else []
        tests = [*direct, *(t for t in allowed if t not in set(direct))]
        via = listing.via if direct else _ROUTE_NAMES.get(row.reached.via, row.reached.via)
        total = row.reached.total or len(tests)
        tests = tests[: len(row.reached.tests)]
    if not tests:
        return empty
    return {
        "file_path": file_path,
        "basis": "inferred",
        "reached": True,
        "tests": tests,
        "via": via,
        # The walk's own count, which ``tests`` may be a ranked, trimmed
        # slice of. Without it a caller renders the cap as the answer.
        "total": total,
        "truncated": total > len(tests),
    }


def _read_change(
    local_path: str, base: str, head: str
) -> tuple[dict[str, set[int]], str, str, str]:
    """``(changed lines, label, head sha, merge-base sha)`` for ``base...head``; git only."""
    import subprocess

    from repowise.core import git_refs
    from repowise.core.analysis.changed_lines import changed_lines

    if not revision_exists(local_path, base) or not revision_exists(local_path, head):
        raise HTTPException(status_code=400, detail=f"Unknown revision in {base!r}...{head!r}")
    try:
        changed, label = changed_lines(local_path, f"{base}...{head}")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(status_code=504, detail="git timed out reading the change") from exc
    return (
        changed,
        label,
        git_refs.resolve(local_path, head),
        git_refs.change_base(local_path, label),
    )


@router.get(
    "/api/repos/{repo_id}/health/coverage/patch",
    response_model=PatchCoverageResponse | None,
)
async def health_coverage_patch(
    base: str = Query(..., description="Base revision; the change is what head did since"),
    head: str = Query("HEAD", description="Head revision"),
    repo: Repository = Depends(resolve_local_repo),
    session: AsyncSession = Depends(get_db_session),
) -> PatchCoverageResponse | None:
    """Patch coverage of ``base...head`` from the coverage the index stores.

    The computation ``repowise coverage check`` gates on. ``null`` when no
    coverage has been ingested, which is not the same as 0%. Honours
    ``coverage.ignore`` and judges the path-scoped gates in ``coverage.gates``
    (with ``coverage.min_coverable_lines``) on current coverage and valid
    config; the whole-change threshold stays with the CLI gate. Each file row
    carries its risk, from the index and the checkout's git history, and the
    test to extend per uncovered range. ``project`` compares the ingest
    measured at the merge-base with the current one, when both exist.
    """
    from sqlalchemy.exc import SQLAlchemyError

    from repowise.core.analysis.health.coverage import configured_coverage
    from repowise.core.analysis.patch_coverage import (
        assess_risks,
        attach_hints,
        attach_history_delta,
        attach_risk,
        read_git_fix_history,
        read_index_facts,
        read_test_hints,
        stored_patch_coverage,
    )

    changed, label, head_sha, base_sha = await asyncio.to_thread(
        _read_change, repo.local_path, base, head
    )
    patch = await stored_patch_coverage(
        session,
        repo.id,
        changed,
        label=label,
        head_commit=head_sha or None,
        config=configured_coverage(repo.local_path),
        repo_path=repo.local_path,
    )
    if patch is None:
        return None
    patch = await attach_history_delta(session, repo.id, patch, base_sha or None)
    paths = [f.file_path for f in patch.files]
    try:
        index = await read_index_facts(session, repo.id, paths)
    except SQLAlchemyError:
        index = {}
    # Advice: a failed read is logged inside and leaves hints null.
    hints = await read_test_hints(
        session, repo.id, patch, repo_path=repo.local_path, head_commit=head_sha or None
    )
    if hints is not None:
        patch = attach_hints(patch, hints)
    git = await asyncio.to_thread(read_git_fix_history, repo.local_path, f"{base}...{head}")
    patch = attach_risk(patch, assess_risks(paths, git, index))
    return PatchCoverageResponse.model_validate(patch.to_dict())
