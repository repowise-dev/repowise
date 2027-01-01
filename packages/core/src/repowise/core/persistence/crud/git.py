"""CRUD operations for the git domain (repowise persistence layer).

Split out of the former monolithic ``crud.py``; ``crud/__init__.py`` re-exports
every public name, so existing imports are unaffected.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import ColumnElement, and_, delete, func, or_, select, text, update
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncSession

from ...analysis.health.signals import HISTORY_MIN_COMMITS as _HISTORY_MIN_COMMITS
from ...analysis.health.signals import history_basis as _history_basis
from ...co_change import CoChangePartner, parse_partners
from ...git_row import MEASURED_KEY
from ..batches import chunked
from ..models import (
    Change,
    FixEvent,
    GitCommit,
    GitCommitFile,
    GitCommitHealthDelta,
    GitCommitHealthFinding,
    GitCommitHealthScan,
    GitFunctionBlame,
    GitMetadata,
    Repository,
    _new_uuid,
    _now_utc,
)
from ..sql import LIKE_ESCAPE, escape_like
from ._shared import (
    _BATCH_SIZE,
    UpsertGate,
    _batch_delete_in,
    _batch_upsert_keyed,
    _row_inserter,
    _row_updater,
)
from .history import CommitFilter, commit_filter_clauses

# ---------------------------------------------------------------------------
# GitMetadata CRUD
# ---------------------------------------------------------------------------


def code_file_rows(repository_id: str) -> ColumnElement[bool]:
    """``where`` clause for a repository's code-file git rows.

    Repo-wide ownership, bus-factor and module rollups count only these: a
    ``history_only`` row (a doc or config file) carries commit counts, not
    ownership signal.
    """
    return and_(GitMetadata.repository_id == repository_id, GitMetadata.history_only.is_(False))


async def upsert_git_metadata(
    session: AsyncSession,
    *,
    repository_id: str,
    file_path: str,
    **kwargs: object,
) -> GitMetadata:
    """Create or update a single GitMetadata row."""
    result = await session.execute(
        select(GitMetadata).where(
            GitMetadata.repository_id == repository_id,
            GitMetadata.file_path == file_path,
        )
    )
    existing = result.scalar_one_or_none()

    if existing is not None:
        for key, val in kwargs.items():
            if hasattr(existing, key):
                setattr(existing, key, val)
        existing.updated_at = _now_utc()
    else:
        existing = GitMetadata(
            id=_new_uuid(),
            repository_id=repository_id,
            file_path=file_path,
            **{k: v for k, v in kwargs.items() if hasattr(GitMetadata, k)},
        )
        session.add(existing)

    await session.flush()
    return existing


async def get_git_metadata(
    session: AsyncSession, repository_id: str, file_path: str
) -> GitMetadata | None:
    """Return GitMetadata for a specific file, or None."""
    result = await session.execute(
        select(GitMetadata).where(
            GitMetadata.repository_id == repository_id,
            GitMetadata.file_path == file_path,
        )
    )
    return result.scalar_one_or_none()


async def get_git_metadata_bulk(
    session: AsyncSession, repository_id: str, file_paths: list[str]
) -> dict[str, GitMetadata]:
    """Return a dict of file_path → GitMetadata for the given paths."""
    if not file_paths:
        return {}
    # Batched to stay under SQLite parameter limits (999 on SQLite < 3.32);
    # callers pass unbounded path sets.
    out: dict[str, GitMetadata] = {}
    unique_paths = list(dict.fromkeys(file_paths))
    for i in range(0, len(unique_paths), _BATCH_SIZE):
        result = await session.execute(
            select(GitMetadata).where(
                GitMetadata.repository_id == repository_id,
                GitMetadata.file_path.in_(unique_paths[i : i + _BATCH_SIZE]),
            )
        )
        for gm in result.scalars().all():
            out[gm.file_path] = gm
    return out


async def get_co_change_partners(
    session: AsyncSession, repository_id: str, file_paths: Sequence[str]
) -> dict[str, list[CoChangePartner]]:
    """``{file: its stored co-change partners}`` for *file_paths*, reading only that column."""
    out: dict[str, list[CoChangePartner]] = {}
    unique_paths = list(dict.fromkeys(file_paths))
    for i in range(0, len(unique_paths), _BATCH_SIZE):
        result = await session.execute(
            select(GitMetadata.file_path, GitMetadata.co_change_partners_json).where(
                GitMetadata.repository_id == repository_id,
                GitMetadata.file_path.in_(unique_paths[i : i + _BATCH_SIZE]),
            )
        )
        for file_path, raw in result.all():
            if partners := parse_partners(raw):
                out[file_path] = partners
    return out


async def get_all_git_metadata(session: AsyncSession, repository_id: str) -> dict[str, GitMetadata]:
    """Return all GitMetadata rows for a repository."""
    result = await session.execute(
        select(GitMetadata).where(GitMetadata.repository_id == repository_id)
    )
    return {gm.file_path: gm for gm in result.scalars().all()}


async def get_hotspot_file_paths(session: AsyncSession, repository_id: str) -> set[str]:
    """The file paths git flagged ``is_hotspot``, as a set.

    One scalar column, no entity hydration: every caller wants membership, and
    :func:`get_all_git_metadata` would load each row's full ORM object to answer
    it. Shared rather than inlined because the hotspot set defines what
    ``hotspot_health`` averages over, and a surface that scopes it differently
    silently answers a different question — which is how the KPI came to have
    four implementations.
    """
    result = await session.execute(
        select(GitMetadata.file_path).where(
            GitMetadata.repository_id == repository_id,
            GitMetadata.is_hotspot.is_(True),
        )
    )
    return {row[0] for row in result.all() if row[0] is not None}


async def get_short_history_paths(session: AsyncSession, repository_id: str) -> set[str]:
    """The files whose recorded history ``signals.history_basis`` reads as short."""
    result = await session.execute(
        select(
            GitMetadata.file_path, GitMetadata.commit_count_total, GitMetadata.history_only
        ).where(
            GitMetadata.repository_id == repository_id,
            GitMetadata.commit_count_total < _HISTORY_MIN_COMMITS,
        )
    )
    return {row.file_path for row in result.all() if _history_basis(row)}


#: The git fields dead-code confidence is scored from
#: (``analyzer._make_unreachable_finding`` and its sibling detectors), and the
#: hotspot verdict the untested markers read (``analysis.health.neighbours``).
_DEAD_CODE_GIT_FIELDS = (
    "commit_count_90d",
    "last_commit_at",
    "age_days",
    "primary_owner_name",
    "is_hotspot",
)


def _as_aware_utc(value: datetime | None) -> datetime | None:
    """Treat a naive stored timestamp as the UTC it was written as."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


