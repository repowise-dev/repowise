"""Take the commits that left the recent window out of the stored function counts.

A blame row is written when its file is blamed, so a file nobody edits kept
``recent_mod_count`` from then while a fresh index counts from today's window.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from collections.abc import Iterable
from pathlib import Path
from typing import Any


async def recount_recent_commits(session: Any, repo_id: str, repo_path: Any) -> int:
    """Recount ``recent_mod_count`` as of the indexed commit; return the rows changed.

    Reads every row and dates its commits with git, too slow for each update: the
    periodic re-score runs it, so a count can be a week old.
    """
    from sqlalchemy import select, update

    from repowise.core.analysis.health.function_blame_rollup import (
        _RECENT_WINDOW_DAYS,
        COMMIT_SET_LIMIT,
    )
    from repowise.core.ingestion.git_indexer import GitIndexer
    from repowise.core.persistence.models import GitFunctionBlame

    rows = await session.execute(
        select(
            GitFunctionBlame.id,
            GitFunctionBlame.recent_mod_count,
            GitFunctionBlame.commit_shas_json,
        ).where(
            GitFunctionBlame.repository_id == repo_id,
            GitFunctionBlame.commit_shas_json.isnot(None),
        )
    )
    held = [(id_, count, json.loads(raw)) for id_, count, raw in rows]
    times = await asyncio.to_thread(_author_times, repo_path, {s for *_, shas in held for s in shas})
    if not times:
        return 0
    anchor = await asyncio.to_thread(GitIndexer(repo_path).window_anchor)
    since = int(anchor.timestamp()) - _RECENT_WINDOW_DAYS * 86400
    changed = []
    for id_, count, shas in held:
        # A commit git no longer holds leaves the row as it was.
        if not all(sha in times for sha in shas):
            continue
        recent = sum(times[sha] >= since for sha in shas)
        # A full list of recent commits was cut at the limit, so it says nothing.
        if recent != count and recent < COMMIT_SET_LIMIT:
            changed.append({"id": id_, "recent_mod_count": recent})
    if changed:
        await session.execute(update(GitFunctionBlame), changed)
    return len(changed)


def _author_times(repo_path: Any, shas: Iterable[str]) -> dict[str, int]:
    """Author date of each of *shas* git holds; none when git cannot say."""
    from repowise.core.analysis.git_cli import run_git

    given = "\n".join(sorted(shas))
    if not given:
        return {}
    args = ["log", "--no-walk=unsorted", "--ignore-missing", "--no-show-signature"]
    try:
        done = run_git([*args, "--format=%H %at", "--stdin"], Path(repo_path), input=given)
    except (OSError, subprocess.SubprocessError):
        return {}
    if done.returncode != 0:
        return {}
    return {sha: int(at) for sha, at in map(str.split, done.stdout.splitlines())}
