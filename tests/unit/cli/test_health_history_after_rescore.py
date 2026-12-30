"""The health history's newest point is the health an update leaves behind.

An update that scores the changed files and then every file again, as the first
one after an upgrade does, took its point between the two: new scores for the
changed files, old ones for the rest.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.helpers import load_state, release_update_lock, save_state
from repowise.cli.main import cli
from repowise.core.analysis.health import HEALTH_ANALYZER_VERSION


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _run(repo: Path, *args: str) -> None:
    result = CliRunner().invoke(cli, [args[0], str(repo), *args[1:]], catch_exceptions=False)
    release_update_lock(repo)
    assert result.exit_code == 0, result.output


def _sql(repo: Path, query: str) -> list[tuple]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db, db:
        return db.execute(query).fetchall()


_NESTED = """\
def g(a, b, c, d, rows):
    total = 0
    for row in rows:
        if a:
            if b:
                for x in row:
                    if c and x > 1:
                        while d:
                            if x % 2:
                                total += x
                            d -= 1
    return total
"""


@pytest.mark.parametrize("commit", [True, False])
@pytest.mark.parametrize("mode", [["--index-only"], ["--no-prose"]])
def test_a_rescored_update_stores_one_point_of_the_final_scores(
    tmp_path: Path, mode: list[str], commit: bool
) -> None:
    (tmp_path / "a.py").write_text("def f(x):\n    return x\n", encoding="utf-8")
    (tmp_path / "b.py").write_text(_NESTED, encoding="utf-8")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "one")
    _run(tmp_path, "init", "--yes", *mode)
    # As an analyzer without these rules left the store.
    _sql(tmp_path, "DELETE FROM health_findings")
    _sql(tmp_path, "UPDATE health_file_metrics SET score = 10.0")
    state = load_state(tmp_path)
    save_state(tmp_path, {**state, "health_analyzer_version": HEALTH_ANALYZER_VERSION - 1})
    if commit:
        (tmp_path / "a.py").write_text("def f(x):\n    return x + 1\n", encoding="utf-8")
        _git(tmp_path, "commit", "-qam", "two")

    _run(tmp_path, "update", *(mode if mode == ["--index-only"] else []))

    points = _sql(tmp_path, "SELECT per_file_scores_json FROM health_snapshots ORDER BY taken_at")
    live = dict(_sql(tmp_path, "SELECT file_path, score FROM health_file_metrics"))
    assert len(points) == 2
    assert live["b.py"] < 9.0
    assert json.loads(points[-1][0]) == pytest.approx(live)