def git_metadata_dict(row: GitMetadata) -> dict:
    """A stored row in the shape the git indexer hands analysis.

    Keys are the column names the indexer writes; JSON columns stay as their
    stored strings. Timestamps come back aware UTC like fresh ones: SQLite
    returns them naive, and callers merge stored rows with fresh ones.
    """
    out: dict = {}
    for col in row.__table__.columns:
        if col.name in ("id", "repository_id"):
            continue
        value = getattr(row, col.name, None)
        out[col.name] = _as_aware_utc(value) if isinstance(value, datetime) else value
    return out


async def get_dead_code_git_fields(session: AsyncSession, repository_id: str) -> dict[str, dict]:
    """Return ``{file_path: {field: value}}`` for the dead-code scoring fields.

    The incremental update path re-indexes git metadata for the *changed* files
    only, so the dead-code analyzer otherwise sees an empty dict for every
    unchanged file — which lands each one on the ``commit_count_90d == 0``
    branch of the confidence ladder (0.7) however
    actively the file is committed to. This supplies the stored value instead.

    Deliberately a few narrow columns rather than ``get_all_git_metadata``'s
    whole ORM rows: this runs on every update over every file in the repo, and
    hydrating 60k full rows to read these is the cost that was just taken
    out of ``backfill_related_pages``.

    For idle files the values are the last run's: this run's are stored after
    analysis, so the caller lays them over these (``git_decay_map``).

    ``last_commit_at`` comes back tz-aware. SQLite drops the offset from
    ``DateTime(timezone=True)``, and the analyzer merges these rows with freshly
    read git metadata, which *is* aware — so a naive value here meets an aware
    one in ``datetime.now(UTC) - last_commit`` and in the ``>`` that picks a
    package's newest commit, and raises ``TypeError``. The dead-code phase
    catches broadly, so the whole analysis was skipped for a one-line warning
    and every finding kept its previous verdict. Normalizing at the read is what
    keeps that from reaching either site.
    """
    rows = await _git_fields(session, repository_id, _DEAD_CODE_GIT_FIELDS)
    for row in rows.values():
        row["last_commit_at"] = _as_aware_utc(row["last_commit_at"])
    return rows


async def _git_fields(
    session: AsyncSession, repository_id: str, fields: tuple[str, ...]
) -> dict[str, dict[str, Any]]:
    rows = await session.execute(
        select(GitMetadata.file_path, *(getattr(GitMetadata, f) for f in fields)).where(
            GitMetadata.repository_id == repository_id
        )
    )
    return {path: dict(zip(fields, values, strict=True)) for path, *values in rows}


#: What ``git_indexer.enrich.compute_percentiles`` ranks a file by.
_RANKED_GIT_FIELDS = (
    "temporal_hotspot_score",
    "commit_count_90d",
    "history_only",
    "change_entropy",
    "co_change_mass",
    "prior_defect_count",
)


async def get_ranked_git_fields(session: AsyncSession, repository_id: str) -> dict[str, dict]:
    """``{file_path: {field: value}}``: what files are ranked by, and the last hotspot flag."""
    return await _git_fields(session, repository_id, (*_RANKED_GIT_FIELDS, "is_hotspot"))


# Repo-wide-walk signals (co-change pairs, Hassan entropy). A pass that did
# not run the walk — ESSENTIAL tier, or an incremental update without the
# tracked-file set — reports the empty default for these; overwriting blindly
# wiped the init-computed values for exactly the files that change most.
# A row lists the fields its pass did read (``MEASURED_KEY``): those are written, empty too.
_WALK_FIELD_EMPTIES: dict[str, tuple] = {
    "co_change_partners_json": ("[]", "", None),
    "co_change_partner_count": (0, None),
    "co_change_mass": (0, 0.0, None),
    "change_entropy": (0, 0.0, None),
    # AI line share comes from the whole trace file, merged only into files
    # reindexed this pass. Preserve a prior non-empty share when a transient
    # trace-read failure (or a pass that couldn't read traces) would otherwise
    # write the zero default — same defensive contract as the walk fields.
    "agent_line_count": (0, None),
    "agent_line_model_json": ("{}", "", None),
}


#: The columns an upsert may write on a stored row.
_GIT_METADATA_COLUMNS = tuple(
    attr.key
    for attr in GitMetadata.__mapper__.column_attrs
    if attr.key not in ("id", "repository_id", "file_path", "created_at", "updated_at")
)


def _git_metadata_values(stored: Mapping[str, Any], meta: dict) -> dict[str, Any]:
    """The fields of *meta* to write over the row that holds *stored*."""
    values: dict[str, Any] = {}
    # A history-tier row is whole, and never has these signals.
    measured = _WALK_FIELD_EMPTIES if meta.get("history_only") else meta.get(MEASURED_KEY, ())
    for key, val in meta.items():
        if key not in stored:
            continue
        current = stored[key]
        empties = None if key in measured else _WALK_FIELD_EMPTIES.get(key)
        if empties is not None and val in empties and current not in (None, *empties):
            continue  # keep the previously computed signal
        if isinstance(val, datetime) and _as_aware_utc(current) == _as_aware_utc(val):
            val = current  # the same instant: SQLite hands it back without its offset
        values[key] = val
    return values


def _update_git_metadata(existing: GitMetadata, meta: dict) -> None:
    stored = {key: getattr(existing, key) for key in _GIT_METADATA_COLUMNS}
    for key, val in _git_metadata_values(stored, meta).items():
        setattr(existing, key, val)
    existing.updated_at = _now_utc()


async def upsert_git_metadata_bulk(
    session: AsyncSession,
    repository_id: str,
    metadata_list: list[dict],
) -> None:
    """Bulk upsert git metadata rows in batches.

    A row whose values did not move is not written, and keeps its ``updated_at``.
    """
    columns = [getattr(GitMetadata, name) for name in _GIT_METADATA_COLUMNS]
    rows = await session.execute(
        select(GitMetadata.file_path, *columns).where(GitMetadata.repository_id == repository_id)
    )
    stored = {row[0]: tuple(row[1:]) for row in rows}

    def values(meta: dict) -> dict[str, Any]:
        current = stored[meta.get("file_path", "")]
        return _git_metadata_values(dict(zip(_GIT_METADATA_COLUMNS, current, strict=True)), meta)

    await _batch_upsert_keyed(
        session,
        GitMetadata,
        metadata_list,
        prefilter=(GitMetadata.repository_id == repository_id,),
        item_key_fn=lambda meta: meta.get("file_path", ""),
        row_key_fn=lambda row: row.file_path,
        update_fn=_update_git_metadata,
        insert_fn=_row_inserter(GitMetadata, repository_id),
        batch_size=_BATCH_SIZE,
        gate=UpsertGate(
            key_column=GitMetadata.file_path,
            columns=_GIT_METADATA_COLUMNS,
            item_values_fn=values,
            prefetched=stored,
            stamp={"updated_at": _now_utc()},
        ),
    )


