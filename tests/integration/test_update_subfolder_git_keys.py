"""An index of a subfolder names files one way, also one that stored git's paths before."""

from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from tests.integration.test_update_moved_bars import _INIT, _UPDATE, _git, _Repo, _shown
from tests.integration.update_parity.store_compare import compare

_FOLDER = "shop"
_TABLES = ("git_metadata", "git_commit_files", "fix_events", "git_function_blame")
_TEXT = "def {name}(row):\n    total = row + {n}\n    return total\n"


class _Below(_Repo):
    """:class:`_Repo` with the index on a folder of the repository."""

    @property
    def folder(self) -> Path:
        return self.path / _FOLDER

    def commit(self, files: dict[str, str | None]) -> None:
        super().commit(files)
        _git(self.path, "commit", "-q", "--amend", "-m", f"fix: day {self.day}", day=self.day)

    def fresh(self) -> Path:
        repo = self.root / f"fresh{self.day}" / "repo"
        shutil.copytree(self.path, repo, ignore=shutil.ignore_patterns(".repowise"))
        return self.run(repo / _FOLDER, _INIT)


def _paths(store: Path) -> dict[str, set[str]]:
    with closing(sqlite3.connect(store / "wiki.db")) as db:
        return {
            table: {path for (path,) in db.execute(f"SELECT file_path FROM {table}")}
            for table in _TABLES
        }


def _key_by_git_root(store: Path, *, file_rows: bool = True) -> None:
    """Spell the stored git rows as an index from before the change did."""
    with closing(sqlite3.connect(store / "wiki.db")) as db, db:
        for table in _TABLES[:3]:
            db.execute(f"UPDATE {table} SET file_path = '{_FOLDER}/' || file_path")
        db.execute("DELETE FROM git_function_blame")
        if not file_rows:
            db.execute("DELETE FROM git_metadata")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Below:
    repo = _Below(tmp_path, monkeypatch)
    names = ("price", "tax", "total")
    repo.commit({f"{_FOLDER}/{name}.py": _TEXT.format(name=name, n=0) for name in names})
    for n in range(1, 4):
        repo.write({f"{_FOLDER}/{name}.py": _TEXT.format(name=name, n=n) for name in names[:2]})
        repo.commit({"other/notes.py": f"N = {n}\n"})
    return repo


def _differences(store: Path, fresh: Path) -> list:
    return [d for d in compare(store, fresh)[0] if d.label.startswith(_TABLES)]


@pytest.mark.parametrize("args", [_UPDATE, _INIT], ids=["update", "init"])
@pytest.mark.parametrize("file_rows", [True, False], ids=["", "no_file_rows"])
def test_rows_stored_under_git_s_paths_leave_with_the_next_run(
    repo: _Below, args, file_rows: bool
) -> None:
    store = repo.run(repo.folder, _INIT)
    found = _paths(store)
    assert found["git_metadata"] == {"price.py", "tax.py", "total.py"}
    assert found["git_function_blame"] <= found["git_metadata"] and found["git_function_blame"]
    assert found["fix_events"] and found["git_commit_files"]
    _key_by_git_root(store, file_rows=file_rows)

    # One file leaves and one changes; ``total.py`` is not touched.
    repo.commit(
        {
            f"{_FOLDER}/tax.py": None,
            f"{_FOLDER}/vat.py": _TEXT.format(name="tax", n=3),
            f"{_FOLDER}/price.py": _TEXT.format(name="price", n=9),
        }
    )
    repo.run(repo.folder, args)

    different = _differences(store, repo.fresh())
    assert not different, _shown(different)


def test_a_walk_that_reads_nothing_keeps_the_stored_history(
    repo: _Below, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.core.ingestion.git_indexer import GitIndexer

    store = repo.run(repo.folder, _INIT)
    _key_by_git_root(store)
    before = _paths(store)
    repo.commit({f"{_FOLDER}/price.py": _TEXT.format(name="price", n=9)})

    with monkeypatch.context() as broken:
        broken.setattr(GitIndexer, "_get_tracked_files", lambda *_: [])
        repo.run(repo.folder, _UPDATE)
    assert _paths(store)["git_commit_files"] == before["git_commit_files"]

    # The next run that can read it finishes the job.
    repo.commit({f"{_FOLDER}/price.py": _TEXT.format(name="price", n=10)})
    repo.run(repo.folder, _UPDATE)
    different = _differences(store, repo.fresh())
    assert not different, _shown(different)
