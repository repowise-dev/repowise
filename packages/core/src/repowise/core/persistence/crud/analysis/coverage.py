"""CRUD operations for coverage files (repowise persistence layer)."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from datetime import datetime
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Literal, overload

from sqlalchemy import delete, inspect, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...models import CoverageFile, CoverageIngest, HealthFileMetric, _new_uuid, _now_utc

if TYPE_CHECKING:
    from repowise.core.analysis.health.coverage.discovery import CoverageProvenance
    from repowise.core.analysis.health.coverage.freshness import FreshnessStatus
    from repowise.core.analysis.health.coverage.model import FileCoverage
from .._shared import _BATCH_SIZE
from .health.exclude import _filter_excluded_paths, health_exclude_spec
from .index_presence import on_indexed_file

#: Ingest rows kept per repo for the coverage trend; older ones are pruned on write.
#: One row per measured commit, so identical figures can repeat; the trend read
#: (``load_coverage_history``) collapses consecutive repeats.
COVERAGE_HISTORY_RETENTION: int = 50


async def save_coverage_files(
    session: AsyncSession,
    repository_id: str,
    files: list[Any],
    *,
    source_format: str,
    ingested_commit_sha: str | None = None,
    provenance: CoverageProvenance | None = None,
    ingested_at: datetime | None = None,
) -> None:
    """Replace the indexed files' coverage rows with *files*, and record the ingest.

    A report made while a file is out of the index says nothing about that
    file, so its row stays unless *files* names it.

    Mirrors the delete-then-insert pattern used by the health writers for the
    per-file rows; the ingest row is appended, with the repo-wide figures of
    *files*, unless the newest one already says exactly that at the same
    commit (then it is restamped, see ``_record_ingest``), and ingests past
    ``COVERAGE_HISTORY_RETENTION`` are pruned.
    *files* is a list of ``FileCoverage`` dataclasses (or dicts with the
    same shape). *provenance*, from a writer that resolved the report
    itself, supplies the formats, the path counts and ``mapping_partial``
    (fewer than half the report's files mapped to the repo tree, #1746: a
    property of the ingest, stamped on every row). Without it the ingest
    records ``source_format`` alone and its path counts stay unknown.
    *ingested_at* defaults to now.
    """
    from repowise.core.analysis.health.coverage.discovery import CoverageProvenance

    p = provenance or CoverageProvenance()
    at = ingested_at or _now_utc()
    columns = [_row_columns(f) for f in files]
    mine = CoverageFile.repository_id == repository_id
    await session.execute(delete(CoverageFile).where(mine, on_indexed_file(CoverageFile)))
    paths = [c["file_path"] for c in columns]
    for i in range(0, len(paths), _BATCH_SIZE):
        batch = CoverageFile.file_path.in_(paths[i : i + _BATCH_SIZE])
        await session.execute(delete(CoverageFile).where(mine, batch))
    if await _ingest_is_single_row(session):
        await session.execute(
            delete(CoverageIngest).where(CoverageIngest.repository_id == repository_id)
        )
    await session.flush()

    await _record_ingest(
        session,
        repository_id,
        _ingest_figures(columns, p, source_format),
        at=at,
        commit=ingested_commit_sha,
    )

    for i in range(0, len(columns), _BATCH_SIZE):
        for c in columns[i : i + _BATCH_SIZE]:
            session.add(
                CoverageFile(
                    id=_new_uuid(),
                    repository_id=repository_id,
                    source_format=source_format,
                    ingested_at=at,
                    ingested_commit_sha=ingested_commit_sha,
                    mapping_partial=p.mapping_partial,
                    **c,
                )
            )
        await session.flush()
    await session.flush()  # the ingest row, when *files* is empty
    await _prune_history(session, repository_id)


def _ingest_figures(
    columns: list[dict[str, Any]], p: CoverageProvenance, source_format: str
) -> dict[str, Any]:
    """The ingest row's measured columns: its provenance and repo-wide figures."""
    covered, total, line_pct, branch_pct = _aggregate(
        (
            c["covered_line_count"],
            int(c.get("total_coverable_lines") or 0),
            c.get("branch_coverage_pct"),
        )
        for c in columns
    )
    return {
        "source_formats_json": json.dumps(list(p.source_formats) or [source_format]),
        "report_path_count": p.report_path_count,
        "matched_path_count": p.matched_path_count,
        "unmatched_path_count": p.unmatched_path_count,
        "ambiguous_path_count": p.ambiguous_path_count,
        "unmatched_sample_json": json.dumps(list(p.unmatched_sample)),
        "mapping_partial": p.mapping_partial,
        # No coverable lines is no measurement, which keeps it off the trend.
        "line_coverage_pct": line_pct if total else None,
        "branch_coverage_pct": branch_pct,
        "covered_lines": covered,
        "total_lines": total,
        "scope_json": json.dumps(p.scope.to_dict()) if p.scope is not None else None,
    }