def split_blame_line_shares(connection: Connection) -> int:
    """Move blame line shares stored as commit shares into ``primary_owner_line_pct``.

    Before that column existed, blame overwrote ``primary_owner_commit_pct``
    with the blame owner's share of current lines, and a file without new
    commits is never re-walked to fix it. Such a row is recognisable from its
    own stored data: the value is not the owner's share of the file's commits
    per ``top_authors_json`` / ``commit_count_total``. Those rows get the value
    as their line share and the owner's commit share (None when they have no
    counted commits); every other row, including all commit-only rows, is left
    alone. Sync so both Alembic and the SQLite schema reconciler can run it,
    once, when the column is added. Returns the number of rows moved.
    """
    rows = connection.execute(
        text(
            "SELECT id, primary_owner_name, primary_owner_commit_pct, commit_count_total, "
            "top_authors_json FROM git_metadata "
            "WHERE primary_owner_commit_pct IS NOT NULL AND primary_owner_line_pct IS NULL"
        )
    ).all()
    moves: list[dict] = []
    for row_id, owner, stored_pct, total, authors_json in rows:
        try:
            authors = json.loads(authors_json or "[]")
        except ValueError:
            continue
        if not authors or not total:
            continue  # nothing to check the value against
        own = next((a.get("commit_count", 0) for a in authors if a.get("name") == owner), 0)
        commit_pct = own / total if own else None
        if commit_pct is not None and abs(commit_pct - stored_pct) < 1e-9:
            continue
        moves.append({"id": row_id, "line_pct": stored_pct, "commit_pct": commit_pct})
    if moves:
        connection.execute(
            text(
                "UPDATE git_metadata SET primary_owner_line_pct = :line_pct, "
                "primary_owner_commit_pct = :commit_pct WHERE id = :id"
            ),
            moves,
        )
    return len(moves)


async def delete_excluded_git_metadata(
    session: AsyncSession,
    repository_id: str,
    repo_path: Path | str,
    exclude_patterns: Iterable[str],
) -> list[str]:
    """Delete the rows of files the git indexer leaves out; return their paths.

    The ranks of the files left still count them: :func:`recompute_git_percentiles` follows.
    """
    from repowise.core.ingestion.traverser import _compile_gitignore, repowise_ignore_lines

    lines = [*repowise_ignore_lines(Path(repo_path)), *exclude_patterns]
    if not lines:
        return []
    spec = _compile_gitignore(lines)
    of_repo = GitMetadata.repository_id == repository_id
    stored = await session.scalars(select(GitMetadata.file_path).where(of_repo))
    excluded = [path for path in stored if spec.match_file(path)]
    await _batch_delete_in(
        session, GitMetadata, GitMetadata.file_path, excluded, prefilter=(of_repo,)
    )
    return excluded


async def recompute_git_percentiles(
    session: AsyncSession,
    repository_id: str,
) -> int:
    """Recompute churn_percentile, is_hotspot, and the history percentiles in SQL.

    Called after incremental updates so that percentile rankings stay fresh
    without a full ``repowise init``.  Returns the number of rows updated.

    Primary churn ranking signal is temporal_hotspot_score (exponentially decayed
    churn); commit_count_90d is the tiebreak. Works on both SQLite (3.25+) and
    PostgreSQL.

    ``prior_defect_pct`` ranks over the whole table, ties sharing a rank, since
    a file with no fixes in the window is a measured zero.

    ``change_entropy_pct`` and ``co_change_scatter_pct`` mirror
    ``enrich._rank_within_eligible``: ``ROW_NUMBER`` over the files carrying a
    positive signal, over how many of them there are. Ranking them over the
    whole table instead gives a file a different percentile here than the
    Python path gives it, and a gate at 0.80 turns that into findings that
    appear and disappear on an unchanged tree.

    Every ranking is over code rows: ``history_only`` rows (non-code files)
    carry counts and authors but no rank, and read 0 / not-a-hotspot.

    Hotspot classification mirrors ``enrich.meets_hotspot_floors`` (issue #361):
    the repo-relative top-quartile gate AND the absolute activity floors —
    keep the two paths in sync.
    """
    from repowise.core.ingestion.git_indexer._constants import (
        HOTSPOT_HIGH_COMMITS_90D,
        HOTSPOT_MIN_COMMITS_90D,
        HOTSPOT_MIN_TEMPORAL_SCORE,
    )

    row_count = await session.scalar(
        select(func.count()).select_from(GitMetadata).where(
            GitMetadata.repository_id == repository_id
        )
    )
    if not row_count:
        return 0

    # Ties rank by path in code-point order, as the Python ranker sorts them;
    # a Postgres locale collation would order the same paths differently.
    #
    # ``ranks`` is computed once and joined by id. A correlated subquery per
    # column re-runs the CTE scan for every updated row on PostgreSQL, which
    # is quadratic in the file count (minutes to hours on a large repo).
    # SQLite keeps the correlated form, which it plans well (86k rows in
    # about 8 s, as before), since ``UPDATE ... FROM`` needs SQLite 3.33 and
    # some distro Pythons still predate it.
    bind = session.get_bind()
    if bind.dialect.name == "postgresql":
        path_order = 'file_path COLLATE "C"'
        rank = "ranks.{}"
        target = "FROM ranks WHERE git_metadata.id = ranks.id"
    else:
        path_order = "file_path"
        rank = "(SELECT {} FROM ranks WHERE ranks.id = git_metadata.id)"
        target = "WHERE repository_id = :repo_id"
    sql = """
WITH ranked AS (
  SELECT id,
    PERCENT_RANK() OVER (
      PARTITION BY repository_id
      ORDER BY COALESCE(temporal_hotspot_score, 0.0), commit_count_90d
    ) AS prank
  FROM git_metadata
  WHERE repository_id = :repo_id AND NOT history_only
),
entropy_ranked AS (
  SELECT id,
    (ROW_NUMBER() OVER (ORDER BY COALESCE(change_entropy, 0.0), {path_order}) - 1) * 1.0
      / (SELECT COUNT(*) FROM git_metadata
         WHERE repository_id = :repo_id AND NOT history_only
           AND COALESCE(change_entropy, 0.0) > 0.0) AS erank
  FROM git_metadata
  WHERE repository_id = :repo_id AND NOT history_only AND COALESCE(change_entropy, 0.0) > 0.0
),
scatter_ranked AS (
  SELECT id,
    (ROW_NUMBER() OVER (ORDER BY COALESCE(co_change_mass, 0.0), {path_order}) - 1) * 1.0
      / (SELECT COUNT(*) FROM git_metadata
         WHERE repository_id = :repo_id AND NOT history_only
           AND COALESCE(co_change_mass, 0.0) > 0.0) AS crank
  FROM git_metadata
  WHERE repository_id = :repo_id AND NOT history_only AND COALESCE(co_change_mass, 0.0) > 0.0
),
defect_ranked AS (
  SELECT id,
    PERCENT_RANK() OVER (ORDER BY COALESCE(prior_defect_count, 0)) AS drank
  FROM git_metadata
  WHERE repository_id = :repo_id AND NOT history_only
),
ranks AS (
  SELECT g.id,
    COALESCE(r.prank, 0.0) AS prank,
    COALESCE(e.erank, 0.0) AS erank,
    COALESCE(s.crank, 0.0) AS crank,
    COALESCE(d.drank, 0.0) AS drank
  FROM git_metadata g
  LEFT JOIN ranked r ON r.id = g.id
  LEFT JOIN entropy_ranked e ON e.id = g.id
  LEFT JOIN scatter_ranked s ON s.id = g.id
  LEFT JOIN defect_ranked d ON d.id = g.id
  WHERE g.repository_id = :repo_id
)
UPDATE git_metadata
SET churn_percentile = {prank},
    is_hotspot = ({prank} >= 0.75
                  AND git_metadata.commit_count_90d >= :min_commits_90d
                  AND (git_metadata.commit_count_90d >= :high_commits_90d
                       OR COALESCE(git_metadata.temporal_hotspot_score, 0.0)
                          >= :min_temporal_score)),
    change_entropy_pct = {erank},
    co_change_scatter_pct = {crank},
    prior_defect_pct = {drank}
{target};
"""
    await session.execute(
        text(
            sql.format(
                path_order=path_order,
                target=target,
                **{col: rank.format(col) for col in ("prank", "erank", "crank", "drank")},
            )
        ),
        {
            "repo_id": repository_id,
            "min_commits_90d": HOTSPOT_MIN_COMMITS_90D,
            "high_commits_90d": HOTSPOT_HIGH_COMMITS_90D,
            "min_temporal_score": HOTSPOT_MIN_TEMPORAL_SCORE,
        },
        execution_options={"repository_id": repository_id},
    )
    await session.flush()
    return row_count


