"""A profile of another commit than the indexed one joins only code that reads the same at both."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from sqlalchemy import select

from repowise.core.evidence.add import ingest_evidence
from repowise.core.persistence import create_session_factory, get_session
from repowise.core.persistence.database import create_engine, init_db
from repowise.core.persistence.models import (
    EvidenceRun,
    EvidenceSymbolCost,
    FunctionFact,
    GraphNode,
    HealthFileMetric,
    Repository,
    SymbolHotness,
    WikiSymbol,
)

#: The code profiled: build, f and h as the profile ran them.
OLD = {
    "src/app.py": "def build():\n    pass\n",
    "src/edited.py": "def f():\n    pass\n\n\ndef g():\n    return 1\n",
    "src/same.py": "def h():\n    pass\n",
}
#: The indexed commit: build's body changed, f and g moved down three lines.
NEW = {
    "src/app.py": "def build():\n    return 2\n",
    "src/edited.py": "import os\n\n\ndef f():\n    pass\n\n\ndef g():\n    return 2\n",
    "src/same.py": "def h():\n    pass\n",
}
#: Indexed spans at NEW.
SPANS = {
    "src/app.py::build": (1, 2),
    "src/edited.py::f": (4, 5),
    "src/edited.py::g": (8, 9),
    "src/same.py::h": (1, 2),
}


def _commit(repo, root: Path, files: dict[str, str], message: str) -> str:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    repo.index.add(list(files))
    return repo.index.commit(message).hexsha


def _index(root: Path, head: str | None) -> None:
    async def build() -> None:
        (root / ".repowise").mkdir()
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            await init_db(engine)
            async with get_session(create_session_factory(engine)) as session:
                session.add(Repository(id="r1", name="t", local_path=str(root), url="",
                                       head_commit=head))
                await session.flush()
                for path in sorted({sid.split("::")[0] for sid in SPANS}):
                    session.add(HealthFileMetric(repository_id="r1", file_path=path))
                for sid, (start, end) in SPANS.items():
                    path, name = sid.split("::")
                    session.add(WikiSymbol(
                        repository_id="r1", file_path=path, symbol_id=sid, name=name,
                        qualified_name=name, kind="function", start_line=start, end_line=end,
                    ))
                    session.add(FunctionFact(repository_id="r1", symbol_id=sid,
                                             body_digest=name * 32, lineage_id=name * 16))
                    session.add(GraphNode(repository_id="r1", node_id=sid, node_type="symbol"))
        finally:
            await engine.dispose()

    asyncio.run(build())


@pytest.fixture
def two_commits(tmp_path: Path) -> tuple[Path, str, str]:
    """A checkout at NEW, indexed there, whose history holds OLD; (root, old, new)."""
    import git as gitpython

    repo = gitpython.Repo.init(tmp_path)
    with repo.config_writer() as cw:
        cw.set_value("user", "name", "Alice")
        cw.set_value("user", "email", "alice@example.com")
    old = _commit(repo, tmp_path, OLD, "old")
    new = _commit(repo, tmp_path, NEW, "new")
    repo.close()
    _index(tmp_path, new)
    return tmp_path, old, new


def _speedscope(root: Path, frames: list[tuple[str, str, int]]) -> bytes:
    """A pyinstrument profile with one 2 s sample per (function, file, line)."""
    return json.dumps({
        "$schema": "https://www.speedscope.app/file-format-schema.json",
        "exporter": "pyinstrument@5.1.3",
        "shared": {"frames": [{"name": name, "file": str(root / path), "line": line}
                              for name, path, line in frames]},
        "profiles": [{"type": "sampled", "unit": "seconds",
                      "samples": [[i] for i in range(len(frames))],
                      "weights": [2.0] * len(frames)}],
    }).encode()


def _ingest(root: Path, data: bytes, commit: str, **options) -> dict:
    async def run() -> dict:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo = await session.get(Repository, "r1")
                return await ingest_evidence(
                    session, repo, data, repo_path=root, workload="app",
                    workload_class="entry_point", commit=commit, **options,
                )
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _read(root: Path, model) -> list:
    async def run() -> list:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                return list((await session.execute(select(model))).scalars())
        finally:
            await engine.dispose()

    return asyncio.run(run())


#: The profile at OLD: build (changed since), f at its old line, g (changed), h (same file).
OLD_FRAMES = [
    ("build", "src/app.py", 2),
    ("f", "src/edited.py", 2),
    ("g", "src/edited.py", 6),
    ("h", "src/same.py", 2),
]


def test_an_older_profile_joins_only_functions_unchanged_since(two_commits) -> None:
    root, old, _new = two_commits

    payload = _ingest(root, _speedscope(root, OLD_FRAMES), old)

    assert payload["stored"] is True
    assert payload["commit_checked"] is True
    assert payload["skipped"]["changed_since_profile"] == 2
    costs = _read(root, EvidenceSymbolCost)
    # f's old line 2 joins the f indexed at line 4; build and g changed and stay out.
    assert sorted(c.symbol_id for c in costs) == ["src/edited.py::f", "src/same.py::h"]
    # Their bodies read the same at both commits, so the indexed digest is the measured one.
    assert {c.symbol_id: c.body_digest for c in costs} == {
        "src/edited.py::f": "f" * 32, "src/same.py::h": "h" * 32,
    }
    hot = {h.symbol_id: h.freshness for h in _read(root, SymbolHotness)}
    assert hot == {"src/edited.py::f": "body_unchanged", "src/same.py::h": "body_unchanged"}
    assert "warnings" not in payload


def test_a_newer_profile_against_a_lagging_index_checks_the_same_way(two_commits) -> None:
    root, _old, new = two_commits
    # The checkout moved on past the index: the profile ran HEAD, the index is at `new`.
    import git as gitpython

    repo = gitpython.Repo(root)
    head = _commit(repo, root, {"src/same.py": "def h():\n    return 3\n"}, "newer")
    repo.close()
    frames = [("f", "src/edited.py", 5), ("h", "src/same.py", 2)]

    payload = _ingest(root, _speedscope(root, frames), head)

    assert payload["commit_checked"] is True
    assert payload["skipped"]["changed_since_profile"] == 1
    assert [c.symbol_id for c in _read(root, EvidenceSymbolCost)] == ["src/edited.py::f"]
    assert new != head


def test_a_commit_git_cannot_read_joins_as_before_and_says_it_was_not_checked(
    two_commits,
) -> None:
    root, _old, _new = two_commits
    unknown = "d" * 40
    frames = [("build", "src/app.py", 2), ("h", "src/same.py", 2)]

    payload = _ingest(root, _speedscope(root, frames), unknown)

    assert payload["commit_checked"] is False
    assert [w["code"] for w in payload["warnings"]] == ["profile_commit_unchecked"]
    assert sorted(c.symbol_id for c in _read(root, EvidenceSymbolCost)) == [
        "src/app.py::build", "src/same.py::h",
    ]
    # Unchecked rows carry no digest: they read stale, never as measured now.
    assert {c.body_digest for c in _read(root, EvidenceSymbolCost)} == {None}


def test_a_profile_at_the_indexed_commit_is_unchanged(two_commits) -> None:
    root, _old, new = two_commits
    frames = [("build", "src/app.py", 2), ("f", "src/edited.py", 5)]

    payload = _ingest(root, _speedscope(root, frames), new)

    assert "commit_checked" not in payload and "warnings" not in payload
    assert sorted(c.symbol_id for c in _read(root, EvidenceSymbolCost)) == [
        "src/app.py::build", "src/edited.py::f",
    ]


def test_an_older_profile_reads_decorator_lines_as_they_were(two_commits) -> None:
    root, _old, _new = two_commits
    import git as gitpython

    # At `older`, h carried a decorator on line 1; at the index it does not.
    repo = gitpython.Repo(root)
    repo.git.checkout("-q", "-b", "side", "HEAD~1")
    older = _commit(repo, root, {"src/same.py": "@cache\ndef h():\n    pass\n"}, "decorated")
    repo.git.checkout("-q", "-")
    repo.close()

    payload = _ingest(root, _speedscope(root, [("h", "src/same.py", 1)]), older)

    # same.py differs between the commits: h's body (lines 2-3 then) is the indexed one.
    assert payload["commit_checked"] is True
    assert [c.symbol_id for c in _read(root, EvidenceSymbolCost)] == ["src/same.py::h"]
    (run,) = _read(root, EvidenceRun)
    assert run.commit_sha == older


KT = "src/main/kotlin/com/acme/Engine.kt"
KT_OLD = """package com.acme

