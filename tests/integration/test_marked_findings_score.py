"""A finding a person marked counts the same in a full index and in an update."""

from __future__ import annotations

import shutil
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.main import cli
from repowise.core.update_lock import release_own_update_lock

_NESTED = "".join(
    f"    if a > {i}:\n        for x in range(b):\n            if x % {i + 2} == 0 and c:\n"
    f"                if d or e:\n                    total += x * {i}\n"
    for i in range(12)
)
_CODE = f"def settle(a, b, c, d, e):\n    total = 0\n{_NESTED}    return total\n"
_FILE = "app/settle.py"
_COLUMNS = (
    "score, defect_score, maintainability_score, performance_score, "
    "structure_deduction, history_deduction"
)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@e.x", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _commit(repo: Path, message: str) -> None:
    _git(repo, "add", "app")
    _git(repo, "commit", "-qm", message)


def _run(command: str, repo: Path, *flags: str) -> None:
    done = CliRunner().invoke(cli, [command, str(repo), "--index-only", *flags])
    release_own_update_lock(repo)
    assert done.exit_code == 0, done.output


def _sql(repo: Path, query: str) -> list[tuple]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn, conn:
        return conn.execute(query).fetchall()


def _scores(repo: Path) -> list[tuple]:
    return _sql(repo, f"SELECT file_path, {_COLUMNS} FROM health_file_metrics ORDER BY 1")


def _findings(repo: Path) -> list[tuple]:
    return _sql(
        repo,
        "SELECT file_path, biomarker_type, function_name, status, health_impact"
        " FROM health_findings ORDER BY 1, 2, 3, 4",
    )


def _score(repo: Path) -> float:
    return next(row[1] for row in _scores(repo) if row[0] == _FILE)


def _mark(repo: Path, status: str, which: str = "1") -> None:
    """The file's findings that *which* selects, as the triage list would."""
    _sql(
        repo,
        f"UPDATE health_findings SET status = '{status}' WHERE file_path = '{_FILE}' AND {which}",
    )


def _edit(repo: Path, name: str) -> None:
    with (repo / name).open("a", encoding="utf-8") as fh:
        fh.write("\n\n# A note\n")
    _commit(repo, "edit")


def _fresh(repo: Path, tmp_path: Path) -> Path:
    """A full index of the same tree, over the same marks."""
    copy = tmp_path / "fresh" / repo.name
    shutil.copytree(repo, copy)
    _sql(copy, f"UPDATE repositories SET local_path = '{copy}'")
    _run("init", copy, "--force", "--yes")
    return copy


@pytest.fixture(autouse=True)
def _own_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    (root / "app").mkdir(parents=True)
    (root / _FILE).write_text(_CODE, encoding="utf-8")
    (root / "app/other.py").write_text("def other():\n    return 1\n", encoding="utf-8")
    _git(root, "init", "-q")
    _commit(root, "init")
    _run("init", root)
    return root


@pytest.mark.parametrize("edited", [_FILE, "app/other.py"], ids=["changed", "untouched"])
@pytest.mark.parametrize("status", ["false_positive", "acknowledged", "resolved"])
def test_an_update_scores_a_marked_finding_as_a_full_index_does(
    repo: Path, tmp_path: Path, status: str, edited: str
) -> None:
    before = _score(repo)
    assert before < 10
    _mark(repo, status)
    _edit(repo, edited)

    _run("update", repo)

    assert _score(repo) == (10.0 if status == "false_positive" else before)
    fresh = _fresh(repo, tmp_path)
    assert _scores(repo) == _scores(fresh)
    if status != "resolved":  # The full index opens it again: it is still there.
        assert _findings(repo) == _findings(fresh)


def test_a_mark_taken_back_counts_again(repo: Path) -> None:
    before, findings = _scores(repo), _findings(repo)
    _mark(repo, "false_positive")
    _edit(repo, "app/other.py")
    _run("update", repo)
    assert _score(repo) == 10.0

    _mark(repo, "open")
    _edit(repo, "app/other.py")
    _run("update", repo)

    assert _scores(repo) == before
    assert _findings(repo) == findings


@pytest.mark.parametrize("command", ["update", "init"])
def test_an_acknowledged_finding_that_is_fixed_stops_counting(repo: Path, command: str) -> None:
    _mark(repo, "acknowledged")
    (repo / _FILE).write_text("def settle():\n    return 1\n", encoding="utf-8")
    _commit(repo, "simplify")
    flags = ("--force", "--yes") if command == "init" else ()
    _run(command, repo, *flags)
    assert _score(repo) == 10.0

    _edit(repo, "app/other.py")
    _run("update", repo)
    assert _score(repo) == 10.0


def test_one_false_positive_leaves_the_other_findings_counting(repo: Path, tmp_path: Path) -> None:
    scores = _scores(repo)
    _mark(repo, "false_positive", "biomarker_type = 'untested_complexity'")
    _edit(repo, "app/other.py")
    _run("update", repo)

    fresh = _fresh(repo, tmp_path)
    assert _scores(repo) == _scores(fresh)
    assert _findings(repo) == _findings(fresh)
    assert _score(repo) == next(row[1] for row in scores if row[0] == _FILE)


@pytest.mark.parametrize("status", ["resolved", "acknowledged", "false_positive"])
def test_a_marked_clone_whose_other_side_went_stops_counting(
    repo: Path, tmp_path: Path, status: str
) -> None:
    """The file of the finding has no change of its own."""
    (repo / "app/other.py").write_text(_CODE, encoding="utf-8")
    _commit(repo, "copy")
    _run("update", repo)
    clone = f"SELECT status FROM health_findings WHERE file_path = '{_FILE}' AND biomarker_type"
    assert _sql(repo, f"{clone} = 'dry_violation'") == [("open",)]
    _mark(repo, status, "biomarker_type = 'dry_violation'")
    (repo / "app/other.py").write_text("def other():\n    return 1\n", encoding="utf-8")
    _commit(repo, "one copy less")

    _run("update", repo)

    fresh = _fresh(repo, tmp_path)
    assert _scores(repo) == _scores(fresh)
    assert _findings(repo) == _findings(fresh)
    _edit(repo, "app/other.py")
    _run("update", repo)
    assert _score(repo) == _score(fresh)