# ---------------------------------------------------------------------------
# GitCommit CRUD (per-commit rows + just-in-time change-risk)
# ---------------------------------------------------------------------------


def _commit_prefilter(model: Any, repository_id: str, rows: list[dict]) -> tuple[Any, ...]:
    """The stored rows an upsert of *rows* can meet.

    An update writes a few new commits into a table of tens of thousands, so
    only their own rows are read while the list fits one statement.
    """
    scope = (model.repository_id == repository_id,)
    shas = {row.get("sha", "") for row in rows}
    return (*scope, model.sha.in_(shas)) if len(shas) <= _BATCH_SIZE else scope


_update_git_commit = _row_updater("sha")


async def upsert_git_commits_bulk(
    session: AsyncSession,
    repository_id: str,
    commit_rows: list[dict],
) -> None:
    """Bulk upsert per-commit rows (keyed on ``repository_id`` + ``sha``)."""
    await _batch_upsert_keyed(
        session,
        GitCommit,
        commit_rows,
        prefilter=_commit_prefilter(GitCommit, repository_id, commit_rows),
        item_key_fn=lambda row: row.get("sha", ""),
        row_key_fn=lambda row: row.sha,
        update_fn=_update_git_commit,
        insert_fn=_row_inserter(GitCommit, repository_id),
        batch_size=_BATCH_SIZE,
    )


_update_git_commit_file = _row_updater("sha", "file_path")


async def upsert_git_commit_files_bulk(
    session: AsyncSession,
    repository_id: str,
    rows: list[dict],
) -> None:
    """Bulk upsert per-commit file rows (keyed on ``repository_id`` + sha + path)."""
    await _batch_upsert_keyed(
        session,
        GitCommitFile,
        rows,
        prefilter=_commit_prefilter(GitCommitFile, repository_id, rows),
        item_key_fn=lambda row: (row.get("sha", ""), row.get("file_path", "")),
        row_key_fn=lambda row: (row.sha, row.file_path),
        update_fn=_update_git_commit_file,
        insert_fn=_row_inserter(GitCommitFile, repository_id),
        batch_size=_BATCH_SIZE,
    )


async def get_commit_files(
    session: AsyncSession, repository_id: str, sha: str
) -> list[GitCommitFile]:
    """The files one commit touched, largest churn first."""
    result = await session.execute(
        select(GitCommitFile)
        .where(GitCommitFile.repository_id == repository_id, GitCommitFile.sha == sha)
        .order_by(
            (GitCommitFile.lines_added + GitCommitFile.lines_deleted).desc(),
            GitCommitFile.file_path,
        )
    )
    return list(result.scalars().all())


async def delete_git_commit_files(session: AsyncSession, repository_id: str) -> None:
    """Remove all per-commit file rows for a repository (before a clean reindex)."""
    await session.execute(
        delete(GitCommitFile).where(GitCommitFile.repository_id == repository_id)
    )
    await session.flush()


async def delete_git_commit_files_by_sha(
    session: AsyncSession, repository_id: str, shas: Sequence[str]
) -> int:
    """Drop file rows for specific commits, so they leave with their commit."""
    return await _batch_delete_in(
        session,
        GitCommitFile,
        GitCommitFile.sha,
        shas,
        prefilter=(GitCommitFile.repository_id == repository_id,),
    )


# ---------------------------------------------------------------------------
# Per-commit health delta (what a commit introduced, worsened or resolved)
# ---------------------------------------------------------------------------


_update_git_commit_health_delta = _row_updater("sha")
_update_git_commit_health_finding = _row_updater("sha", "change_finding_id")
_update_git_commit_health_scan = _row_updater("sha")


