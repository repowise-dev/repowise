"""One member's headline figures, read straight from its ``wiki.db``.

The workspace store keeps these per repo (see :mod:`.store`), so the
workspace listing and graph read one row per repo instead of opening every
member index per request. Raw ``sqlite3`` without a session: one connection,
a few aggregates.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

from repowise.core.analysis.external_systems.links import IMPORT_TARGET_LANGUAGES
from repowise.core.analysis.finding_registry import MAP_HELD_ORIGINS
from repowise.core.analysis.held_origins import stored_origin
from repowise.core.docs_mode import resolve_docs_mode
from repowise.core.persistence.crud.tombstoned_pages import LIVE_PAGE_SQL

_log = logging.getLogger("repowise.workspace.repo_stats")

# The raw-sqlite form of ``crud.indexed_file``.
_INDEXED_FILE_SQL = "node_type = 'file' AND language NOT IN ({})".format(
    ", ".join(f"'{lang}'" for lang in IMPORT_TARGET_LANGUAGES)
)


def query_repo_stats(db_path: Path) -> dict[str, Any]:
    """Query basic stats from a repo's wiki.db using raw sqlite3.

    Returns a dict with repo_id, file_count, top_language, symbol_count, page_count,
    fresh_page_count, doc_coverage_pct, hotspot_count, health_score, status,
    docs_enabled, docs_skip_reason, overview_written (None with no overview
    page), and (when the row is read) indexed_at.
    All values default to sensible neutrals on error.

    ``health_score`` is None when the repo carries no health metrics, and
    stays None: no other figure here measures code health.
    """
    result: dict[str, Any] = {
        "repo_id": None,
        "file_count": 0,
        "top_language": "unknown",
        "symbol_count": 0,
        "page_count": 0,
        "fresh_page_count": 0,
        "doc_coverage_pct": 0.0,
        "hotspot_count": 0,
        "health_score": None,
        "status": "needs_index",
        "docs_enabled": False,
        "docs_skip_reason": None,
        "overview_written": None,
    }
    _read_docs_state(db_path, result)
    if not db_path.exists():
        if not db_path.parent.parent.is_dir():
            result["status"] = "missing_dir"
        return result
    result["status"] = "indexed"
    try:
        with closing(sqlite3.connect(str(db_path))) as conn:
            _read_counts(conn.cursor(), result)
    except Exception:
        _log.debug("Failed to query stats from %s", db_path, exc_info=True)

    result["health_score"] = read_repo_health_score(db_path)
    return result


def _read_docs_state(db_path: Path, result: dict[str, Any]) -> None:
    """Surface docs lifecycle from state.json so the UI shows a coherent
    picture even when only indexing (no docs) ran."""
    state_path = db_path.parent / "state.json"
    if not state_path.is_file():
        return
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        result["docs_enabled"] = resolve_docs_mode(state) != "none"
        result["docs_skip_reason"] = state.get("docs_skip_reason")
    except Exception:
        _log.debug("Unreadable %s", state_path, exc_info=True)


def _read_counts(c: sqlite3.Cursor, result: dict[str, Any]) -> None:
    from repowise.core.ingestion.languages.registry import REGISTRY
    from repowise.core.providers.llm.template import TEMPLATE_PROVIDER_NAME

    from .update import synced_at_iso

    # repo id, and the sync time every other surface reports
    row = c.execute("SELECT id, updated_at FROM repositories LIMIT 1").fetchone()
    if row:
        result["repo_id"] = row[0]
        result["indexed_at"] = synced_at_iso(row[1])

    # The raw-sqlite form of crud.count_files, by language, the most non-test files first.
    files = c.execute(
        f"SELECT language, COUNT(*) FROM graph_nodes WHERE {_INDEXED_FILE_SQL}"
        " GROUP BY language ORDER BY SUM(NOT is_test) DESC, 2 DESC, 1"
    ).fetchall()
    result["file_count"] = sum(n for _, n in files)
    # Code before docs and config, as ``file_mix`` lists them.
    languages = [lang for lang, _ in files if lang]
    code = [lang for lang in languages if (spec := REGISTRY.get(lang)) and spec.is_code]
    result["top_language"] = next(iter(code or languages), "unknown")

    # The raw-sqlite form of crud.count_symbols: one store per repo here.
    row = c.execute("SELECT COUNT(*) FROM wiki_symbols").fetchone()
    result["symbol_count"] = int(row[0]) if row else 0

    # Pages, fresh pages, and mean page confidence * 100, over the pages the
    # wiki holds (Overview's population). The last is named doc_coverage_pct
    # on the wire; it is not a share of files documented.
    pages, fresh, confidence, overview_by = c.execute(
        "SELECT COUNT(*), SUM(freshness_status = 'fresh'), AVG(confidence),"
        " MAX(CASE WHEN page_type = 'repo_overview' THEN provider_name END) FROM wiki_pages"
        f" WHERE {LIVE_PAGE_SQL}"
    ).fetchone()
    result["page_count"] = pages
    result["fresh_page_count"] = int(fresh or 0)
    result["doc_coverage_pct"] = round(float(confidence or 0.0) * 100, 1)
    if overview_by is not None:
        result["overview_written"] = overview_by != TEMPLATE_PROVIDER_NAME

    # hotspot count — use the canonical is_hotspot flag, matching the rest
    # of the codebase (module_health, extract-demo-data). The earlier
    # churn_percentile >= 90 predicate never matched: churn_percentile is
    # stored on a 0.0-1.0 scale and only scaled to 0-100 at the API layer.
    hotspots = _hotspot_count(c)
    if hotspots is not None:
        result["hotspot_count"] = hotspots


#: Every hotspot with its stored origin (``stored_origin`` in SQL), ``NULL``
#: when it has no health row: such a file's origin is read from its path, as
#: ``services.hotspots.count_hotspots`` reads it. One read, no per-path query.
_HOTSPOT_ORIGINS = (
    "SELECT g.file_path, CASE WHEN h.id IS NULL THEN NULL"
    " WHEN h.code_origin IS NOT NULL AND h.code_origin != '' THEN h.code_origin"
    " WHEN h.is_test = 1 THEN 'test' ELSE 'production' END"
    " FROM git_metadata g LEFT JOIN health_file_metrics h"
    " ON h.repository_id = g.repository_id AND h.file_path = g.file_path"
    " WHERE g.is_hotspot = 1"
)
_HOTSPOT_FLAGS = "SELECT COUNT(*) FROM git_metadata WHERE is_hotspot = 1"


def _hotspot_count(c: sqlite3.Cursor) -> int | None:
    """The hotspot count every surface quotes (the Code Health list's held
    origins left out); the flag count on a store from before health rows
    carried an origin; ``None`` with no hotspot flags at all."""
    try:
        rows = c.execute(_HOTSPOT_ORIGINS).fetchall()
    except sqlite3.OperationalError:
        pass
    else:
        return sum(
            (origin or stored_origin(None, None, unscored_path=path)) not in MAP_HELD_ORIGINS
            for path, origin in rows
        )
    try:
        row = c.execute(_HOTSPOT_FLAGS).fetchone()
    except sqlite3.OperationalError:
        pass
    else:
        return row[0] if row else 0
    _log.debug("No hotspot flags in this index")  # table or column may not exist
    return None


def read_repo_health_score(db_path: Path) -> float | None:
    """Return the canonical repo health score from a repo-local wiki.db."""
    if not db_path.exists():
        return None
    # Aggregate in SQL rather than reading every row. A workspace calls this once
    # per repo, and the fetchall() this replaces read ~6,000 rows per repo to
    # produce one number: 61.6ms against 33.2ms across six large repos, and the
    # row count grows with the repo. MAX(CAST(..), 1) reproduces the previous
    # `max(int(nloc or 0), 1)` weight, truncation included; verified identical on
    # 109 real databases.
    try:
        with closing(sqlite3.connect(str(db_path))) as conn:
            row = conn.execute(
                "SELECT SUM(score * w), SUM(w) FROM ("
                "  SELECT score, MAX(CAST(COALESCE(nloc, 0) AS INTEGER), 1) AS w"
                "  FROM health_file_metrics WHERE score IS NOT NULL"
                ")"
            ).fetchone()
    except Exception:
        return None

    if not row or not row[1]:
        return None

    weighted_sum, total_weight = row
    average = float(weighted_sum) / float(total_weight)
    return max(0.0, min(100.0, round(average * 10.0, 1)))


def health_before(db_path: Path, moment: datetime) -> float | None:
    """The 0-100 health score a repo had at *moment* (UTC): its last snapshot by
    then. None when it has none, when nothing was scored since, or when the
    scoring changed in between, so the two scores do not compare."""
    newest = "SELECT id, average_health, analyzer_version FROM health_snapshots"
    order = " ORDER BY taken_at DESC, id DESC LIMIT 1"
    try:
        with closing(sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)) as conn:
            now = conn.execute(newest + order).fetchone()
            then = conn.execute(
                f"{newest} WHERE taken_at <= ?{order}", (f"{moment:%Y-%m-%d %H:%M:%S}",)
            ).fetchone()
    except (sqlite3.Error, ValueError):  # no index, or one from before snapshots
        return None
    if not then or then[0] == now[0] or then[2] != now[2]:
        return None
    return round(float(then[1]) * 10.0, 1)


def member_stats(db_path: Path) -> dict[str, Any]:
    """What the store keeps per repo: :func:`query_repo_stats`, so a stored row
    and a live read say the same."""
    return query_repo_stats(db_path)


def db_stamp(db_path: Path) -> str:
    """What moves when anything commits to *db_path*: the main file, plus the
    WAL while it holds frames. An empty WAL (a reader opened the file) is
    ignored, so reads never move it."""
    parts = []
    for suffix in ("", "-wal"):
        try:
            st = Path(f"{db_path}{suffix}").stat()
        except OSError:
            parts.append("-")
            continue
        parts.append(f"{st.st_mtime_ns}:{st.st_size}" if suffix == "" or st.st_size else "-")
    return "|".join(parts)


#: Bump when a figure :func:`member_stats` returns changes what it counts. A
#: stored row of another version no longer matches :func:`stats_stamp`: it is
#: not served, and the next workspace refresh rewrites it.
MEMBER_STATS_VERSION = 4
_STATS_STAMP_PREFIX = f"v{MEMBER_STATS_VERSION}|"


def stats_stamp(db_path: Path) -> str:
    """The stamp a stored member-stats row must carry to be served: the
    :data:`MEMBER_STATS_VERSION` that computed it and :func:`db_stamp`."""
    return f"{_STATS_STAMP_PREFIX}{db_stamp(db_path)}"


def stats_of_another_version(stored_stamp: str | None) -> bool:
    """Whether a stored stats stamp was written by another
    :data:`MEMBER_STATS_VERSION`. A row with no stats has none to be stale."""
    return stored_stamp is not None and not stored_stamp.startswith(_STATS_STAMP_PREFIX)


def stamped_member_stats(db_path: Path) -> tuple[str, dict[str, Any]] | None:
    """``(stats stamp, member stats)``, or None when a write landed mid-read
    twice running (the repo is then read live until its next refresh)."""
    for _ in range(2):
        before = stats_stamp(db_path)
        stats = member_stats(db_path)
        if stats_stamp(db_path) == before:
            return before, stats
    return None
