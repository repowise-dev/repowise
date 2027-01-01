"""A coverage report written since the last index judges every file it speaks of again.

After each commit here the health and coverage rows of the update equal a fresh index.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.main import cli
from repowise.core.persistence import crud
from repowise.core.pipeline import full_index
from repowise.core.workspace.config import RepoEntry, WorkspaceConfig

from .test_update_moved_bars import (
    _BASE,
    _INIT,
    _UPDATE,
    _long,
    _of_health,
    _re_scores,
    _Repo,
    _shown,
)
from .update_parity.store_compare import compare

_FEES, _TOLLS = "rules/fees.py", "rules/tolls.py"
_CODE = {
    _FEES: "def small(row):\n    return row\n\n\n" + _long("fees").replace("total", "found"),
    _TOLLS: "def short(row):\n    return -row\n\n\n" + _long("tolls").replace("total", "added"),
}
_ALL = range(1, 1000)
# In every report: one that maps to too few files is refused.
_OTHERS = dict.fromkeys(("doubles", "files", "pairs"), _ALL)
_LINES = {
    path: [n for n, line in enumerate(text.splitlines(), 1) if line.strip()]
    for path, text in {**_BASE, **_CODE}.items()
}
_ELSEWHERE = {"rules/bootstrap.py": "READY = False\n"}


def _report(**hit: range) -> dict[str, str]:
    """An lcov report over *hit*, the lines that ran in ``rules/<name>.py``."""
    return {
        "lcov.info": "TN:\n"
        + "".join(
            f"SF:rules/{name}.py\n"
            + "".join(f"DA:{n},{int(n in ran)}\n" for n in _LINES[f"rules/{name}.py"])
            + "end_of_record\n"
            for name, ran in {**_OTHERS, **hit}.items()
        )
    }


def _start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str]) -> _Repo:
    repo = _Repo(tmp_path, monkeypatch)
    # An index says so (2) when a report names a file it does not have.
    repo.exits = (0, 2)
    repo.commit({**_BASE, **files})
    repo.init()
    return repo


def _follow(repo: _Repo, files: dict[str, str | None]) -> None:
    repo.commit(files)
    different = [
        d
        for d in compare(repo.run(repo.path, _UPDATE), repo.fresh())[0]
        if _of_health(d) or d.label.startswith("coverage_files")
    ]
    assert not different, _shown(different)


def _measured(repo: _Repo) -> dict[str, float]:
    with closing(sqlite3.connect(repo.path / ".repowise" / "wiki.db")) as db:
        rows = db.execute("SELECT file_path, line_coverage_pct FROM health_file_metrics")
        return {path: pct for path, pct in rows if path in _CODE and pct is not None}


def _health(store: Path) -> list[tuple]:
    with closing(sqlite3.connect(store / "wiki.db")) as db:
        return db.execute(
            "SELECT m.file_path, m.score, m.line_coverage_pct, f.biomarker_type, f.severity, f.reason"
            " FROM health_file_metrics m LEFT JOIN health_findings f"
            " ON f.file_path = m.file_path AND f.status = 'open' ORDER BY 1, 4, 6"
        ).fetchall()


def test_a_newer_report_judges_the_files_nobody_edited(tmp_path, monkeypatch) -> None:
    repo = _start(tmp_path, monkeypatch, {**_CODE, **_report(fees=range(3), tolls=range(3))})
    assert _measured(repo)[_FEES] < 5

    _follow(repo, {**_ELSEWHERE, **_report(fees=_ALL, tolls=range(3))})
    assert _measured(repo)[_FEES] == 100
    assert _measured(repo)[_TOLLS] < 5

    # Covers fewer files: the other has no measurement now.
    _follow(repo, {"rules/bootstrap.py": "READY = 2\n", **_report(tolls=range(3))})
    assert _measured(repo).keys() == {_TOLLS}


def test_as_many_other_lines_are_another_coverage(tmp_path, monkeypatch) -> None:
    half = len(_LINES[_FEES]) // 2
    first, last = _LINES[_FEES][half - 1], _LINES[_FEES][-half]
    repo = _start(tmp_path, monkeypatch, {**_CODE, **_report(fees=range(first + 1))})
    before = _measured(repo)

    _follow(repo, {**_ELSEWHERE, **_report(fees=range(last, 1000))})
    assert _measured(repo) == before


@pytest.mark.parametrize("known_before", [False, True], ids=["same-commit", "report-first"])
def test_a_new_file_is_measured_by_a_report_that_names_it(
    tmp_path, monkeypatch, known_before
) -> None:
    both = _report(fees=range(3), tolls=_ALL)
    first = both if known_before else _report(fees=range(3))
    repo = _start(tmp_path, monkeypatch, {_FEES: _CODE[_FEES], **first})

    _follow(repo, {_TOLLS: _CODE[_TOLLS], **({} if known_before else both)})
    assert _measured(repo)[_TOLLS] == 100


def test_a_report_may_name_a_file_that_is_gone(tmp_path, monkeypatch) -> None:
    repo = _start(tmp_path, monkeypatch, {**_CODE, **_report(fees=range(3), tolls=_ALL)})

    _follow(repo, {_TOLLS: None, **_report(fees=_ALL, tolls=range(3))})
    assert _measured(repo) == {_FEES: 100}


def test_a_report_that_is_gone_moves_nothing(tmp_path, monkeypatch) -> None:
    repo = _start(tmp_path, monkeypatch, {**_CODE, **_report(fees=_ALL, tolls=range(3))})
    before = _measured(repo)

    repo.commit({**_ELSEWHERE, "lcov.info": None})
    repo.run(repo.path, _UPDATE)
    assert before == _measured(repo)


def test_coverage_added_without_a_commit_is_read_by_the_next_update(tmp_path, monkeypatch) -> None:
    repo = _start(tmp_path, monkeypatch, _CODE)
    report = tmp_path / "ci.info"
    report.write_text(_report(fees=range(3), tolls=_ALL)["lcov.info"], encoding="utf-8")
    scored = _re_scores(monkeypatch)

    store = repo.run(repo.path, ("coverage", "add", str(report), "--path"))
    assert (scored, _measured(repo)) == ([], {})
    repo.run(repo.path, _UPDATE)
    assert _measured(repo)[_TOLLS] == 100
    updated = _health(store)
    repo.run(repo.path, _UPDATE)
    assert scored == [1]
    repo.run(repo.path, ("health", "--recompute"))
    assert _health(store) == updated


@pytest.mark.parametrize("flags", [(), ("--index-only",)], ids=["docs", "index-only"])
@pytest.mark.parametrize("init", [_INIT, ("init", "--index-only", *_INIT[1:])], ids=["wiki", "bare"])
def test_a_workspace_update_reads_coverage_added_without_a_commit(
    tmp_path, monkeypatch, init, flags
) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.exits = (0, 2)
    repo.commit({**_BASE, **_CODE})
    store = repo.run(repo.path, init)
    root = repo.path.parent
    WorkspaceConfig(repos=[RepoEntry(path="repo", alias="repo", is_primary=True)]).save(root)
    monkeypatch.delenv("REPOWISE_DB_URL")

    async def full(*_args, **_kwargs):
        raise AssertionError("coverage alone needs no full index")

    monkeypatch.setattr(full_index, "index_repo_full", full)

    def update() -> str:
        args = ["update", str(root), "--workspace", "--no-agents", *flags]
        result = CliRunner().invoke(cli, args, catch_exceptions=False)
        assert result.exit_code == 0, result.output
        return result.output

    update()
    assert "up to date" in update()
    report = tmp_path / "ci.info"
    report.write_text(_report(fees=range(3), tolls=_ALL)["lcov.info"], encoding="utf-8")
    repo.run(repo.path, ("coverage", "add", str(report), "--path"))
    monkeypatch.delenv("REPOWISE_DB_URL")

    update()
    assert _measured(repo)[_TOLLS] == 100
    updated = _health(store)
    assert "up to date" in update()
    repo.run(repo.path, ("health", "--recompute"))
    assert _health(store) == updated


def test_an_unreadable_store_moves_nothing_and_is_made_up_for(tmp_path, monkeypatch) -> None:
    repo = _start(tmp_path, monkeypatch, {**_CODE, **_report(fees=range(3), tolls=_ALL)})
    before = _measured(repo)

    async def fails(*_args, **_kwargs):
        raise OSError("locked")

    with monkeypatch.context() as patched:
        patched.setattr(crud, "load_coverage_map", fails)
        repo.commit({**_ELSEWHERE, **_report(fees=_ALL, tolls=range(3))})
        repo.run(repo.path, _UPDATE)
    assert _measured(repo) == before

    _follow(repo, {"rules/bootstrap.py": "READY = 2\n"})
    assert _measured(repo)[_FEES] == 100


def test_the_first_code_of_a_repository_comes_with_its_report(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.exits = (0, 2)
    repo.commit({"README.md": "# Rules\n"})
    repo.init()
    _follow(repo, {**_BASE, **_CODE, **_report(fees=range(0), tolls=_ALL)})
    assert _measured(repo).keys() == _CODE.keys()
