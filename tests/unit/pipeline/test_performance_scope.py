"""An update re-scores performance only where the edit can move a finding.

Every case checks the scope and that it is enough: findings of the files in it
from the new tree, plus the stored ones of the rest, equal a full pass.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core.analysis.execution_graph import ExecutionGraphIndex
from repowise.core.analysis.health import HealthAnalyzer
from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.pipeline.incremental import performance_scope
from repowise.core.pipeline.incremental.performance_scope import affected_by_moved_symbols

DB = (
    "from sqlalchemy import select\n\n"
    "def fetch_one(session, rid):\n"
    "    return session.execute(select(rid))\n\n"
    "def label(value):\n"
    "    return str(value)\n"
)
FILES = {
    "db.py": DB,
    "service.py": (
        "from db import fetch_one\n\n"
        "def fetch_all(session, ids):\n"
        "    for rid in ids:\n"
        "        fetch_one(session, rid)\n"
    ),
    "names.py": (
        "from db import label\n\n"
        "def names(values):\n"
        "    for value in values:\n"
        "        label(value)\n"
    ),
}


def _index(root: Path, files: dict[str, str]):
    root.mkdir()
    for name, source in files.items():
        (root / name).write_text(source, encoding="utf-8")
    parser, builder, parsed = ASTParser(), GraphBuilder(repo_path=root), {}
    for info in FileTraverser(root).traverse():
        parsed[info.path] = parser.parse_file(info, Path(info.abs_path).read_bytes())
        builder.add_file(parsed[info.path])
    graph = builder.build()
    return parsed, graph, ExecutionGraphIndex(graph)


def _findings(root: Path, parsed, graph, only: set[str] | None = None):
    analyzer = HealthAnalyzer(graph, parsed_files=list(parsed.values()), repo_root=root)
    return {
        (f.file_path, f.biomarker_type, f.line_start, tuple(f.details.get("path", ())))
        for f in analyzer.analyze(changed_files=only).findings
        if f.dimension == "performance"
    }


def _scope(
    tmp_path: Path,
    after: dict[str, str],
    renamed: dict[str, str] | None = None,
    before: dict[str, str] = FILES,
):
    """The scope of going from *before* to *after*, checked against a full pass."""
    renamed = renamed or {}
    old_parsed, old_graph, old_index = _index(tmp_path / "old", before)
    parsed, graph, index = _index(tmp_path / "new", after)
    stored = {(s, t) for s, targets in old_index.forward.items() for t in targets}
    diffs = [
        SimpleNamespace(
            path=path,
            old_path=renamed.get(path),
            status="renamed" if path in renamed else "modified" if path in before else "added",
            old_parsed=old_parsed.get(renamed.get(path, path)),
            new_parsed=parsed[path],
        )
        for path in after
        if before.get(path) != after[path]
    ]
    diffs += [
        SimpleNamespace(
            path=path, old_path=None, status="deleted", old_parsed=old_parsed[path], new_parsed=None
        )
        for path in before
        if path not in after and path not in renamed.values()
    ]
    analyzer = HealthAnalyzer(graph, parsed_files=list(parsed.values()), repo_root=tmp_path / "new")
    old_texts = {path: source.encode() for path, source in before.items()}
    affected = affected_by_moved_symbols(index, stored, diffs, old_texts, analyzer)
    if affected is None:
        return None
    scope = (affected | {diff.path for diff in diffs}) & set(parsed)
    kept = {f for f in _findings(tmp_path / "old", old_parsed, old_graph) if f[0] not in scope}
    kept = {f for f in kept if f[0] in after}
    fresh = {f for f in _findings(tmp_path / "new", parsed, graph, scope) if f[0] in scope}
    assert kept | fresh == _findings(tmp_path / "new", parsed, graph)
    return scope


def test_the_loop_over_a_database_helper_is_a_finding(tmp_path: Path) -> None:
    """Without it the cases below would compare nothing."""
    parsed, graph, _ = _index(tmp_path / "old", FILES)
    assert "service.py" in {f[0] for f in _findings(tmp_path / "old", parsed, graph)}


def test_an_edit_inside_a_body_reaches_no_other_file(tmp_path: Path) -> None:
    edited = "# moved down\n" + DB.replace("str(value)", "repr(value)")
    assert _scope(tmp_path, FILES | {"db.py": edited}) == {"db.py"}


def test_a_function_that_stops_doing_io_reaches_its_callers_only(tmp_path: Path) -> None:
    edited = DB.replace("session.execute(select(rid))", "rid")
    assert _scope(tmp_path, FILES | {"db.py": edited}) == {"db.py", "service.py"}


def test_a_function_that_starts_doing_io_reaches_its_callers(tmp_path: Path) -> None:
    edited = DB.replace(
        "def label(value):\n    return str(value)",
        "def label(value, session=None):\n    return session.execute(select(value))",
    )
    assert _scope(tmp_path, FILES | {"db.py": edited}) == {"db.py", "names.py"}


def test_a_new_call_in_the_middle_reaches_the_loop_above_it(tmp_path: Path) -> None:
    edited = DB.replace("return str(value)", "return fetch_one(None, value)")
    assert _scope(tmp_path, FILES | {"db.py": edited}) == {"db.py", "names.py", "service.py"}


def test_a_removed_file_reaches_what_called_it(tmp_path: Path) -> None:
    after = {path: source for path, source in FILES.items() if path != "db.py"}
    assert _scope(tmp_path, after) == {"service.py", "names.py"}


def test_a_removed_caller_reaches_the_function_it_called(tmp_path: Path) -> None:
    """Two callers make the blocking call hot, one does not."""
    caller = "from tool import run\n\ndef start(cmd):\n    return run(cmd)\n"
    before = {
        "tool.py": "import subprocess\n\ndef run(cmd):\n    return subprocess.run(cmd).returncode\n",
        "one.py": caller,
        "two.py": caller.replace("start", "begin"),
    }
    parsed, graph, _ = _index(tmp_path / "check", before)
    kinds = {f[:2] for f in _findings(tmp_path / "check", parsed, graph)}
    assert kinds == {("tool.py", "hot_path_sync_io")}
    after = {path: source for path, source in before.items() if path != "two.py"}
    assert "tool.py" in _scope(tmp_path, after, before=before)


def test_a_renamed_file_reaches_what_called_it(tmp_path: Path) -> None:
    after = {path: source for path, source in FILES.items() if path != "db.py"}
    after = {p: s.replace("from db ", "from store ") for p, s in after.items()} | {"store.py": DB}
    assert _scope(tmp_path, after, renamed={"store.py": "db.py"}) == set(after)


@pytest.mark.parametrize(
    "edited",
    [
        DB + "\nclass Row(Base):\n    owner = relationship('User')\n",
        DB + "\nclass Row(Base):\n    pass\n",
    ],
    ids=["relation", "parent"],
)
def test_an_edit_that_may_move_a_model_has_no_narrow_answer(tmp_path: Path, edited: str) -> None:
    assert _scope(tmp_path, FILES | {"db.py": edited}) is None


def test_an_unreadable_old_text_has_no_narrow_answer(tmp_path: Path) -> None:
    parsed, _graph, index = _index(tmp_path / "new", FILES)
    diff = SimpleNamespace(
        path="db.py", old_path=None, status="modified", old_parsed=None, new_parsed=parsed["db.py"]
    )
    analyzer = HealthAnalyzer(None, parsed_files=[], repo_root=tmp_path / "new")
    assert affected_by_moved_symbols(index, set(), [diff], {}, analyzer) is None


def test_a_large_change_has_no_narrow_answer(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(performance_scope, "_MAX_EDITED_FILES", 0)
    assert _scope(tmp_path, FILES | {"db.py": DB + "\n"}) is None
