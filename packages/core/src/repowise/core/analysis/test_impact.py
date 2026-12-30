"""Canonical file-level test-impact analysis for PR blast-radius consumers.

The measured per-test coverage map and structural test reachability answer
different questions.  This module keeps both evidence sets, attaches their
basis to every recommendation, and exposes coverage availability separately
from an empty recommendation population.
"""

from __future__ import annotations

import asyncio
import sys
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.health.coverage.freshness import coverage_freshness
from repowise.core.analysis.test_reachability import MAX_TESTS_PER_TARGET, rank_reaching
from repowise.core.analysis.test_selection import expand_test_scopes
from repowise.core.exclusion import is_excluded
from repowise.core.persistence.crud.analysis.coverage_map import map_is_truncated
from repowise.core.persistence.crud.analysis.index_presence import on_indexed_file
from repowise.core.persistence.models import CoverageFile, Repository

_BASIS_ORDER = {"measured": 0, "inferred": 1}


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    isoformat = getattr(value, "isoformat", None)
    return isoformat() if callable(isoformat) else str(value)


def _freshness(
    ingested_commit: str | None,
    indexed_commit: str | None,
    indexed_commit_error: str | None = None,
) -> dict[str, Any]:
    if indexed_commit_error:
        return {
            "status": "unknown",
            "reason": "index_commit_read_failed",
            "error": indexed_commit_error,
            "ingested_commit": ingested_commit,
            "indexed_commit": None,
        }
    status = coverage_freshness(ingested_commit, indexed_commit)
    return {
        "status": status,
        "reason": _FRESHNESS_REASONS[status],
        "ingested_commit": ingested_commit,
        "indexed_commit": indexed_commit,
    }


_FRESHNESS_REASONS: dict[str, str | None] = {
    "current": None,
    "stale": "coverage_commit_differs_from_index",
    "unknown": "coverage_or_index_commit_unavailable",
}