async def load_newest_ingest(session: AsyncSession, repository_id: str) -> CoverageIngest | None:
    return (
        await session.execute(
            select(CoverageIngest)
            .where(CoverageIngest.repository_id == repository_id)
            .order_by(CoverageIngest.ingested_at.desc(), CoverageIngest.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def _record_ingest(
    session: AsyncSession,
    repository_id: str,
    measured: dict[str, Any],
    *,
    at: datetime,
    commit: str | None,
) -> None:
    """Append the ingest, or restamp the newest when it measured exactly this, there.

    The same report ingested again at the same commit (an update that
    re-ingests, a full re-index) is one measurement, not a new trend point.
    The same figures at another commit, or at an unknown one, are a new row:
    restamping would move the base's measurement to the head (a project delta
    would lose its base), or leave a commit on a row whose files name none.
    """
    newest = await load_newest_ingest(session, repository_id)
    if (
        newest is not None
        and commit is not None
        and commit == newest.ingested_commit_sha
        and all(getattr(newest, k) == v for k, v in measured.items())
    ):
        newest.ingested_at = at
        return
    session.add(
        CoverageIngest(
            id=_new_uuid(),
            repository_id=repository_id,
            ingested_at=at,
            ingested_commit_sha=commit,
            **measured,
        )
    )


async def load_ingest_at_commit(
    session: AsyncSession, repository_id: str, commit_sha: str
) -> CoverageIngest | None:
    """The newest ingest measured at *commit_sha*, ``None`` when none was."""
    return (
        await session.execute(
            select(CoverageIngest)
            .where(
                CoverageIngest.repository_id == repository_id,
                CoverageIngest.ingested_commit_sha == commit_sha,
            )
            .order_by(CoverageIngest.ingested_at.desc(), CoverageIngest.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def _prune_history(session: AsyncSession, repository_id: str) -> None:
    """Drop ingests past ``COVERAGE_HISTORY_RETENTION``, oldest first."""
    history = await session.execute(
        select(CoverageIngest.id)
        .where(CoverageIngest.repository_id == repository_id)
        .order_by(CoverageIngest.ingested_at.desc(), CoverageIngest.id.desc())
        .offset(COVERAGE_HISTORY_RETENTION)
    )
    stale = list(history.scalars().all())
    if stale:
        await session.execute(delete(CoverageIngest).where(CoverageIngest.id.in_(stale)))


async def _ingest_is_single_row(session: AsyncSession) -> bool:
    """Whether the live ``coverage_ingests`` still allows one row per repository.

    Local SQLite stores never run Alembic, and the reconciler that upgrades
    them adds columns and indexes but never drops a constraint, so a store
    created before migration 0081 keeps the unique ``repository_id``. There
    the ingest row is replaced rather than appended: the store keeps working
    with a one-point history. Ceiling: such a store gains history only once
    the table is rebuilt (deleting ``.repowise`` and re-indexing does it).
    """

    def _check(sync_session: Any) -> bool:
        uniques = inspect(sync_session.connection()).get_unique_constraints("coverage_ingests")
        return any(u["column_names"] == ["repository_id"] for u in uniques)

    return await session.run_sync(_check)


#: Columns the ingest sets for every row, so a per-file input never overrides them.
_INGEST_COLUMNS = frozenset(
    {
        "id",
        "repository_id",
        "source_format",
        "ingested_at",
        "ingested_commit_sha",
        "mapping_partial",
    }
)


def _row_columns(f: Any) -> dict[str, Any]:
    """Per-file column values from a ``FileCoverage`` or a dict of the same shape."""
    if hasattr(f, "file_path"):
        return {
            "file_path": f.file_path,
            "line_coverage_pct": float(f.line_coverage_pct),
            "branch_coverage_pct": (
                float(f.branch_coverage_pct) if f.branch_coverage_pct is not None else None
            ),
            "covered_lines_json": json.dumps(list(f.covered_lines or [])),
            "total_coverable_lines": int(f.total_coverable_lines or 0),
            "covered_line_count": _covered_count(f),
            "coverable_lines_json": json.dumps(list(getattr(f, "coverable_lines", None) or [])),
            "branch_lines_json": _branch_json(getattr(f, "branch_lines", None)),
        }
    data = dict(f)
    for key in ("covered_lines", "coverable_lines"):
        if key in data:
            data[f"{key}_json"] = json.dumps(list(data.pop(key) or []))
    if "branch_lines" in data:
        data["branch_lines_json"] = _branch_json(data.pop("branch_lines"))
    columns = {
        k: v for k, v in data.items() if k not in _INGEST_COLUMNS and hasattr(CoverageFile, k)
    }
    if columns.get("covered_line_count") is None:
        columns["covered_line_count"] = _derived_count(
            columns.get("line_coverage_pct"), columns.get("total_coverable_lines")
        )
    return columns


#: Every column of ``CoverageFile`` except the per-line blobs (``covered_lines_json``,
#: ``coverable_lines_json``, ``branch_lines_json``). They dominate the table:
#: the covered set alone was 467 KB of the 549 KB stored for this repo's 1,401
#: rows, and only line-level readers need them.
_COVERAGE_SCALAR_COLUMNS = (
    CoverageFile.file_path,
    CoverageFile.source_format,
    CoverageFile.line_coverage_pct,
    CoverageFile.branch_coverage_pct,
    CoverageFile.total_coverable_lines,
    CoverageFile.covered_line_count,
    CoverageFile.mapping_partial,
    CoverageFile.ingested_at,
    CoverageFile.ingested_commit_sha,
)


@overload
async def load_coverage_for_repo(
    session: AsyncSession,
    repository_id: str,
    *,
    file_paths: list[str] | None = ...,
    include_covered_lines: Literal[True] = ...,
) -> list[CoverageFile]: ...


@overload
async def load_coverage_for_repo(
    session: AsyncSession,
    repository_id: str,
    *,
    file_paths: list[str] | None = ...,
    include_covered_lines: Literal[False],
) -> list[Any]: ...


async def load_coverage_for_repo(
    session: AsyncSession,
    repository_id: str,
    *,
    file_paths: list[str] | None = None,
    include_covered_lines: bool = True,
) -> list[Any]:
    """Coverage rows of the indexed files, optionally scoped to *file_paths*.

    ``include_covered_lines=False`` returns ``Row`` objects carrying every
    column except the per-line blobs. They are attribute-accessed exactly
    like the ORM entities, so a caller that reads named fields needs no change,
    but a caller that touches ``covered_lines_json``,
    ``coverable_lines_json`` or ``branch_lines_json`` must ask for them.
    """
    q = (
        select(CoverageFile)
        if include_covered_lines
        else select(*_COVERAGE_SCALAR_COLUMNS)
    ).where(CoverageFile.repository_id == repository_id, on_indexed_file(CoverageFile))
    if file_paths is not None:
        q = q.where(CoverageFile.file_path.in_(file_paths))
    result = await session.execute(q)
    if include_covered_lines:
        return list(result.scalars().all())
    return list(result.all())


def _branch_json(lines: dict | None) -> str | None:
    """``{"line": [taken, total]}`` compact, ``None`` when there is no per-line branch data."""
    if not lines:
        return None
    return json.dumps({str(k): list(v) for k, v in lines.items()}, separators=(",", ":"))


def _branch_lines(raw: str | None) -> dict[int, tuple[int, int]]:
    try:
        data = json.loads(raw) if raw else {}
        return {int(k): (int(v[0]), int(v[1])) for k, v in data.items()}
    except (ValueError, TypeError, AttributeError, IndexError):
        return {}


def _line_list(raw: str | None) -> list[int]:
    try:
        return [int(n) for n in json.loads(raw)] if raw else []
    except (ValueError, TypeError):
        return []


def _covered_count(row: Any) -> int:
    """Covered lines in a row or ``FileCoverage``: its count, else derived.

    Parsed reports carry the count. Derivation from the rounded percentage is
    left for rows written before the column and for sources that state only a
    percentage; it is exact below 10,000 coverable lines, where two-decimal
    rounding cannot move the product by half a line.
    """
    count = getattr(row, "covered_line_count", None)
    if count is not None:
        return int(count)
    return _derived_count(row.line_coverage_pct, row.total_coverable_lines)


def _derived_count(pct: float | None, total: int | None) -> int:
    return round(float(pct or 0.0) / 100.0 * int(total or 0))


def coverage_row_dict(row: Any, *, include_covered_lines: bool) -> dict[str, Any]:
    """A stored coverage row as every surface sends it.

    ``include_covered_lines=False`` omits the per-line array, and is required
    for a row read with ``include_covered_lines=False``: that row carries no
    ``covered_lines_json`` at all. ``covered_line_count`` is sent either way.
    """
    out: dict[str, Any] = {
        "file_path": row.file_path,
        "source_format": row.source_format,
        "line_coverage_pct": row.line_coverage_pct,
        "branch_coverage_pct": row.branch_coverage_pct,
    }
    if include_covered_lines:
        out["covered_lines"] = _line_list(row.covered_lines_json)
    out["total_coverable_lines"] = row.total_coverable_lines
    out["covered_line_count"] = _covered_count(row)
    out["ingested_at"] = row.ingested_at.isoformat() if row.ingested_at else None
    out["ingested_commit_sha"] = row.ingested_commit_sha
    return out


def coverage_by_module(rows: list[Any]) -> list[dict[str, Any]]:
    """Stored rows rolled up by directory, worst covered first.

    *rows* must be every row for the repo, for the same reason as
    :func:`get_coverage_summary`.
    """
    modules: dict[str, dict[str, int]] = {}
    for r in rows:
        mod = r.file_path.rsplit("/", 1)[0] if "/" in r.file_path else "(root)"
        bucket = modules.setdefault(mod, {"covered": 0, "total": 0, "files": 0})
        bucket["files"] += 1
        bucket["total"] += r.total_coverable_lines
        bucket["covered"] += _covered_count(r)
    out = [
        {
            "module": name,
            "files": v["files"],
            "covered_lines": v["covered"],
            "total_lines": v["total"],
            "line_coverage_pct": round(v["covered"] / v["total"] * 100.0, 2) if v["total"] else 0.0,
        }
        for name, v in modules.items()
    ]
    out.sort(key=lambda x: x["line_coverage_pct"])
    return out


def file_coverage_from_row(row: Any) -> FileCoverage:
    """A stored row as the parsers' ``FileCoverage``, the one row-to-model conversion."""
    from repowise.core.analysis.health.coverage.model import FileCoverage

    return FileCoverage(
        file_path=row.file_path,
        line_coverage_pct=row.line_coverage_pct,
        branch_coverage_pct=row.branch_coverage_pct,
        covered_lines=_line_list(row.covered_lines_json),
        total_coverable_lines=row.total_coverable_lines or 0,
        coverable_lines=_line_list(getattr(row, "coverable_lines_json", None)),
        covered_line_count=getattr(row, "covered_line_count", None),
        branch_lines=_branch_lines(getattr(row, "branch_lines_json", None)),
    )


async def load_file_coverage(
    session: AsyncSession,
    repository_id: str,
    *,
    file_paths: list[str] | None = None,
) -> dict[str, FileCoverage]:
    """Stored coverage as ``{path: FileCoverage}``, line sets included."""
    rows = await load_coverage_for_repo(session, repository_id, file_paths=file_paths)
    return {row.file_path: file_coverage_from_row(row) for row in rows}


async def has_branch_lines(session: AsyncSession, repository_id: str) -> bool:
    """Whether any stored row keeps per-line branch counts."""
    found = await session.scalar(
        select(CoverageFile.id)
        .where(
            CoverageFile.repository_id == repository_id,
            on_indexed_file(CoverageFile),
            CoverageFile.branch_lines_json.is_not(None),
        )
        .limit(1)
    )
    return found is not None


async def load_coverage_map(session: AsyncSession, repository_id: str) -> dict[str, dict]:
    """Stored coverage in the shape ``HealthAnalyzer`` takes as ``coverage_map``.

    Files outside the index too: one that returns this run is scored with it.
    """
    from repowise.core.analysis.health.coverage.model import coverage_map_entry

    # Both line sets: per-function coverage divides covered by executable lines.
    result = await session.execute(
        select(
            *_COVERAGE_SCALAR_COLUMNS,
            CoverageFile.covered_lines_json,
            CoverageFile.coverable_lines_json,
        ).where(
            CoverageFile.repository_id == repository_id
        )
    )
    return {
        row.file_path: coverage_map_entry(file_coverage_from_row(row), row.source_format)
        for row in result.all()
    }


async def files_scored_with_other_coverage(
    session: AsyncSession, repository_id: str
) -> set[str]:
    """The files whose stored score read other percentages than the stored coverage has.

    Ceiling: a report that covers other lines of the same share is not seen here.
    """
    from repowise.core.analysis.health.coverage.model import measured_share

    covered = {
        path: (measured_share(line, total), branch)
        for path, line, branch, total in await session.execute(
            select(
                CoverageFile.file_path,
                CoverageFile.line_coverage_pct,
                CoverageFile.branch_coverage_pct,
                CoverageFile.total_coverable_lines,
            ).where(CoverageFile.repository_id == repository_id)
        )
    }
    scored = await session.execute(
        select(
            HealthFileMetric.file_path,
            HealthFileMetric.line_coverage_pct,
            HealthFileMetric.branch_coverage_pct,
        ).where(
            HealthFileMetric.repository_id == repository_id,
            # A file nothing scored reads no coverage.
            HealthFileMetric.score.is_not(None),
        )
    )
    return {
        path for path, line, branch in scored if (line, branch) != covered.get(path, (None, None))
    }


def empty_coverage_summary() -> dict[str, Any]:
    """The summary's shape when nothing is stored: no measurement, not zero percent."""
    return {
        "file_count": 0,
        "covered_lines": 0,
        "total_lines": 0,
        "line_coverage_pct": None,
        "branch_coverage_pct": None,
        "source_format": None,
        "source_formats": [],
        "mapping_partial": None,
        "ingested_at": None,
        "ingested_commit_sha": None,
        "report_paths": None,
        "freshness": None,
        "unreported_file_count": 0,
        "unreported_files": [],
    }


def _report_paths(ingest: CoverageIngest | None) -> dict[str, Any] | None:
    """How the report's own file entries mapped; ``None`` when the ingest did not record it."""
    if ingest is None or ingest.report_path_count is None:
        return None
    try:
        sample = [str(p) for p in json.loads(ingest.unmatched_sample_json or "[]")]
    except (ValueError, TypeError):
        sample = []
    return {
        "total": ingest.report_path_count,
        "matched": ingest.matched_path_count or 0,
        "unmatched": ingest.unmatched_path_count or 0,
        "ambiguous": ingest.ambiguous_path_count or 0,
        "unmatched_sample": sample,
    }


def _source_formats(ingest: CoverageIngest | None, fallback: str | None) -> list[str]:
    if ingest is not None:
        try:
            formats = [str(f) for f in json.loads(ingest.source_formats_json or "[]")]
        except (ValueError, TypeError):
            formats = []
        if formats:
            return formats
    return [fallback] if fallback else []


def _aggregate(
    parts: Iterable[tuple[int, int, float | None]],
) -> tuple[int, int, float, float | None]:
    """Repo-wide ``(covered, total, line %, branch %)`` from per-file figures.

    *parts* is ``(covered lines, coverable lines, branch %)`` per file. Branch
    coverage is weighted by coverable lines, over the files that report it.
    """
    covered = 0
    total = 0
    branch_sum = 0.0
    branch_weight = 0
    for file_covered, file_total, branch in parts:
        covered += file_covered
        total += file_total
        if branch is not None:
            weight = max(file_total, 1)
            branch_sum += branch * weight
            branch_weight += weight
    line_pct = round(covered / total * 100.0, 2) if total else 0.0
    branch_pct = round(branch_sum / branch_weight, 2) if branch_weight else None
    return covered, total, line_pct, branch_pct


async def load_coverage_history(
    session: AsyncSession,
    repository_id: str,
    *,
    limit: int = COVERAGE_HISTORY_RETENTION,
) -> list[dict[str, Any]]:
    """The newest *limit* ingests' repo-wide figures, oldest first, for a trend.

    Rows written before the figures existed are skipped, and so are partial
    ingests: their figure is a subset's coverage, not the repository's.
    Consecutive rows with the same figures collapse into the newest of them.
    """
    result = await session.execute(
        select(
            CoverageIngest.ingested_at,
            CoverageIngest.ingested_commit_sha,
            CoverageIngest.line_coverage_pct,
            CoverageIngest.branch_coverage_pct,
        )
        .where(
            CoverageIngest.repository_id == repository_id,
            CoverageIngest.line_coverage_pct.is_not(None),
            CoverageIngest.mapping_partial.is_(False),
        )
        .order_by(CoverageIngest.ingested_at.desc(), CoverageIngest.id.desc())
        .limit(limit)
    )
    points: list[dict[str, Any]] = []
    for row in reversed(result.all()):
        point = {
            "ingested_at": row.ingested_at.isoformat(),
            "ingested_commit_sha": row.ingested_commit_sha,
            "line_coverage_pct": row.line_coverage_pct,
            "branch_coverage_pct": row.branch_coverage_pct,
        }
        figures = (row.line_coverage_pct, row.branch_coverage_pct)
        if points and (points[-1]["line_coverage_pct"], points[-1]["branch_coverage_pct"]) == (
            figures
        ):
            points[-1] = point
        else:
            points.append(point)
    return points


async def get_coverage_summary(
    session: AsyncSession,
    repository_id: str,
    *,
    rows: list[Any] | None = None,
    reference_commit: str | None = None,
) -> dict[str, Any]:
    """Repo-level coverage aggregate. Returns an empty shape when no rows.

    *rows* lets a caller that has already loaded the coverage table hand it
    over instead of paying for a second full read. It must be exactly what this
    function would have read itself — ``load_coverage_for_repo(repository_id)``,
    i.e. **every** row for the repo. Handing over a subset (a ``file_paths=``
    read, say) would silently report that subset's coverage as the repo's.

    *reference_commit* is the commit the caller is describing (the indexed
    tree, usually); ``freshness`` says whether the coverage was measured there
    (``coverage_freshness``). ``report_paths`` is how the report's own entries
    mapped to the repository, ``None`` for an ingest that did not record it.
    """
    from repowise.core.analysis.health.coverage.freshness import coverage_freshness

    if rows is None:
        rows = await load_coverage_for_repo(
            session, repository_id, include_covered_lines=False
        )
    if not rows:
        return empty_coverage_summary()
    ingest = await load_newest_ingest(session, repository_id)
    covered, total, line_pct, branch_pct = _aggregate(
        (_covered_count(r), r.total_coverable_lines, r.branch_coverage_pct) for r in rows
    )
    latest = max(rows, key=lambda r: r.ingested_at)
    # A partial ingest is a whole-table property: every row of the latest
    # delete-then-insert batch carries the same flag, so any row reports the
    # table's. Rows written before the flag existed read False (column
    # default), which is correct for complete legacy ingests.
    mapping_partial = bool(getattr(latest, "mapping_partial", False))
    status: FreshnessStatus = coverage_freshness(latest.ingested_commit_sha, reference_commit)
    unreported = await _unreported_production_files(session, repository_id, rows, ingest)
    return {
        "file_count": len(rows),
        "covered_lines": covered,
        "total_lines": total,
        "line_coverage_pct": line_pct,
        "branch_coverage_pct": branch_pct,
        "source_format": latest.source_format,
        "source_formats": _source_formats(ingest, latest.source_format),
        "mapping_partial": mapping_partial,
        "ingested_at": latest.ingested_at,
        "ingested_commit_sha": latest.ingested_commit_sha,
        "report_paths": _report_paths(ingest),
        "freshness": {"status": status, "indexed_commit": reference_commit},
        "unreported_file_count": len(unreported),
        "unreported_files": unreported[:_UNREPORTED_SAMPLE],
    }


#: How many unreported files the summary names; the count says how many there are.
_UNREPORTED_SAMPLE = 5


async def _unreported_production_files(
    session: AsyncSession, repository_id: str, rows: list[Any], ingest: CoverageIngest | None
) -> list[str]:
    """Indexed production files the stored report has no row for, sorted (#5873).

    A report names only the files its run loaded, so a Go profile without
    ``-coverpkg`` or a JS run without an all-files option leaves out the
    least-tested ones and its percentage reads as complete. Production is the
    stored ``code_origin``; a file with no code lines (``nloc`` 0, an empty
    ``__init__.py``) has nothing to cover; and only a type the report measured
    counts, as patch coverage's ``not_in_report`` does. A file the ingest's
    ``coverage.ignore`` left out was dropped on purpose, so it is not listed,
    nor is one the repository's ``exclude_patterns`` keep out of health.
    A file of declarations only (Go types, a TS interface file) has ``nloc``
    but nothing a report measures, and is still listed.
    """
    from repowise.core.analysis.patch_coverage.stored import ingest_scope

    scope = ingest_scope(ingest) if ingest is not None else None
    result = await session.execute(
        select(
            HealthFileMetric.file_path, HealthFileMetric.code_origin, HealthFileMetric.nloc
        ).where(
            HealthFileMetric.repository_id == repository_id,
            HealthFileMetric.code_origin == "production",
            HealthFileMetric.nloc > 0,
        )
    )
    indexed = _filter_excluded_paths(
        result.all(), await health_exclude_spec(session, repository_id)
    )
    return unreported_production_files(
        ({"file_path": r.file_path, "code_origin": r.code_origin, "nloc": r.nloc} for r in indexed),
        (r.file_path for r in rows),
        ignore=scope.ignore if scope else (),
    )


def unreported_production_files(
    metrics: Iterable[Mapping[str, Any]],
    reported: Iterable[str],
    *,
    ignore: Iterable[str] = (),
) -> list[str]:
    """The coverage summary's unreported files, over plain rows (#5873).

    *metrics* are per-file health rows with ``file_path``, ``code_origin`` and
    ``nloc``; *reported* are the paths the coverage report has rows for;
    *ignore* is the ingest's ``coverage.ignore`` patterns. A row with no stored
    ``code_origin`` (written before it was stored) is judged by
    :func:`~repowise.core.code_origin.path_origin`. The caller leaves out the
    rows the repository's ``exclude_patterns`` keep out of health, as the
    stored health rows already do. Sorted.
    """
    import pathspec

    from repowise.core.code_origin import path_origin

    ignored = pathspec.PathSpec.from_lines("gitwildmatch", ignore)
    reported = set(reported)
    measured = {PurePosixPath(p).suffix for p in reported}
    return sorted(
        path
        for row in metrics
        if (path := row.get("file_path"))
        and (row.get("code_origin") or path_origin(path)) == "production"
        and (row.get("nloc") or 0) > 0
        and path not in reported
        and PurePosixPath(path).suffix in measured
        and not ignored.match_file(path)
    )