async def upsert_commit_health_bulk(
    session: AsyncSession,
    repository_id: str,
    delta_rows: list[dict],
    finding_rows: list[dict],
    mark_rows: Sequence[dict] = (),
) -> None:
    """Store a scan's rows, replacing the findings of every commit it covers.

    The findings are deleted first rather than upserted in place: a rescan can
    return fewer findings than the row it replaces, and a plain upsert would
    leave the surplus behind as findings no commit ever produced.

    *mark_rows* are the commits the scan reached that store no delta row
    (:class:`GitCommitHealthScan`). A commit that does store one drops its
    marker, so a deferred commit stops reading as deferred once scanned.
    """
    shas = [row["sha"] for row in delta_rows if row.get("sha")]
    if shas:
        await delete_commit_health_findings_by_sha(session, repository_id, shas)
        await _delete_commit_health_marks(session, repository_id, shas)
    if mark_rows:
        await _batch_upsert_keyed(
            session,
            GitCommitHealthScan,
            mark_rows,
            prefilter=(GitCommitHealthScan.repository_id == repository_id,),
            item_key_fn=lambda row: row.get("sha", ""),
            row_key_fn=lambda row: row.sha,
            update_fn=_update_git_commit_health_scan,
            insert_fn=_row_inserter(GitCommitHealthScan, repository_id),
            batch_size=_BATCH_SIZE,
        )
    await _batch_upsert_keyed(
        session,
        GitCommitHealthDelta,
        delta_rows,
        prefilter=(GitCommitHealthDelta.repository_id == repository_id,),
        item_key_fn=lambda row: row.get("sha", ""),
        row_key_fn=lambda row: row.sha,
        update_fn=_update_git_commit_health_delta,
        insert_fn=_row_inserter(GitCommitHealthDelta, repository_id),
        batch_size=_BATCH_SIZE,
    )
    await _batch_upsert_keyed(
        session,
        GitCommitHealthFinding,
        finding_rows,
        prefilter=(GitCommitHealthFinding.repository_id == repository_id,),
        item_key_fn=lambda row: (row.get("sha", ""), row.get("change_finding_id", "")),
        row_key_fn=lambda row: (row.sha, row.change_finding_id),
        update_fn=_update_git_commit_health_finding,
        insert_fn=_row_inserter(GitCommitHealthFinding, repository_id),
        batch_size=_BATCH_SIZE,
    )


async def get_commit_health(
    session: AsyncSession, repository_id: str, sha: str
) -> GitCommitHealthDelta | None:
    """The stored delta for one commit, or None when it was never scanned."""
    result = await session.execute(
        select(GitCommitHealthDelta).where(
            GitCommitHealthDelta.repository_id == repository_id,
            GitCommitHealthDelta.sha == sha,
        )
    )
    return result.scalars().first()


async def get_commit_health_findings(
    session: AsyncSession, repository_id: str, sha: str
) -> list[GitCommitHealthFinding]:
    """One commit's stored findings, in the worst-first order the scan set."""
    result = await session.execute(
        select(GitCommitHealthFinding)
        .where(
            GitCommitHealthFinding.repository_id == repository_id,
            GitCommitHealthFinding.sha == sha,
        )
        .order_by(GitCommitHealthFinding.position)
    )
    return list(result.scalars().all())


async def get_scanned_commit_shas(
    session: AsyncSession,
    repository_id: str,
    *,
    analyzer_version: int,
    rules_fingerprint: str,
    performance_model_version: int,
) -> set[str]:
    """Shas already scanned by *this* analyzer, so a scan can skip them.

    A row from an older analyzer is deliberately absent from this set: it will
    be rescanned and overwritten, which is the whole invalidation story.
    """
    rows = await session.execute(
        select(GitCommitHealthDelta.sha).where(
            GitCommitHealthDelta.repository_id == repository_id,
            GitCommitHealthDelta.analyzer_version == analyzer_version,
            GitCommitHealthDelta.rules_fingerprint == rules_fingerprint,
            GitCommitHealthDelta.performance_model_version == performance_model_version,
        )
    )
    return {sha for (sha,) in rows}


async def get_commit_health_marks(
    session: AsyncSession,
    repository_id: str,
    *,
    analyzer_version: int,
    rules_fingerprint: str,
    performance_model_version: int,
) -> dict[str, str]:
    """``{sha: outcome}`` for the commits *this* analyzer reached and stored nothing for."""
    rows = await session.execute(
        select(GitCommitHealthScan.sha, GitCommitHealthScan.outcome).where(
            GitCommitHealthScan.repository_id == repository_id,
            GitCommitHealthScan.analyzer_version == analyzer_version,
            GitCommitHealthScan.rules_fingerprint == rules_fingerprint,
            GitCommitHealthScan.performance_model_version == performance_model_version,
        )
    )
    return {sha: outcome for sha, outcome in rows}


async def _delete_commit_health_marks(
    session: AsyncSession, repository_id: str, shas: Sequence[str]
) -> int:
    return await _batch_delete_in(
        session,
        GitCommitHealthScan,
        GitCommitHealthScan.sha,
        shas,
        prefilter=(GitCommitHealthScan.repository_id == repository_id,),
    )


async def delete_commit_health(session: AsyncSession, repository_id: str) -> None:
    """Remove every stored delta, finding and marker (before a clean reindex)."""
    for model in (GitCommitHealthFinding, GitCommitHealthDelta, GitCommitHealthScan):
        await session.execute(delete(model).where(model.repository_id == repository_id))
    await session.flush()


async def delete_commit_health_findings_by_sha(
    session: AsyncSession, repository_id: str, shas: Sequence[str]
) -> int:
    """Drop the findings of specific commits, leaving their delta rows alone."""
    return await _batch_delete_in(
        session,
        GitCommitHealthFinding,
        GitCommitHealthFinding.sha,
        shas,
        prefilter=(GitCommitHealthFinding.repository_id == repository_id,),
    )


async def delete_commit_health_by_sha(
    session: AsyncSession, repository_id: str, shas: Sequence[str]
) -> int:
    """Drop every row for specific commits, so they leave with their commit."""
    await delete_commit_health_findings_by_sha(session, repository_id, shas)
    await _delete_commit_health_marks(session, repository_id, shas)
    return await _batch_delete_in(
        session,
        GitCommitHealthDelta,
        GitCommitHealthDelta.sha,
        shas,
        prefilter=(GitCommitHealthDelta.repository_id == repository_id,),
    )


async def get_commits_missing_offset(
    session: AsyncSession, repository_id: str, *, limit: int = 20_000
) -> list[str]:
    """Shas whose ``committed_offset_minutes`` was never captured.

    Indexes written before the offset existed have it NULL on every row, which
    would leave the punch card mixing author-local and UTC hours. The update
    path backfills them (see ``pipeline.incremental.reconcile_commit_offsets``);
    this is the "what still needs filling" half. Bounded so one update can't
    balloon on a very deep window — the next update picks up the remainder.
    """
    rows = await session.execute(
        select(GitCommit.sha)
        .where(
            GitCommit.repository_id == repository_id,
            GitCommit.committed_offset_minutes.is_(None),
        )
        .limit(limit)
    )
    return [sha for (sha,) in rows]


