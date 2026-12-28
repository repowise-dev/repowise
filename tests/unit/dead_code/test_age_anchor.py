"""Dead-code git-age checks measure from the indexed commit, not the wall clock."""

from __future__ import annotations

import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from repowise.core.analysis.dead_code import DeadCodeAnalyzer
from repowise.core.analysis.dead_code import analyzer as analyzer_mod
from repowise.core.ingestion.git_indexer import file_history
from tests.unit.dead_code._helpers import _build_graph

_HEAD_DATE = "2020-06-01T00:00:00+00:00"


def _git_repo(root: Path) -> Path:
    env = {**os.environ, "GIT_AUTHOR_DATE": _HEAD_DATE, "GIT_COMMITTER_DATE": _HEAD_DATE}
    env.pop("REPOWISE_GIT_WINDOW_ANCHOR", None)
    run = {"cwd": root, "env": env, "check": True, "capture_output": True}
    subprocess.run(["git", "init", "-q"], **run)
    (root / "a.txt").write_text("a\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], **run)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init"], **run
    )
    return root


class _Clock(datetime):
    """A datetime whose ``now()`` is set by the test; dates built from it stay datetimes."""

    wall = datetime(2000, 1, 1, tzinfo=UTC)

    @classmethod
    def now(cls, tz=None):
        return cls.wall


def _ages_at(walls: tuple[datetime, ...], root: Path | None, monkeypatch) -> list[int]:
    monkeypatch.setattr(analyzer_mod, "datetime", _Clock)
    monkeypatch.setattr(file_history, "datetime", _Clock)
    seen = []
    for wall in walls:
        monkeypatch.setattr(_Clock, "wall", wall)
        analyzer = DeadCodeAnalyzer(_build_graph(nodes={}), repo_root=root)
        seen.append(analyzer.days_since(_Clock(2020, 5, 1, tzinfo=UTC)))
    return seen


_WALLS = (datetime(2020, 6, 2, tzinfo=UTC), datetime(2030, 1, 1, tzinfo=UTC))


def test_same_commit_gives_the_same_age_on_different_days(tmp_path, monkeypatch):
    monkeypatch.delenv("REPOWISE_GIT_WINDOW_ANCHOR", raising=False)
    root = _git_repo(tmp_path)
    assert _ages_at(_WALLS, root, monkeypatch) == [31, 31]


def test_without_a_repo_the_wall_clock_stands_in(monkeypatch):
    assert _ages_at(_WALLS, None, monkeypatch) == [32, 3532]


def test_days_since_reads_naive_datetimes_as_utc():
    anchor = datetime(2020, 6, 1, tzinfo=UTC)
    analyzer = DeadCodeAnalyzer(_build_graph(nodes={}), as_of=anchor)
    assert analyzer.days_since(datetime(2020, 5, 1)) == 31
