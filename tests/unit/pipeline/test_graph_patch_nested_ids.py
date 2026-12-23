"""Edits that make or end a collision between nested classes, against a full build.

A member of a nested class takes the longer id only while another class of the
same name declares one like it, so an edit of one class renames the other's.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit._graph_parity import PatchedRepo, parse_in_process

_JAVA = "class {0} {{\n  static class Row {{\n{1}  }}\n  void own(Row r) {{ r.size(); }}\n}}\n"
_CSHARP = "class {0} {{\n  public class Row {{\n{1}  }}\n  void own(Row r) {{ r.size(); }}\n}}\n"
_KOTLIN = "class {0} {{\n  class Row {{\n{1}  }}\n  fun own(r: Row) {{ r.size() }}\n}}\n"
_PYTHON = "class {0}:\n    class Row:\n        pass\n{1}\n"

_FILES = {
    "java": (
        "Table.java",
        _JAVA,
        "    int size() { return 1; }\n",
        "    int other() { return 1; }\n",
        {"Caller.java": "class Caller {\n  int run(First.Row r) { return r.size(); }\n}\n"},
    ),
    "csharp": (
        "Table.cs",
        _CSHARP,
        "    public int size() { return 1; }\n",
        "    public int other() { return 1; }\n",
        {"Caller.cs": "class Caller {\n  int run(First.Row r) { return r.size(); }\n}\n"},
    ),
    "kotlin": (
        "Table.kt",
        _KOTLIN,
        "    fun size(): Int { return 1 }\n",
        "    fun other(): Int { return 1 }\n",
        {"Caller.kt": "class Caller {\n  fun run(r: First.Row): Int { return r.size() }\n}\n"},
    ),
    "python": (
        "table.py",
        _PYTHON,
        "        def size(self): return 1\n",
        "        def other(self): return 1\n",
        {"caller.py": "from table import First\n\n\ndef run():\n    return First.Row().size()\n"},
    ),
}

_LANGUAGES = pytest.mark.parametrize("language", _FILES)


@pytest.fixture(autouse=True)
def _no_parse_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    parse_in_process(monkeypatch)


def _sizes(repo: PatchedRepo) -> set[str]:
    """The ids of every ``size`` in the full graph, after their file."""
    return {node.partition("::")[2] for node in repo.full[0] if node.endswith("::size")}


@_LANGUAGES
def test_a_member_that_starts_and_stops_colliding(tmp_path: Path, language: str) -> None:
    path, table, size, other, callers = _FILES[language]

    def files(second: str) -> dict[str, str]:
        return {path: table.format("First", size) + table.format("Second", second), **callers}

    repo = PatchedRepo(tmp_path, files(other))
    assert _sizes(repo) == {"Row::size"}
    for second, ids in ((size, {"First::Row::size", "Second::Row::size"}), (other, {"Row::size"})):
        _plan, wrong, _moved = repo.update(files(second))
        assert not wrong
        assert _sizes(repo) == ids


@_LANGUAGES
def test_a_member_that_moves_between_two_classes_of_one_name(tmp_path: Path, language: str) -> None:
    path, table, size, other, callers = _FILES[language]

    def files(first: str, second: str) -> dict[str, str]:
        return {path: table.format("First", first) + table.format("Second", second), **callers}

    repo = PatchedRepo(tmp_path, files(size, other))
    for first, second in ((other, size), (size, other)):
        _plan, wrong, _moved = repo.update(files(first, second))
        assert not wrong
        # Its id does not say whose it is, so only its edges move.
        assert _sizes(repo) == {"Row::size"}


@_LANGUAGES
def test_a_whole_class_that_appears_and_goes(tmp_path: Path, language: str) -> None:
    path, table, size, _other, callers = _FILES[language]
    alone = table.format("First", size)
    repo = PatchedRepo(tmp_path, {path: alone, **callers})
    assert _sizes(repo) == {"Row::size"}
    for text, count in ((alone + table.format("Second", size), 2), (alone, 1)):
        _plan, wrong, _moved = repo.update({path: text, **callers})
        assert not wrong
        assert len(_sizes(repo)) == count