async def delete_git_commits(session: AsyncSession, repository_id: str) -> None:
    """Remove all per-commit rows for a repository (used before a clean reindex)."""
    await session.execute(delete(GitCommit).where(GitCommit.repository_id == repository_id))
    await session.flush()


async def delete_git_commits_by_sha(
    session: AsyncSession, repository_id: str, shas: Sequence[str]
) -> int:
    """Drop specific per-commit rows. Returns how many were removed."""
    return await _batch_delete_in(
        session,
        GitCommit,
        GitCommit.sha,
        shas,
        prefilter=(GitCommit.repository_id == repository_id,),
    )


async def get_commit_experience_inputs(session: AsyncSession, repository_id: str) -> list[dict]:
    """Every persisted commit's identity, timestamp and stored risk features.

    The input to the update-time reconcile: enough to re-tally author experience
    across the whole history and re-score each commit without touching git or
    the diffs. Deliberately column-scoped rather than whole ORM rows, since this
    loads the full table on every update.
    """
    stmt = select(
        GitCommit.sha,
        GitCommit.author_name,
        GitCommit.author_email,
        GitCommit.committed_at,
        GitCommit.lines_added,
        GitCommit.lines_deleted,
        GitCommit.files_changed,
        GitCommit.dirs_changed,
        GitCommit.subsystems_changed,
        GitCommit.entropy,
        GitCommit.is_fix,
        GitCommit.subject,
        GitCommit.author_experience,
        GitCommit.change_risk_score,
        GitCommit.change_risk_level,
    ).where(GitCommit.repository_id == repository_id)
    result = await session.execute(stmt)
    return [dict(row) for row in result.mappings()]


async def get_author_commit_counts(session: AsyncSession, repository_id: str) -> list[tuple]:
    """``(author_name, author_email, count)`` per raw identity in the index.

    Raw because identities are folded by the caller — the canonicalization that
    decides whether two emails are one person lives in the git-indexer, not in
    SQL, and splitting it across both would let the two drift.
    """
    stmt = (
        select(
            GitCommit.author_name,
            GitCommit.author_email,
            func.count(),
        )
        .where(GitCommit.repository_id == repository_id)
        .group_by(GitCommit.author_name, GitCommit.author_email)
    )
    result = await session.execute(stmt)
    return [tuple(row) for row in result.all()]


async def clear_attribution(session: AsyncSession, repository_id: str) -> None:
    """Delete every AI attribution value derived into the index for a repository.

    Commit labels, the per-file rollups and change provenance go; git
    history, trailers and notes in the repository are untouched. ``repowise attribution purge`` and the
    ``attribution.enabled: false`` sweep below both use this.
    """
    await session.execute(
        update(GitCommit)
        .where(GitCommit.repository_id == repository_id)
        .values(
            agent_name=None,
            agent_autonomy_tier=None,
            agent_channel=None,
            agent_confidence=None,
            agent_model_id=None,
            attribution=None,
        )
    )
    await session.execute(
        update(GitMetadata)
        .where(GitMetadata.repository_id == repository_id)
        .values(
            agent_commit_count=0,
            attribution_known_count=0,
            agent_authored_pct=None,
            agent_tier_counts_json="{}",
            agent_line_count=0,
            agent_line_model_json="{}",
        )
    )
    await session.execute(
        update(Change)
        .where(Change.repository_id == repository_id)
        .values(provenance=None, provenance_agent=None, provenance_known=None)
    )


async def clear_attribution_if_disabled(session: AsyncSession, repository_id: str) -> bool:
    """Run :func:`clear_attribution` when ``attribution.enabled`` is false.

    Called after every git write, so switching attribution off and running
    ``repowise update`` leaves nothing about AI in the index, including rows
    an earlier index wrote. Returns whether it cleared.
    """
    from ...attribution import attribution_enabled

    repo = await session.get(Repository, repository_id)
    if attribution_enabled(repo.local_path if repo is not None else None):
        return False
    await clear_attribution(session, repository_id)
    return True


async def count_git_commits(
    session: AsyncSession,
    repository_id: str,
    where: CommitFilter | None = None,
) -> int:
    """Count persisted commits for a repository, under the same filters."""
    stmt = select(func.count()).select_from(GitCommit).where(
        GitCommit.repository_id == repository_id, *commit_filter_clauses(where)
    )
    result = await session.execute(stmt)
    return int(result.scalar_one() or 0)


async def get_git_commit_shas(session: AsyncSession, repository_id: str) -> set[str]:
    """Every persisted commit sha of a repository."""
    result = await session.execute(
        select(GitCommit.sha).where(GitCommit.repository_id == repository_id)
    )
    return set(result.scalars().all())


async def get_git_commit(session: AsyncSession, repository_id: str, sha: str) -> GitCommit | None:
    """Return one commit by sha (or a unique prefix), or None."""
    result = await session.execute(
        select(GitCommit).where(
            GitCommit.repository_id == repository_id,
            GitCommit.sha.like(f"{escape_like(sha)}%", escape=LIKE_ESCAPE),
        )
    )
    return result.scalars().first()


async def get_commit_risk_history(
    session: AsyncSession, repository_id: str
) -> list[tuple[str, float]]:
    """Every scored commit as ``(sha, change_risk_score)``, oldest first.

    The input to :func:`~repowise.core.analysis.change_risk.ranks_before`, so
    the commits surface ranks each commit against the ones before it rather
    than the absolute calibration band. Ties on the commit time fall back to
    the sha, so every read sees one order. Bounded by the indexer's
    ``commit_limit``, so the full pull is cheap.
    """
    result = await session.execute(
        select(GitCommit.sha, GitCommit.change_risk_score)
        .where(
            GitCommit.repository_id == repository_id,
            GitCommit.change_risk_score.is_not(None),
        )
        .order_by(GitCommit.committed_at.asc().nulls_first(), GitCommit.sha.asc())
    )
    return [(sha, float(score)) for sha, score in result.all()]


async def get_git_commits(
    session: AsyncSession,
    repository_id: str,
    *,
    limit: int = 50,
    offset: int = 0,
    sort: str = "risk",
    where: CommitFilter | None = None,
) -> list[GitCommit]:
    """Return a page of commits, sorted by change-risk (default) or recency.

    ``sort="risk"`` ranks by ``change_risk_score`` descending (the review-
    priority order); ``sort="date"`` ranks by ``committed_at`` descending.
    *where* (:class:`~repowise.core.persistence.crud.history.CommitFilter`)
    filters the repository rather than the page, so a filter still answers
    when the page it would have filtered is uniform.
    """
    order = GitCommit.committed_at.desc() if sort == "date" else GitCommit.change_risk_score.desc()
    stmt = select(GitCommit).where(
        GitCommit.repository_id == repository_id, *commit_filter_clauses(where)
    )
    result = await session.execute(stmt.order_by(order).limit(limit).offset(offset))
    return list(result.scalars().all())


