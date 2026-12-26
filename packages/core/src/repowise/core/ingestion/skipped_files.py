"""The report of files a full walk left out, as every reader sees it."""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

import structlog

logger = structlog.get_logger(__name__)

#: Every file left out on size or as generated, one per line, rewritten by each
#: full walk. The console names a few; this names them all.
SKIPPED_FILES_REPORT = Path(".repowise") / "skipped_files.txt"


class SkippedFile(NamedTuple):
    path: str
    size: str
    reason: str


def read_skipped_files(repo_path: str | Path | None) -> list[SkippedFile]:
    """The rows of :data:`SKIPPED_FILES_REPORT`; empty when there is none or it cannot be read."""
    if repo_path is None:
        return []
    report = Path(repo_path) / SKIPPED_FILES_REPORT
    if not report.is_file():
        return []
    try:
        lines = report.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("skipped_files_manifest_read_failed", error=str(exc))
        return []
    rows = (line.split("\t") for line in lines if not line.startswith("#"))
    return [SkippedFile(*(cell.strip() for cell in row[:3])) for row in rows if len(row) >= 3]
