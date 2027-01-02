"""After a commit that only edits documents, dead code says what a fresh index says."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from .test_update_moved_bars import _INIT, _UPDATE, _Repo
from .test_update_subfolder_git_keys import _FOLDER, _Below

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
# The page computes which script it loads: ``numberFormat`` is one while a file names it.
_FILES |= {
    "web/page.ftl": '<script src="js/${key}.js"></script>\n',
    "web/js/numberFormat.js": "export function start() {\n  return 1;\n}\n",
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


@pytest.mark.parametrize("named", [True, False], ids=["named", "not-named-any-more"])
def test_a_document_that_names_a_computed_script_moves_its_finding(
    tmp_path, monkeypatch, named
) -> None:
    """The script has no finding while the document names it, so no stored row tells."""
    naming, plain = ({"docs/guide.md": f"# Guide\n\n{t}\n"} for t in ("Set numberFormat.", "Plain."))
    start, edit = (plain, naming) if named else (naming, plain)
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_FILES)
    repo.init()
    repo.commit(start)
    script = ("web/js/numberFormat.js", None, "unreachable_file")
    assert (script in _findings(repo.run(repo.path, _UPDATE))) is named

    repo.commit(edit)
    after = _findings(repo.run(repo.path, _UPDATE))
    assert after == _findings(repo.fresh())
    assert (script in after) is not named


def test_a_subfolder_s_document_that_names_them_no_more_moves_the_findings(
    tmp_path, monkeypatch
) -> None:
    """Git keeps the document under its path from the top of the repository."""
    repo = _Below(tmp_path, monkeypatch)
    named = "# Guide\n\nCall `old_total`, read OldReport and set numberFormat.\n"
    files = {**_FILES, "docs/guide.md": named}
    repo.commit({f"{_FOLDER}/{path}": text for path, text in files.items()})
    repo.run(repo.folder, _INIT)
    repo.commit({f"{_FOLDER}/docs/guide.md": named + "\nMore plain words.\n"})
    before = _findings(repo.run(repo.folder, _UPDATE))
    repo.commit({f"{_FOLDER}/docs/guide.md": "# Guide\n\nPlain words.\n"})
    after = _findings(repo.run(repo.folder, _UPDATE))
    assert after == _findings(repo.fresh())
    assert before["pkg/totals.py", "old_total", "unused_export"] != (
        after["pkg/totals.py", "old_total", "unused_export"]
    )
    assert ("web/js/numberFormat.js", None, "unreachable_file") in after.keys() - before.keys()