# ---------------------------------------------------------------------------
# GitFunctionBlame CRUD (per-function blame rollup)
# ---------------------------------------------------------------------------


_update_git_function_blame = _row_updater("symbol_id")


async def upsert_git_function_blame_bulk(
    session: AsyncSession,
    repository_id: str,
    rows: list[dict],
) -> None:
    """Bulk upsert per-function blame rows (keyed ``repository_id`` + ``symbol_id``)."""
    await _batch_upsert_keyed(
        session,
        GitFunctionBlame,
        rows,
        prefilter=(GitFunctionBlame.repository_id == repository_id,),
        item_key_fn=lambda row: row.get("symbol_id", ""),
        row_key_fn=lambda row: row.symbol_id,
        update_fn=_update_git_function_blame,
        insert_fn=_row_inserter(GitFunctionBlame, repository_id),
        batch_size=_BATCH_SIZE,
    )


async def replace_git_function_blame_for_files(
    session: AsyncSession,
    repository_id: str,
    rows: list[dict],
    *,
    file_paths: Iterable[str] = (),
) -> None:
    """Upsert *rows*, then drop the other stored rows of the files they cover.

    *file_paths* names files whose rows these are in full: a file left without a
    function has no row to say so. Rows key on the function's symbol id, so the
    row of one that moved or vanished would stay beside the new one, and every
    repo-wide rollup over the table (``function_mod_p80``) would count it.
    """
    keep = {row.get("symbol_id", "") for row in rows}
    paths = sorted({*file_paths, *(row.get("file_path", "") for row in rows)} - {""})
    stale: list[str] = []
    for start in range(0, len(paths), _BATCH_SIZE):
        stored = await session.execute(
            select(GitFunctionBlame.id, GitFunctionBlame.symbol_id).where(
                GitFunctionBlame.repository_id == repository_id,
                GitFunctionBlame.file_path.in_(paths[start : start + _BATCH_SIZE]),
            )
        )
        stale.extend(row_id for row_id, symbol_id in stored if symbol_id not in keep)
    await _batch_delete_in(
        session,
        GitFunctionBlame,
        GitFunctionBlame.id,
        stale,
        prefilter=(GitFunctionBlame.repository_id == repository_id,),
    )
    await upsert_git_function_blame_bulk(session, repository_id, rows)


async def delete_git_function_blame(session: AsyncSession, repository_id: str) -> None:
    """Remove all per-function blame rows for a repository (clean reindex)."""
    await session.execute(
        delete(GitFunctionBlame).where(GitFunctionBlame.repository_id == repository_id)
    )
    await session.flush()


async def count_git_function_blame(session: AsyncSession, repository_id: str) -> int:
    """Count persisted per-function blame rows for a repository."""
    result = await session.execute(
        select(func.count())
        .select_from(GitFunctionBlame)
        .where(GitFunctionBlame.repository_id == repository_id)
    )
    return int(result.scalar_one() or 0)


async def get_git_function_mod_counts(session: AsyncSession, repository_id: str) -> list[int]:
    """Return the persisted per-function modification counts for a repository.

    The ``git_function_blame`` rollup is written during FULL-tier health
    analysis (all modified functions on a full index; the changed subset on
    an incremental one), so reading it back gives the repo-wide distribution
    a fresh percentile can be computed from — the incremental health pass
    reuses this instead of deriving the hotspot gate from the churn-heavy
    changed-files subset (issue #1484).
    """
    result = await session.execute(
        select(GitFunctionBlame.mod_count).where(
            GitFunctionBlame.repository_id == repository_id,
            GitFunctionBlame.mod_count > 0,
            GitFunctionBlame.history_only.is_(False),
        )
    )
    return [int(mod_count) for (mod_count,) in result.all()]


async def get_function_commit_shas(
    session: AsyncSession, repository_id: str, *, file_paths: Sequence[str] | None = None
) -> dict[str, list[tuple[str, int, int, list[str]]]]:
    """Each file's stored ``(name, start_line, end_line, shas)`` commit sets.

    One query for the repository, or one for each batch of *file_paths*. Rows written before the column existed carry
    no set and are left out.
    """
    query = select(
        GitFunctionBlame.file_path,
        GitFunctionBlame.function_name,
        GitFunctionBlame.start_line,
        GitFunctionBlame.end_line,
        GitFunctionBlame.commit_shas_json,
    ).where(
        GitFunctionBlame.repository_id == repository_id,
        GitFunctionBlame.commit_shas_json.isnot(None),
        GitFunctionBlame.history_only.is_(False),
    )
    queries = (
        [query]
        if file_paths is None
        else [query.where(GitFunctionBlame.file_path.in_(batch)) for batch in chunked(file_paths)]
    )
    rows = [row for query in queries for row in await session.execute(query)]
    out: dict[str, list[tuple[str, int, int, list[str]]]] = {}
    for path, name, start, end, raw in rows:
        try:
            shas = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(shas, list) and shas:
            out.setdefault(path, []).append((name, start, end, [str(s) for s in shas]))
    return out


async def get_git_function_blame(
    session: AsyncSession, repository_id: str, symbol_id: str
) -> GitFunctionBlame | None:
    """Return one per-function blame row by exact ``symbol_id``, or None."""
    result = await session.execute(
        select(GitFunctionBlame).where(
            GitFunctionBlame.repository_id == repository_id,
            GitFunctionBlame.symbol_id == symbol_id,
        )
    )
    return result.scalar_one_or_none()