class Engine {
    fun visit(node: String, rule: String) {
        check(node, rule)
    }

    fun check(node: String, rule: String) = node.length + rule.length
}
"""
#: check lost a parameter since; visit moved down one line, unchanged.
KT_NEW = """package com.acme

// Engine.
class Engine {
    fun visit(node: String, rule: String) {
        check(node, rule)
    }

    fun check(node: Int) = node + 1
}
"""


def test_a_stale_kotlin_frame_never_joins_the_overload_that_replaced_it(tmp_path: Path) -> None:
    import git as gitpython

    from repowise.core.ingestion.parser import ASTParser
    from tests.unit.ingestion.parser._helpers import _make_file_info

    repo = gitpython.Repo.init(tmp_path)
    with repo.config_writer() as cw:
        cw.set_value("user", "name", "Alice")
        cw.set_value("user", "email", "alice@example.com")
    old = _commit(repo, tmp_path, {KT: KT_OLD}, "old")
    new = _commit(repo, tmp_path, {KT: KT_NEW}, "new")
    repo.close()
    parsed = ASTParser().parse_file(_make_file_info(KT, "kotlin"), KT_NEW.encode())

    async def build() -> None:
        (tmp_path / ".repowise").mkdir()
        engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / '.repowise' / 'wiki.db'}")
        try:
            await init_db(engine)
            async with get_session(create_session_factory(engine)) as session:
                session.add(Repository(id="r1", name="t", local_path=str(tmp_path), url="",
                                       head_commit=new))
                await session.flush()
                session.add(HealthFileMetric(repository_id="r1", file_path=KT))
                session.add_all(
                    WikiSymbol(repository_id="r1", file_path=KT, symbol_id=s.id, name=s.name,
                               qualified_name=s.qualified_name, kind=s.kind,
                               start_line=s.start_line, end_line=s.end_line)
                    for s in parsed.symbols
                )
        finally:
            await engine.dispose()

    asyncio.run(build())
    # Line-less JVM frames, as a collapsed export writes them: joined by name and parameters.
    collapsed = (
        b"com/acme/Engine.visit(Ljava/lang/String;Ljava/lang/String;)V 3\n"
        b"com/acme/Engine.visit(Ljava/lang/String;Ljava/lang/String;)V;"
        b"com/acme/Engine.check(Ljava/lang/String;Ljava/lang/String;)I 5\n"
    )

    async def run() -> dict:
        engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo_row = await session.get(Repository, "r1")
                return await ingest_evidence(
                    session, repo_row, collapsed, repo_path=tmp_path, workload="lint",
                    workload_class="entry_point", commit=old, value_kind="cpu",
                    allow_partial=True,
                )
        finally:
            await engine.dispose()

    payload = asyncio.run(run())

    assert payload["skipped"]["changed_since_profile"] == 1
    assert [c.symbol_id.split("::", 1)[1] for c in _read(tmp_path, EvidenceSymbolCost)] == [
        "Engine::visit"
    ]


def test_a_function_whose_only_edit_is_a_comment_still_joins(two_commits) -> None:
    root, _old, _new = two_commits
    import git as gitpython

    repo = gitpython.Repo(root)
    repo.git.checkout("-q", "-b", "commented", "HEAD~1")
    profiled = _commit(repo, root, {"src/same.py": "def h():\n    pass  # cheap\n"}, "comment")
    repo.git.checkout("-q", "-")
    repo.close()

    payload = _ingest(root, _speedscope(root, [("h", "src/same.py", 2)]), profiled)

    assert payload["commit_checked"] is True
    assert [c.symbol_id for c in _read(root, EvidenceSymbolCost)] == ["src/same.py::h"]


def test_the_indexed_commit_behind_head_reads_its_lines_from_git(two_commits) -> None:
    from repowise.core.evidence.add import _code_state

    root, old, new = two_commits
    at_head, _dirty = _code_state(root, new, new, None)
    assert (at_head.ran_at, at_head.checked, at_head.reason) == (None, None, None)
    import git as gitpython

    repo = gitpython.Repo(root)
    _commit(repo, root, {"src/same.py": "def h():\n    return 3\n"}, "later")
    repo.close()
    behind, _dirty = _code_state(root, new, new, None)
    assert (behind.changed, behind.ran_at, behind.checked) == (None, new, None)
    # A profile of `old` against the index at `new`: both are read from git.
    other, _dirty = _code_state(root, old, new, None)
    assert (other.base, other.ran_at, other.checked) == (new, old, True)
    assert other.changed == {"src/app.py", "src/edited.py"}


def test_git_that_times_out_leaves_the_run_unchecked(two_commits, monkeypatch) -> None:
    import subprocess

    from repowise.core.analysis import git_cli
    from repowise.core.evidence.add import _code_state

    root, old, new = two_commits
    real = git_cli.run_git

    def slow(args, *a, **kw):
        if args[0] == "diff" and "--no-renames" in args and old in args:
            raise subprocess.TimeoutExpired(args, 1)
        return real(args, *a, **kw)

    monkeypatch.setattr(git_cli, "run_git", slow)
    state, _dirty = _code_state(root, old, new, None)
    assert (state.changed, state.checked) == (None, False)


def test_a_v1_profile_of_another_commit_leaves_out_files_that_changed(two_commits) -> None:
    root, old, _new = two_commits
    doc = {
        "format": "repowise-evidence-v1", "kind": "profile", "value_kind": "wall",
        "unit": "samples", "total": 10, "explained": 10, "repo_self": 10, "waits": 0,
        "libraries": 0, "tool": {"name": "custom", "version": "1"},
        "symbols": [
            {"path": "src/app.py", "function": "build", "line": 1, "self": 5, "total": 5},
            {"path": "src/same.py", "function": "h", "line": 1, "self": 5, "total": 5},
        ],
    }

    payload = _ingest(root, json.dumps(doc).encode(), old)

    assert payload["skipped"] == {"changed_since_profile": 1}
    assert [c.symbol_id for c in _read(root, EvidenceSymbolCost)] == ["src/same.py::h"]


def test_a_clean_profile_at_head_is_checked_against_head_not_the_disk(two_commits) -> None:
    root, _old, _new = two_commits
    import git as gitpython

    repo = gitpython.Repo(root)
    head = _commit(repo, root, {"src/app.py": "def build():\n    return 9\n"}, "later")
    repo.close()
    # Profiled clean at HEAD, then app.py put back to the indexed text on disk.
    (root / "src" / "app.py").write_text(NEW["src/app.py"])
    frames = [("build", "src/app.py", 2), ("h", "src/same.py", 2)]

    payload = _ingest(root, _speedscope(root, frames), head, dirty=False)

    assert payload["skipped"]["changed_since_profile"] == 1
    assert [c.symbol_id for c in _read(root, EvidenceSymbolCost)] == ["src/same.py::h"]


def test_benchmark_results_of_another_commit_link_as_before(two_commits) -> None:
    root, old, _new = two_commits
    doc = {
        "format": "repowise-evidence-v1", "kind": "benchmark", "benchmarks": [
            {"name": "BenchmarkBuild", "path": "src/app.py", "function": "build", "median": 1.5},
        ],
    }

    payload = _ingest(root, json.dumps(doc).encode(), old)

    assert "commit_checked" not in payload
    assert payload["unlinked"] == {}
