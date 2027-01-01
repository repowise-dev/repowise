"""When an update owes every file a health re-score, for the single-repo and workspace updates."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import structlog

log = structlog.get_logger(__name__)


def coverage_unread(repo_path: Path) -> bool:
    """Whether ``coverage add`` stored percentages the health rows do not have yet."""
    from repowise.core.persistence.crud import files_scored_with_other_coverage
    from repowise.core.persistence.crud.repository import read_repo_store

    try:
        return bool(
            read_repo_store(
                repo_path, lambda db, repo: files_scored_with_other_coverage(db, repo.id)
            )
        )
    except Exception as exc:
        log.debug("coverage_unread_check_failed", error=str(exc))
        return False


def full_rescore_due(
    state: dict[str, Any], head_ts: float | None, *, interval_days: float | None = None
) -> bool:
    """Whether a full health re-score is due this update.

    Three independent triggers:

    * the analyzer changed since these rows were written — re-score now, so a
      correction lands on the next update rather than waiting out the timer;
    * this update re-reads the whole git history over rows a stamped walk
      wrote (rules changed, or a linked bug issue came or went): every file's
      git rows move, prior-defect counts among them, and a finding scored over
      the old rows would outlive them;
    * the periodic idle-file cadence (#728), every *interval_days*
      (``REPOWISE_FULL_RESCORE_INTERVAL_DAYS`` when not given).

    The version check is deliberately ahead of the ``head_ts`` guard: an
    analyzer change invalidates the rows whether or not git is readable.

    Absent ``head_ts`` (git unavailable) → the time gate cannot fire. Absent
    time stamp (never re-scored, or legacy state) → due, to establish the
    recovered baseline.
    """
    from repowise.core.ingestion.git_indexer import GIT_HISTORY_VERSION_KEY, git_history_stale

    from . import health_analyzer_changed

    if health_analyzer_changed(state):
        return True
    if GIT_HISTORY_VERSION_KEY in state and git_history_stale(state):
        return True
    if head_ts is None:
        return False
    last = state.get("last_full_rescore_at")
    if not isinstance(last, int | float):
        return True
    if interval_days is None:
        from repowise.core.settings import resolve

        interval_days = resolve("REPOWISE_FULL_RESCORE_INTERVAL_DAYS", {}).value
    return (head_ts - float(last)) >= interval_days * 86400.0
