"""A test that starts or stops to call a function moves the finding of a file nobody edited."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from repowise.cli.commands.update_cmd import command
from tests.integration.test_update_moved_bars import _BASE as _MANY
from tests.integration.test_update_moved_bars import _UPDATE, _cannot_read, _long, _Repo, _shown
from tests.integration.update_parity.store_compare import compare

_CALC = "rules/calc.py"
_CALLS = "    assert {name}(*range(12)) == 0\n"


def _test_of(name: str) -> str:
    return f"from rules.calc import {name}\n\n\ndef test_{name}():\n" + _CALLS.format(name=name)


# ``first`` has a test, so the file counts as tested whatever happens to ``second``.
_BASE = {
    "rules/__init__.py": "",
    _CALC: _long("first") + "\n\n" + _long("second").replace("total", "found"),
    "rules/other.py": "def other(row):\n    return row\n",
    "tests/test_first.py": _test_of("first"),
}
_SECOND = "tests/test_second.py"


def _tiers(repo: _Repo) -> dict[str, str]:
    with closing(sqlite3.connect(repo.path / ".repowise" / "wiki.db")) as db:
        return dict(
            db.execute(
                "SELECT function_name, json_extract(details_json, '$.coverage_tier') "
                "FROM health_findings WHERE biomarker_type = 'untested_complexity' "
                "AND status = 'open' AND file_path = ?",
                (_CALC,),
            )
        )


def test_a_test_of_a_function_comes_and_goes(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    repo.init()
    untested = _tiers(repo)
    assert "second" in untested

    different, _ = repo.follow({_SECOND: _test_of("second")})
    assert not different, _shown(different)
    assert _tiers(repo) != untested

    different, _ = repo.follow({_SECOND: None})
    assert not different, _shown(different)
    assert _tiers(repo) == untested


def test_a_deleted_test_leaves_the_functions_it_reached(tmp_path, monkeypatch) -> None:
    """The finding stands, for another test is nearer, and the list of tests is shorter.
    In a repository of a few files each would be judged again for its performance."""
    also = "tests/test_more.py"
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit({**_MANY, **_BASE, also: _test_of("first").replace("test_first", "test_more")})
    repo.init()
    repo.commit({also: None})
    found = compare(repo.run(repo.path, _UPDATE), repo.fresh())[0]
    assert not (moved := [d for d in found if d.label.startswith("function_facts")]), _shown(moved)


@pytest.mark.parametrize("unread", ["the-file", "the-stored-tests"])
def test_a_test_that_came_during_a_failed_read(tmp_path, monkeypatch, unread) -> None:
    """That update stores the new test and leaves the finding: the next one sees no difference."""
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    repo.init()
    untested = _tiers(repo)
    with monkeypatch.context() as patched:
        if unread == "the-file":
            _cannot_read(patched, _CALC)
        else:
            patched.setattr(command, "_load_stored_file_signals", lambda _path: None)
        repo.commit({_SECOND: _test_of("second")})
        repo.run(repo.path, _UPDATE)
    assert _tiers(repo) == untested

    different, _ = repo.follow({"rules/other.py": "def other(row):\n    return [row]\n"})
    assert not different, _shown(different)
    assert _tiers(repo) != untested


# Only a call maps a function. One without is never mapped, so NULL is a full answer there.
_CALLED = {
    "rules/user.py": "from rules.calc import second\n\n\ndef use(rows):\n    return second(*rows)\n"
}


@pytest.mark.parametrize(
    ("stored", "called"),
    [(None, _CALLED), ("{not json", _CALLED), ("{not json", {})],
    ids=["never-mapped", "unreadable", "unreadable-without-a-caller"],
)
def test_a_function_without_a_stored_answer_is_judged(
    tmp_path, monkeypatch, stored, called
) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit({**_BASE, **called})
    repo.init()
    with closing(sqlite3.connect(repo.path / ".repowise" / "wiki.db")) as db, db:
        # ``second`` has no test, so an answer read as "no test" would say nothing moved.
        facts = db.execute(
            "UPDATE function_facts SET tests_json = ? WHERE symbol_id = ?",
            (stored, f"{_CALC}::second"),
        )
        found = db.execute(
            "DELETE FROM health_findings WHERE biomarker_type = 'untested_complexity' "
            "AND function_name = 'second'"
        )
        assert (facts.rowcount, found.rowcount) == (1, 1)

    different, _ = repo.follow({"rules/other.py": "def other(row):\n    return [row]\n"})
    assert not [d for d in different if "untested_complexity" in d.label], _shown(different)