async def get_git_function_blames(
    session: AsyncSession,
    repository_id: str,
    *,
    file_path: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[GitFunctionBlame]:
    """Return a page of per-function blame rows, hottest (most-modified) first.

    Optionally scoped to a single ``file_path`` (the per-file drill-down).
    """
    q = select(GitFunctionBlame).where(GitFunctionBlame.repository_id == repository_id)
    if file_path is not None:
        q = q.where(GitFunctionBlame.file_path == file_path)
    q = q.order_by(GitFunctionBlame.mod_count.desc()).limit(limit).offset(offset)
    result = await session.execute(q)
    return list(result.scalars().all())


async def function_blame_rows(
    session: AsyncSession,
    repository_id: str,
    spans: Sequence[tuple[str, int, int]],
) -> dict[str, GitFunctionBlame]:
    """Each symbol's own ``git_function_blame`` row, history-only rows included.

    *spans* are ``(symbol_id, start_line, end_line)`` of indexed symbols. A
    row serves a symbol when its file, bare name and both lines match, so a
    method finds its row although rows key on ``path::name``; a symbol with
    no such row has no entry.
    """
    from ...ingestion.symbol_identity import file_of_symbol, id_segment_name, local_symbol_id

    wanted: dict[tuple[str, str, int, int], str] = {}
    for symbol_id, start, end in spans:
        name = id_segment_name(local_symbol_id(symbol_id).rpartition("::")[2])
        wanted[(file_of_symbol(symbol_id), name, start, end)] = symbol_id
    paths = sorted({key[0] for key in wanted})
    matched: dict[str, GitFunctionBlame] = {}
    for start in range(0, len(paths), _BATCH_SIZE):
        result = await session.execute(
            select(GitFunctionBlame).where(
                GitFunctionBlame.repository_id == repository_id,
                GitFunctionBlame.file_path.in_(paths[start : start + _BATCH_SIZE]),
            )
        )
        for row in result.scalars():
            key = (row.file_path, row.function_name, row.start_line, row.end_line)
            if key in wanted:
                matched[wanted[key]] = row
    return matched


async def function_owner_history(
    session: AsyncSession,
    repository_id: str,
    spans: Sequence[tuple[str, int, int]],
) -> dict[str, dict]:
    """Owner and last change of each function, from the blame of its own lines.

    *spans* are ``(symbol_id, start_line, end_line)`` of indexed symbols. A
    blame row serves a symbol when its file, bare name and both lines match,
    so a method finds its row although rows key on ``path::name``. A function
    with no such row has no entry: never the file's owner in its place.

    Ceiling: rows key on ``path::name``, so of two same-named functions in a
    file (two classes' ``__init__``, an overload stub and its implementation)
    one row is stored and the other function gets no entry. Upgrade path: key
    rows on the symbol id, with Fix first matching blame rows by name.
    """
    from ...evidence.payloads import owner_history_payload

    matched = await function_blame_rows(session, repository_id, spans)
    newest: dict[str, str] = {}
    for symbol_id, row in matched.items():
        try:
            shas = json.loads(row.commit_shas_json or "[]")
        except (TypeError, ValueError):
            continue
        if isinstance(shas, list) and shas:
            newest[symbol_id] = str(shas[0])
    commits: dict[str, GitCommit] = {}
    shas = sorted(set(newest.values()))
    for start in range(0, len(shas), _BATCH_SIZE):
        result = await session.execute(
            select(GitCommit).where(
                GitCommit.repository_id == repository_id,
                GitCommit.sha.in_(shas[start : start + _BATCH_SIZE]),
            )
        )
        commits.update({c.sha: c for c in result.scalars()})
    return {
        symbol_id: owner_history_payload(row, commits.get(newest.get(symbol_id, "")))
        for symbol_id, row in matched.items()
    }


# ---------------------------------------------------------------------------
# FixEvent CRUD (per fix-commit x file, with SZZ candidates)
# ---------------------------------------------------------------------------


_update_fix_event = _row_updater("fix_sha", "file_path")


async def upsert_fix_events_bulk(
    session: AsyncSession,
    repository_id: str,
    rows: list[dict],
) -> None:
    """Bulk upsert fix events (keyed ``repository_id`` + ``fix_sha`` + ``file_path``).

    Idempotent, so re-running an index or replaying the same update twice
    converges on the same table rather than duplicating rows.
    """
    await _batch_upsert_keyed(
        session,
        FixEvent,
        rows,
        prefilter=(FixEvent.repository_id == repository_id,),
        item_key_fn=lambda row: (row.get("fix_sha", ""), row.get("file_path", "")),
        row_key_fn=lambda row: (row.fix_sha, row.file_path),
        update_fn=_update_fix_event,
        insert_fn=_row_inserter(FixEvent, repository_id),
        batch_size=_BATCH_SIZE,
    )


async def prune_fix_events_before(
    session: AsyncSession, repository_id: str, cutoff: datetime
) -> int:
    """Drop fix events that have aged out of the trailing defect window.

    The full index seeds exactly the fix commits inside the window; updates
    append newer ones. Without this the persisted set would keep growing past
    the window's trailing edge and diverge from what a fresh index produces —
    which is precisely what ``validate_p2_incremental.py`` asserts against.
    Rows are pruned by their own ``committed_at``, never decayed in place.
    """
    result = await session.execute(
        delete(FixEvent).where(
            FixEvent.repository_id == repository_id,
            # A NULL timestamp (an unreadable ``%ct``) would otherwise make the
            # row immortal and invisible to every window.
            or_(FixEvent.committed_at < cutoff, FixEvent.committed_at.is_(None)),
        )
    )
    await session.flush()
    return int(result.rowcount or 0)


async def prune_fix_events_for_missing_paths(
    session: AsyncSession, repository_id: str, tracked_paths: set[str]
) -> int:
    """Drop fix events for files that are no longer tracked.

    A full index only ever sees files that exist at HEAD, so it never produces
    these rows; an update, which appends and never revisits, keeps them forever
    once a file is deleted. Without this the two paths diverge by exactly the
    repo's deletions, which is what ``validate_p2_incremental.py`` caught.

    Diffs the stored paths in Python rather than sending the whole tracked set
    into a ``NOT IN``: the stored set is hundreds of paths, the tracked set is
    thousands.
    """
    result = await session.execute(
        select(FixEvent.file_path).where(FixEvent.repository_id == repository_id).distinct()
    )
    stale = [path for path in result.scalars().all() if path not in tracked_paths]
    if not stale:
        return 0
    return await _batch_delete_in(
        session,
        FixEvent,
        FixEvent.file_path,
        stale,
        prefilter=(FixEvent.repository_id == repository_id,),
    )


async def prune_fix_events_for_shas(
    session: AsyncSession, repository_id: str, shas: set[str]
) -> int:
    """Drop the fix events of commits the fix rule no longer names a fix."""
    if not shas:
        return 0
    return await _batch_delete_in(
        session,
        FixEvent,
        FixEvent.fix_sha,
        sorted(shas),
        prefilter=(FixEvent.repository_id == repository_id,),
    )


async def get_fix_event_shas(session: AsyncSession, repository_id: str) -> set[str]:
    """Every fix sha already persisted for a repo.

    Bounds the incremental capture: an update traces only the fix commits not in
    this set. A sha set rather than a "newest committed_at" cutoff because a
    merge can land fix commits older than rows already stored, and a timestamp
    bound would skip those forever.
    """
    result = await session.execute(
        select(FixEvent.fix_sha).where(FixEvent.repository_id == repository_id).distinct()
    )
    return {sha for sha in result.scalars().all() if sha}
