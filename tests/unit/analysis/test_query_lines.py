"""``query_lines``: a per-test map measured before the change's base still matches by line.

Real git repositories: the map's commit *M*, the change's base *B* and head *H*.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from repowise.core.analysis.changed_lines import change_set
from repowise.core.analysis.test_collection import indexed_lines, query_lines

TEN = "".join(f"v{i} = {i}\n" for i in range(1, 11))


def _git(cwd, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _commit(repo, files: dict[str, str | None], message: str) -> str:
    for path, text in files.items():
        if text is None:
            _git(repo, "rm", "-q", path)
        else:
            (repo / path).write_text(text, encoding="utf-8")
            _git(repo, "add", path)
    _git(repo, "commit", "-qm", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@t.co")
    _git(tmp_path, "config", "user.name", "t")
    return tmp_path


def _edit(text: str, line: int, new: str) -> str:
    lines = text.splitlines(keepends=True)
    lines[line - 1] = new
    return "".join(lines)


def test_lines_move_back_through_a_pure_shift(repo) -> None:
    measured = _commit(repo, {"mod.py": TEN, "other.py": TEN}, "map")
    base_text = "a = 0\nb = 0\nc = 0\n" + TEN  # three lines on top: v5 is now line 8
    _commit(repo, {"mod.py": base_text}, "shift")
    _commit(
        repo,
        {"mod.py": _edit(base_text, 8, "v5 = 50\n"), "other.py": _edit(TEN, 2, "x\n")},
        "change",
    )
    change = change_set(str(repo), "HEAD~1..HEAD")
    assert query_lines(change, measured, repo) == {"mod.py": {5}, "other.py": {2}}
    # Without a checkout, nothing moves the lines: matched by file.
    assert query_lines(change, measured) == {"mod.py": None, "other.py": None}


def test_a_line_edited_since_the_map_is_matched_by_file(repo) -> None:
    measured = _commit(repo, {"mod.py": TEN, "other.py": TEN}, "map")
    base_text = _edit(TEN, 5, "v5 = 'rewritten'\n")
    _commit(repo, {"mod.py": base_text}, "rewrite v5")
    change_text = _edit(base_text, 5, "v5 = 'again'\n")
    _commit(repo, {"mod.py": change_text, "other.py": _edit(TEN, 9, "y\n")}, "change")
    change = change_set(str(repo), "HEAD~1..HEAD")
    # Only the file with the rewritten line falls back; the other still matches by line.
    assert query_lines(change, measured, repo) == {"mod.py": None, "other.py": {9}}


def test_a_line_beside_code_removed_since_the_map_is_matched_by_file(repo) -> None:
    measured = _commit(repo, {"mod.py": TEN}, "map")
    base_text = "".join(TEN.splitlines(keepends=True)[:4] + TEN.splitlines(keepends=True)[6:])
    _commit(repo, {"mod.py": base_text}, "drop v5 and v6")
    _commit(repo, {"mod.py": _edit(base_text, 5, "v7 = 70\n")}, "change")  # v7 sat beside them
    change = change_set(str(repo), "HEAD~1..HEAD")
    assert query_lines(change, measured, repo) == {"mod.py": None}


def test_a_map_off_the_base_history_is_matched_by_file(repo) -> None:
    _commit(repo, {"mod.py": TEN}, "root")
    _git(repo, "checkout", "-qb", "side")
    measured = _commit(repo, {"side.py": "s = 1\n"}, "side only")
    _git(repo, "checkout", "-q", "-")
    _commit(repo, {"mod.py": _edit(TEN, 3, "v3 = 30\n")}, "change")
    change = change_set(str(repo), "HEAD~1..HEAD")
    assert query_lines(change, measured, repo) == {"mod.py": None}
    assert query_lines(change, "0" * 40, repo) == {"mod.py": None}  # not in the clone


def test_a_file_renamed_since_the_map_is_matched_by_file(repo) -> None:
    measured = _commit(repo, {"old.py": TEN}, "map")
    _git(repo, "mv", "old.py", "new.py")
    _git(repo, "commit", "-qm", "rename")
    _commit(repo, {"new.py": _edit(TEN, 4, "v4 = 40\n")}, "change")
    change = change_set(str(repo), "HEAD~1..HEAD")
    assert query_lines(change, measured, repo) == {"new.py": None}


def test_a_map_at_either_end_needs_no_git(repo) -> None:
    base = _commit(repo, {"mod.py": TEN}, "base")
    head = _commit(repo, {"mod.py": "top = 0\n" + _edit(TEN, 3, "v3 = 30\n")}, "change")
    change = change_set(str(repo), "HEAD~1..HEAD")
    assert query_lines(change, base) == {"mod.py": {1, 3}}
    assert query_lines(change, head) == {"mod.py": {1, 4}}


def test_a_bracketed_path_moves_its_lines_too(repo) -> None:
    (repo / "app" / "[slug]").mkdir(parents=True)
    path = "app/[slug]/page.py"
    measured = _commit(repo, {path: TEN}, "map")
    base_text = "a = 0\n" + TEN
    _commit(repo, {path: base_text}, "shift")
    _commit(repo, {path: _edit(base_text, 6, "v5 = 50\n")}, "change")
    change = change_set(str(repo), "HEAD~1..HEAD")
    assert query_lines(change, measured, repo) == {path: {5}}


FUNCTIONS = "def f():\n    return 1\n\n\ndef g():\n    return 2\n"


def test_indexed_lines_are_numbered_as_the_index_has_them(repo) -> None:
    indexed = _commit(repo, {"mod.py": FUNCTIONS}, "index")
    grown = "import os\n" * 7 + FUNCTIONS
    base = _commit(repo, {"mod.py": grown}, "imports")
    edited = "import re\n" * 5 + grown.replace("return 2", "return 22")
    _commit(repo, {"mod.py": edited}, "edit g")
    change = change_set(str(repo), "HEAD")

    # Line 6 of the indexed file, 13 at the base and 18 now.
    assert indexed_lines(change, indexed, repo) == {"mod.py": {6}}
    assert indexed_lines(change, base, repo) == {"mod.py": {13}}
    # An index whose commit is unknown: the change's own numbers.
    assert indexed_lines(change, None, repo) == {"mod.py": {1, 2, 3, 4, 5, 18}}

    # So for a line the index has not seen.
    _commit(repo, {"mod.py": edited.replace("import re", "import sys", 1)}, "unseen line")
    assert indexed_lines(change_set(str(repo), "HEAD"), indexed, repo) == {"mod.py": {1}}


def test_code_added_between_two_functions_does_not_edit_the_second(repo) -> None:
    base = _commit(repo, {"mod.py": FUNCTIONS}, "index")
    added = FUNCTIONS.replace("def g", "def h():\n    return 3\n\n\ndef g")
    _commit(repo, {"mod.py": added}, "add h")

    # g starts on line 5.
    assert indexed_lines(change_set(str(repo), "HEAD"), base, repo) == {"mod.py": {4}}


def test_a_file_indexed_from_the_working_tree_keeps_the_changes_numbers(repo) -> None:
    base = _commit(repo, {"mod.py": FUNCTIONS, ".gitignore": ".repowise/\n"}, "index")
    shifted = "import os\n" * 5 + FUNCTIONS.replace("return 2", "return 22")
    (repo / "mod.py").write_text(shifted, encoding="utf-8")
    (repo / "new.py").write_text("def n():\n    return 1\n", encoding="utf-8")
    change = change_set(str(repo), working_tree=True)
    assert indexed_lines(change, base, repo) == {"mod.py": {6}, "new.py": {1, 2}}

    (repo / ".repowise").mkdir()
    (repo / ".repowise" / "state.json").write_text(json.dumps({"working_tree_paths": ["mod.py"]}))
    assert indexed_lines(change, base, repo)["mod.py"] == {1, 2, 3, 4, 5, 11}


def test_indexed_lines_survive_a_failed_move(repo, monkeypatch) -> None:
    from repowise.core.analysis import test_collection

    base = _commit(repo, {"mod.py": TEN}, "index")
    _commit(repo, {"mod.py": _edit(TEN, 3, "x\n")}, "change")
    change = change_set(str(repo), "HEAD")

    def broken(*args, **kwargs):
        raise RuntimeError("no git")

    monkeypatch.setattr(test_collection, "query_lines", broken)
    assert indexed_lines(change, base, repo) == {"mod.py": {3}}
