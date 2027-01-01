"""After a commit that only edits documents, dead code says what a fresh index says."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from .test_update_moved_bars import _UPDATE, _Repo

_FILES = {
    "pkg/__init__.py": "",
    "pkg/totals.py": (
        "def add_one(value):\n    return value + 1\n\n\n"
        "def old_total(values):\n    total = 0\n    for value in values:\n"
        "        total += value\n    return total\n"
    ),
    "main.py": (
        "from pkg.totals import add_one\n\n\n"
        'if __name__ == "__main__":\n    print(add_one(2))\n'
    ),
    "src/main/java/shop/App.java": (
        "package shop;\n\npublic class App {\n"
        "    public static void main(String[] args) {\n        System.out.println(1);\n    }\n}\n"
    ),
    "src/main/java/old/OldReport.java": (
        "package old;\n\npublic class OldReport {\n"
        "    public int lines() {\n        return 3;\n    }\n}\n"
    ),
    "docs/guide.md": "# Guide\n\nPlain words.\n",
}
_NAMING = {"docs/guide.md": "# Guide\n\nCall `old_total` and read OldReport.\n"}
_PLAIN = {"docs/guide.md": "# Guide\n\nOther plain words.\n"}


def _findings(store: Path) -> dict[tuple, tuple]:
    with closing(sqlite3.connect(store / "wiki.db")) as db:
        rows = db.execute(
            "SELECT file_path, symbol_name, kind, confidence, safe_to_delete, reason,"
            " evidence_json FROM dead_code_findings"
        )
        return {row[:3]: row[3:] for row in rows}


@pytest.mark.parametrize(
    ("start", "edit", "safe"),
    [(_PLAIN, _NAMING, False), (_NAMING, _PLAIN, True)],
    ids=["a-document-names-it", "no-document-names-it-any-more"],
)
def test_a_documents_edit_moves_the_findings_it_names(
    tmp_path, monkeypatch, start, edit, safe
) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_FILES)
    repo.init()
    repo.commit(start)
    before = _findings(repo.run(repo.path, _UPDATE))

    repo.commit(edit)
    after = _findings(repo.run(repo.path, _UPDATE))
    assert after == _findings(repo.fresh())

    for key in (
        ("pkg/totals.py", "old_total", "unused_export"),
        ("src/main/java/old/OldReport.java", None, "unreachable_file"),
    ):
        assert before[key] != after[key]
    assert bool(after["pkg/totals.py", "old_total", "unused_export"][1]) is safe