async def analyze_test_impact(
    session: AsyncSession,
    repository_id: str,
    changed_files: list[str],
    *,
    repository_alias: str | None = None,
    exclude_spec: Any = None,
    change_status: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Return one typed, untruncated recommendation population.

    The same result is consumed by MCP PR mode and the REST blast-radius route.
    Reads the coverage map and graph reachability for *changed_files*, then
    hands both to :func:`assemble_test_impact`.
    """
    changed = _changed_paths(changed_files, exclude_spec)
    fold = {
        "repository_id": repository_id,
        "repository": repository_alias,
        "exclude_spec": exclude_spec,
        "change_status": change_status,
    }
    if not changed:
        return assemble_test_impact([], {}, {}, {}, **fold)

    summary, measured, coverage_error = await _read_coverage(session, repository_id, changed)
    indexed_commit, local_path, indexed_commit_error = await _read_repository(
        session, repository_id
    )
    aggregate = None
    if not summary.get("pair_count"):
        aggregate = await _read_aggregate(session, repository_id, indexed_commit)
    stale_tests = await _stale_measured_tests(
        measured, summary.get("ingested_commit_sha"), local_path
    )
    inferred, test_files, inference_error = await _read_inferred(session, repository_id, changed)

    return assemble_test_impact(
        changed,
        measured,
        inferred,
        summary,
        repository_test_files=test_files,
        indexed_commit=indexed_commit,
        indexed_commit_error=indexed_commit_error,
        coverage_error=coverage_error,
        inference_error=inference_error,
        aggregate_summary=aggregate,
        stale_tests=stale_tests,
        **fold,
    )


async def _read_coverage(
    session: AsyncSession, repository_id: str, changed: list[str]
) -> tuple[Mapping[str, Any], dict[str, list[Mapping[str, Any]]], str | None]:
    """The coverage summary, each changed path's measured rows, and the last read error."""
    from repowise.core.persistence.crud import get_test_coverage_summary, tests_covering_files

    try:
        summary = await get_test_coverage_summary(session, repository_id)
        coverage_error: str | None = None
    except Exception as exc:  # analysis must degrade without losing graph candidates
        summary = {}
        coverage_error = type(exc).__name__

    measured: dict[str, list[Mapping[str, Any]]] = {}
    if summary.get("pair_count", 0) > 0:
        # One bounded query per batch of paths, not one per changed file.
        try:
            rows = await tests_covering_files(session, repository_id, set(changed))
            measured = {path: rows.get(path, []) for path in changed}
        except Exception as exc:
            coverage_error = type(exc).__name__
    return summary, measured, coverage_error


async def _read_repository(
    session: AsyncSession, repository_id: str
) -> tuple[str | None, str | None, str | None]:
    """The indexed head commit and checkout path, or ``None`` and the read error."""
    try:
        row = (
            await session.execute(
                select(Repository.head_commit, Repository.local_path).where(
                    Repository.id == repository_id
                )
            )
        ).one_or_none()
    except Exception as exc:
        return None, None, type(exc).__name__
    return (row[0], row[1], None) if row else (None, None, None)


async def _read_aggregate(
    session: AsyncSession, repository_id: str, indexed_commit: str | None
) -> Mapping[str, Any] | None:
    """How many files stored line coverage names and where it was measured; ``None`` if none.

    A count and the newest row, not the full summary: this is an aside on
    every PR-mode call and needs no figures.
    """
    scope = and_(CoverageFile.repository_id == repository_id, on_indexed_file(CoverageFile))
    try:
        count = (
            await session.execute(select(func.count()).select_from(CoverageFile).where(scope))
        ).scalar_one()
        if not count:
            return None
        commit = (
            await session.execute(
                select(CoverageFile.ingested_commit_sha)
                .where(scope)
                .order_by(CoverageFile.ingested_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
    except Exception:  # an aside to the per-test answer; never fail it
        return None
    return {
        "file_count": count,
        "ingested_commit_sha": commit,
        "freshness": {"status": coverage_freshness(commit, indexed_commit)},
    }


async def _stale_measured_tests(
    measured: Mapping[str, Sequence[Mapping[str, Any]]],
    ingested_commit: str | None,
    local_path: str | None,
) -> dict[str, str]:
    """``{test file: reason}`` for measured test files that differ from the measured run.

    Read from git between the measured commit and the checkout's working tree:
    ``test_file_missing`` when the file is deleted, ``test_file_changed`` when
    it is edited. Only what git can prove: without a checkout or a measured
    commit, or when git cannot tell, nothing is flagged. Ceiling: a checkout
    nested below its git root reports root-relative paths, which match nothing.
    """
    from repowise.core.analysis.patch_coverage.stored import _changed_since

    files = {f for rows in measured.values() for row in rows if (f := _runnable_file(row))}
    if not files or not ingested_commit or not local_path or not Path(local_path).is_dir():
        return {}
    since = await asyncio.to_thread(_changed_since, local_path, ingested_commit, None)
    return {
        f: "test_file_changed" if (Path(local_path) / f).is_file() else "test_file_missing"
        for f in sorted(files & (since or set()))
    }


def without_missing_tests(impact: dict[str, Any], deleted: Collection[str] = ()) -> dict[str, Any]:
    """*impact* with only the tests that can still run, its totals recounted.

    Leaves out a row whose test file is gone since the measured run, and one in
    *deleted* (files the change removes). The full population stays on
    :func:`analyze_test_impact`, whose agent readers are told why a row is stale.
    """
    rows = [
        r
        for r in impact["recommendations"]
        if r["stale_reason"] != "test_file_missing"
        and (r["test_file"] or r["test_id"].split("::", 1)[0]) not in deleted
    ]
    return impact | {
        "recommendations": rows,
        "recommendations_total": len(rows),
        "recommendations_emitted": len(rows),
        "recommendations_by_primary_basis": {
            basis: sum(r["basis"] == basis for r in rows) for basis in ("measured", "inferred")
        },
    }


def _runnable_file(row: Mapping[str, Any]) -> str | None:
    """A measured row's test file: its own, or the path part of a ``path::name`` id."""
    if row.get("test_file"):
        return str(row["test_file"])
    test_id = str(row["test_id"])
    return test_id.split("::", 1)[0] if "::" in test_id else None


async def _read_inferred(
    session: AsyncSession, repository_id: str, changed: list[str]
) -> tuple[dict[str, dict[str, Any]], set[str], str | None]:
    """The tests the graph walk reaches per changed path, the test files, and the walk error."""
    from repowise.core.analysis.test_reachability import (
        cached_hub_files,
        cached_test_files,
        tests_reaching_by_tier,
    )

    inference_error: str | None = None
    test_files: frozenset[str] = frozenset()
    try:
        test_files = await cached_test_files(session, repository_id)
        reached_by_file = await tests_reaching_by_tier(
            session,
            repository_id,
            changed,
            test_files=test_files,
            hubs=await cached_hub_files(session, repository_id),
        )
    except Exception as exc:
        reached_by_file = {}
        inference_error = type(exc).__name__
    inferred = {
        path: {
            "tests": list(reached.all_tests or reached.tests),
            "via": reached.via,
            "reach": reached.reach,
            "transitive": reached.transitive,
        }
        for path, reached in reached_by_file.items()
    }
    if inference_error is None:
        from repowise.core.analysis.test_collection import narrow_scopes

        walked = {path: row["tests"] for path, row in inferred.items()}
        for path, tests in (await narrow_scopes(session, repository_id, walked, test_files)).items():
            if tests != walked[path]:
                inferred[path] = {**inferred[path], "tests": tests, "narrowed": True}
    return inferred, test_files, inference_error


def _changed_paths(changed_files: Iterable[str], exclude_spec: Any) -> list[str]:
    return sorted(
        {
            path
            for path in changed_files
            if path and not (exclude_spec and is_excluded(path, exclude_spec))
        }
    )


def assemble_test_impact(
    changed_files: Iterable[str],
    measured_by_file: Mapping[str, Sequence[Mapping[str, Any]]],
    inferred_by_file: Mapping[str, Mapping[str, Any]],
    coverage_summary: Mapping[str, Any],
    *,
    repository_id: str,
    repository: str | None = None,
    indexed_commit: str | None = None,
    exclude_spec: Any = None,
    change_status: Mapping[str, str] | None = None,
    coverage_error: str | None = None,
    inference_error: str | None = None,
    indexed_commit_error: str | None = None,
    repository_test_files: Collection[str] = (),
    aggregate_summary: Mapping[str, Any] | None = None,
    stale_tests: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Fold coverage and reachability evidence into the test-impact result.

    Pure: no I/O. *measured_by_file* maps a changed path to its coverage-map
    rows (``test_id``, optional ``test_file`` and ``source_format``), read only
    when *coverage_summary* reports pairs. *inferred_by_file* maps a changed path
    to ``{"tests": [...], "via": tier}``, both keys required, with ``tests`` the
    uncapped list (``ReachedBy.all_tests``, not the display-capped ``tests``), and
    ``narrowed`` true when a reached conftest was already resolved to its tests,
    and optional ``reach`` and ``transitive`` (from ``ReachedBy``); paths
    outside *changed_files* are ignored. That list is used in the walk's order,
    except where a scope file expanded (below), and inferred recommendations
    keep that order. *coverage_summary* carries ``pair_count``, ``test_count``,
    ``source_file_count``, ``ingested_at``, ``source_format`` and
    ``ingested_commit_sha``. The ``*_error`` arguments
    are the exception type names of a failed read; each marks the analysis degraded.
    *changed_files* is filtered by *exclude_spec* here too.

    *change_status* maps path to ``added``/``modified``/``deleted``/``renamed``.
    A deleted path has no head side to cover, so "no measured tests" there is a
    consequence of the deletion and not a coverage gap. Without it every path is
    treated as present, which is the historical behaviour.

    *repository_test_files* are the repository's test files, which an inferred
    ``conftest.py`` or test-package ``__init__.py`` expands into (the runnable
    ones under its directory). Without them such a file drops out. An expanded
    list is ranked nearest-first and capped at ``MAX_TESTS_PER_TARGET`` per
    changed file, so ``files[*].inferred_tests`` and the recommendations it
    feeds are bounded; ``inferred_tests_total`` and
    ``inference.candidates_before_dedup`` keep the count before the cap.

    *aggregate_summary* is the stored per-file line coverage summary
    (``file_count``, ``ingested_commit_sha``, ``freshness``), read when there
    is no per-test map. It cannot say which test ran a file, so it fills no
    recommendation; ``coverage.aggregate`` says it exists (``None`` otherwise).

    *stale_tests* maps a measured test file to why the checkout no longer
    matches it (``test_file_missing``, ``test_file_changed``): every row carries
    ``stale`` and ``stale_reason``, set only on rows measured coverage alone backs. Measured rows
    match a changed file, not its changed lines, so measured evidence says
    ``match: "file"`` (``None`` on inferred evidence).
    """
    changed = _changed_paths(changed_files, exclude_spec)
    repository = repository or repository_id
    if not changed:
        return {
            "recommendations": [],
            "recommendations_total": 0,
            "recommendations_emitted": 0,
            "recommendations_truncated": False,
            "recommendations_omitted": 0,
            "recommendations_by_primary_basis": {"measured": 0, "inferred": 0},
            "files": [],
            "files_total": 0,
            "files_without_measured_tests": [],
            "unknown_files": [],
            "deleted_files": [],
            "coverage": {
                "status": "unavailable",
                "reason": "no_changed_files",
                "map_present": False,
                "pair_count": 0,
                "test_count": 0,
                "source_file_count": 0,
                "changed_files_total": 0,
                "changed_files_with_measured_tests": 0,
                "changed_files_without_measured_tests": 0,
                "ingested_at": None,
                "source_format": None,
                "aggregate": None,
                "freshness": {
                    "status": "unknown",
                    "reason": "no_changed_files",
                    "ingested_commit": None,
                    "indexed_commit": None,
                },
            },
            "inference": {
                "status": "available",
                "reason": None,
                "changed_files_total": 0,
                "changed_files_with_candidates": 0,
                "candidates_before_dedup": 0,
            },
            "analysis": {
                "status": "partial",
                "stale": False,
                "partial": True,
                "degraded": False,
                "basis_categories": [],
            },
        }
    measured_tests_by_file: dict[str, list[str]] = {path: [] for path in changed}
    inferred_tests_by_file: dict[str, list[str]] = {path: [] for path in changed}
    evidence: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    test_files: dict[tuple[str, str], set[str]] = defaultdict(set)
    # Each inferred test's best place in a walk's ranked list (rank_reaching).
    walk_order: dict[tuple[str, str], int] = {}

    summary = coverage_summary
    map_present = summary.get("pair_count", 0) > 0

    if map_present:
        for path in changed:
            for row in measured_by_file.get(path, ()):
                test_id = str(row["test_id"])
                test_file = row.get("test_file")
                runnable_file = str(test_file or test_id.split("::", 1)[0])
                if exclude_spec and is_excluded(runnable_file, exclude_spec):
                    continue
                measured_tests_by_file[path].append(test_id)
                key = (repository_id, test_id)
                if test_file:
                    test_files[key].add(str(test_file))
                detail = {
                    "basis": "measured",
                    "source_file": path,
                    "via": "coverage-map",
                    "match": "file",
                    "source_format": row.get("source_format"),
                }
                if detail not in evidence[key]:
                    evidence[key].append(detail)

    if inference_error:
        inference_status = "degraded"
        inference_reason: str | None = f"{inference_error}: test_reachability_failed"
    else:
        inference_status = "available"
        inference_reason = None

    inferred_totals_by_file: dict[str, int] = {}
    for path, reached in inferred_by_file.items():
        if path not in inferred_tests_by_file:
            continue
        expanded = expand_test_scopes(reached["tests"], repository_test_files)
        kept_tests = [
            test_id
            for test_id in expanded
            if not (exclude_spec and is_excluded(test_id, exclude_spec))
        ]
        inferred_totals_by_file[path] = len(kept_tests)
        if reached.get("narrowed") or expanded != list(reached["tests"]):
            # A root conftest stands for every test in the repository: rank the
            # expansion nearest-first and keep the walk's own per-target cap.
            kept_tests = rank_reaching(
                path,
                kept_tests,
                reach=reached.get("reach"),
                changed=changed,
                transitive=reached.get("transitive") or (),
            )
            kept_tests = kept_tests[:MAX_TESTS_PER_TARGET]
        for place, test_id in enumerate(kept_tests):
            inferred_tests_by_file[path].append(test_id)
            key = (repository_id, test_id)
            walk_order[key] = min(walk_order.get(key, place), place)
            test_files[key].add(test_id)
            detail = {
                "basis": "inferred",
                "source_file": path,
                "via": reached["via"],
                "match": None,
                "source_format": None,
            }
            if detail not in evidence[key]:
                evidence[key].append(detail)

    recommendations: list[dict[str, Any]] = []
    for (repo_id, test_id), details in evidence.items():
        details.sort(
            key=lambda row: (
                _BASIS_ORDER[row["basis"]],
                row["source_file"],
                row["via"],
            )
        )
        bases = sorted({row["basis"] for row in details}, key=_BASIS_ORDER.__getitem__)
        runnable = {*test_files[(repo_id, test_id)], test_id.split("::", 1)[0]}
        stale_reason = _stale_reason(bases, runnable, stale_tests)
        recommendations.append(
            {
                "test_id": test_id,
                "test_file": sorted(test_files[(repo_id, test_id)])[0]
                if test_files[(repo_id, test_id)]
                else None,
                "repository_id": repo_id,
                "repository": repository,
                "basis": bases[0],
                "bases": bases,
                "source_files": sorted({row["source_file"] for row in details}),
                "evidence": details,
                "stale": stale_reason is not None,
                "stale_reason": stale_reason,
            }
        )
    recommendations.sort(
        key=lambda row: (
            -len(row["source_files"]),
            _BASIS_ORDER[row["basis"]],
            row["repository"],
            walk_order.get((row["repository_id"], row["test_id"]), sys.maxsize),
            row["test_id"],
        )
    )

    matched_files = sum(bool(tests) for tests in measured_tests_by_file.values())
    coverage_reason: str | None
    if coverage_error:
        coverage_status = "degraded"
        coverage_reason = f"{coverage_error}: coverage_query_failed"
    elif not map_present:
        coverage_status = "unavailable"
        coverage_reason = (
            "no_per_test_map_aggregate_available"
            if aggregate_summary
            else "no_per_test_coverage_map"
        )
    elif map_is_truncated(summary):
        # Whole tests were cut at the row cap: a file without measured tests
        # may have had them, so its gaps are withheld rather than reported.
        coverage_status = "degraded"
        coverage_reason = "per_test_coverage_map_truncated"
    elif 0 < matched_files < len(changed):
        coverage_status = "partial"
        coverage_reason = "coverage_map_matches_only_part_of_change"
    else:
        coverage_status = "available"
        coverage_reason = "no_matching_changed_files" if changed and matched_files == 0 else None

    freshness = _freshness(summary.get("ingested_commit_sha"), indexed_commit, indexed_commit_error)
    coverage = {
        "status": coverage_status,
        "reason": coverage_reason,
        "map_present": map_present,
        "pair_count": int(summary.get("pair_count", 0) or 0),
        "test_count": int(summary.get("test_count", 0) or 0),
        "source_file_count": int(summary.get("source_file_count", 0) or 0),
        "changed_files_total": len(changed),
        "changed_files_with_measured_tests": matched_files,
        "changed_files_without_measured_tests": len(changed) - matched_files,
        "ingested_at": _iso(summary.get("ingested_at")),
        "source_format": summary.get("source_format"),
        "freshness": freshness,
        "aggregate": {
            "file_count": int(aggregate_summary.get("file_count") or 0),
            "ingested_commit": aggregate_summary.get("ingested_commit_sha"),
            "freshness": (aggregate_summary.get("freshness") or {}).get("status", "unknown"),
        }
        if aggregate_summary
        else None,
    }
    inference = {
        "status": inference_status,
        "reason": inference_reason,
        "changed_files_total": len(changed),
        "changed_files_with_candidates": sum(bool(tests) for tests in inferred_tests_by_file.values()),
        "candidates_before_dedup": sum(inferred_totals_by_file.values()),
    }

    statuses = dict(change_status or {})
    files = []
    for path in changed:
        measured_tests = sorted(set(measured_tests_by_file[path]))
        inferred_tests = sorted(set(inferred_tests_by_file[path]))
        deleted = statuses.get(path) == "deleted"
        if measured_tests:
            status = "measured"
        elif inferred_tests:
            status = "inferred"
        elif deleted:
            # The path is gone at head. Nothing covers it because there is
            # nothing to cover, which is an answer rather than a missing map.
            status = "deleted"
        else:
            status = "unknown"
        files.append(
            {
                "source_file": path,
                "status": status,
                "change_status": statuses.get(path),
                "head_present": not deleted,
                "measured_tests": measured_tests,
                "measured_tests_total": len(measured_tests),
                "inferred_tests": inferred_tests,
                "inferred_tests_total": inferred_totals_by_file.get(path, len(inferred_tests)),
            }
        )

    stale = freshness["status"] == "stale"
    degraded = (
        coverage_status == "degraded"
        or inference_status == "degraded"
        or bool(indexed_commit_error)
    )
    partial = coverage_status != "available" or inference_status != "available" or stale
    if degraded:
        analysis_status = "degraded"
    elif partial:
        analysis_status = "partial"
    else:
        analysis_status = "available"

    # A deleted path is excluded from both: it has no head side to be
    # uncovered, so counting it as a gap would overstate the coverage debt.
    no_measured = [
        row["source_file"]
        for row in files
        if not row["measured_tests"] and row["status"] != "deleted"
    ]
    unknown = [row["source_file"] for row in files if row["status"] == "unknown"]
    deleted_paths = [row["source_file"] for row in files if row["status"] == "deleted"]
    total = len(recommendations)
    basis_totals = {
        basis: sum(row["basis"] == basis for row in recommendations)
        for basis in ("measured", "inferred")
    }
    return {
        "recommendations": recommendations,
        "recommendations_total": total,
        "recommendations_emitted": total,
        "recommendations_truncated": False,
        "recommendations_omitted": 0,
        "recommendations_by_primary_basis": basis_totals,
        "files": files,
        "files_total": len(files),
        "files_without_measured_tests": no_measured,
        "unknown_files": unknown,
        "deleted_files": deleted_paths,
        "coverage": coverage,
        "inference": inference,
        "analysis": {
            "status": analysis_status,
            "stale": stale,
            "partial": partial,
            "degraded": degraded,
            "basis_categories": sorted(
                {basis for row in recommendations for basis in row["bases"]},
                key=_BASIS_ORDER.__getitem__,
            ),
        },
    }


def _stale_reason(
    bases: Sequence[str], files: Collection[str], stale_tests: Mapping[str, str] | None
) -> str | None:
    """Why a measured-only row's test file differs from the measured run, if it does.

    A row the graph also backs keeps its inferred evidence, which is read live.
    """
    if not stale_tests or list(bases) != ["measured"]:
        return None
    return next((stale_tests[f] for f in sorted(files) if f in stale_tests), None)
