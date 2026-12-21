"""What a change did to the code's shape: files, dependencies, links and public API."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from repowise.core.changes import structure as st
from repowise.core.changes.evidence import EvidenceInputs, _structure, item_line, line_text


def _git(root: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Ann",
        "GIT_AUTHOR_EMAIL": "ann@example.com",
        "GIT_COMMITTER_NAME": "Ann",
        "GIT_COMMITTER_EMAIL": "ann@example.com",
    }
    return subprocess.run(
        ["git", *args], cwd=root, env=env, check=True, capture_output=True, text=True
    ).stdout.strip()


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


_PYPROJECT = '[project]\nname = "demo"\nversion = "1"\ndependencies = [{deps}]\n'


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str]:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "commit.gpgsign", "false")
    _write(
        root,
        {
            "pyproject.toml": _PYPROJECT.format(deps='"requests>=2"'),
            "src/lib/api.py": (
                "def public(a):\n    return a\n\n\n"
                "def gone():\n    return 1\n\n\n"
                "def _private():\n    return 2\n"
            ),
            "src/lib/old_name.py": "def moved_file():\n    return 3\n",
            "src/lib/util.py": "def shared():\n    return 5\n\n\ndef stays():\n    return 6\n",
            "tests/test_api.py": "def helper():\n    return 4\n",
            "examples/demo/requirements.txt": "flask\n",
        },
    )
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "chore: seed")
    _write(
        root,
        {
            "pyproject.toml": _PYPROJECT.format(deps='"requests>=2", "httpx"'),
            "src/lib/api.py": (
                "def public(a, b):\n    return a + b\n\n\ndef shared():\n    return 5\n"
            ),
            "src/lib/util.py": "def stays():\n    return 6\n",
            "examples/demo/requirements.txt": "flask\ndjango\n",
            "src/web/new.py": "from src.lib.api import public\n",
            "tests/test_api.py": "X = 1\n",
        },
    )
    _git(root, "mv", "src/lib/old_name.py", "src/lib/new_name.py")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "feat: reshape")
    return root, _git(root, "rev-parse", "HEAD")


@pytest.mark.asyncio
async def test_without_an_index_files_and_dependencies_are_read_from_git(repo):
    from repowise.core.changes.collect import evidence_for_revspec

    root, head = repo
    item = (await evidence_for_revspec(None, "", root, head)).item("structure")
    files = {(r["status"], r["path"], r.get("from")) for r in item.details if r["kind"] == "file"}
    assert files == {
        ("added", "src/web/new.py", None),
        ("renamed", "src/lib/new_name.py", "src/lib/old_name.py"),
    }
    deps = [r for r in item.details if r["kind"] == "dependency"]
    assert [(r["change"], r["name"], r["ecosystem"]) for r in deps] == [("added", "httpx", "pypi")]
    # An example's manifest declares nothing the product depends on.
    assert item.value["manifests"] == ["pyproject.toml"]
    # The index facts say why they are missing rather than reading as none.
    assert item.value["links"] is None and item.value["api"] is None
    notes = {r["fact"]: r["reason"] for r in item.details if r["kind"] == "note"}
    assert notes["api"] == notes["links"] == "the repository has no index"


@pytest.mark.asyncio
async def test_public_api_changes_count_only_in_production_code(tmp_path, repo):
    from repowise.core.changes.collect import evidence_for_revspec
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.database import get_session

    root, head = repo
    engine = create_engine(f"sqlite+aiosqlite:///{(tmp_path / 'wiki.db').as_posix()}")
    await init_db(engine)
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo_row = await upsert_repository(session, name="repo", local_path=str(root))
            evidence = await evidence_for_revspec(session, repo_row.id, root, head)
    finally:
        await engine.dispose()
    item = evidence.item("structure")
    api = {(r["symbol"], r["change"]) for r in item.details if r["kind"] == "api"}
    # The private function and the test helper are gone too, but neither is API,
    # and `shared` moved to another of the change's files.
    assert api == {("public", "signature"), ("gone", "removed")}
    assert item.status == "attention" and item.value["api"] == 2
    # The contract lane now compares signatures for the checklist too.
    assert evidence.item("contracts").value["breaking_symbols"] == 0


def test_the_line_counts_every_fact_and_reads_plainly():
    facts = st.StructureFacts(
        files=[
            {"kind": "file", "status": "added", "path": "a.py"},
            {"kind": "file", "status": "removed", "path": "b.py"},
        ],
        dependencies=[{"kind": "dependency", "change": "added", "name": "httpx"}],
        links=[{"kind": "link", "from": "a.py", "to": "c.py"}],
        api=[],
    )
    item = _structure(EvidenceInputs(structure=facts)).to_dict()
    line = item_line(item)
    assert line["params"]["files"] == 2 and line["params"]["deps"] == 1
    assert line_text(line) == (
        "Files: 1 added, 1 removed; 1 new dependency; 1 new link between components"
    )
    assert item["status"] == "ok"


def test_a_fact_that_could_not_be_read_says_nothing_in_the_line():
    facts = st.StructureFacts(dependencies=None, dependencies_reason="could not be read")
    item = _structure(EvidenceInputs(structure=facts)).to_dict()
    assert line_text(item_line(item)) == "No file added, removed or renamed"
    assert {"kind": "note", "fact": "dependencies", "reason": "could not be read"} in item["details"]


@pytest.mark.asyncio
async def test_links_cross_components_through_added_files_only(monkeypatch):
    edges = [
        ("web/new.py", "lib/api.py"),  # added file imports another component
        ("web/old.py", "web/new.py"),  # same component
        ("lib/untouched.py", "web/new.py"),  # importer outside the change: a later wiring
        ("lib/edited.py", "web/new.py"),  # importer edited in the change
    ]

    async def _edges(session, repo_id, paths):
        return edges

    async def _owner(session, repo_id, root, paths):
        return {p: p.split("/")[0] for p in paths}

    monkeypatch.setattr(st, "_component_of", _owner)
    monkeypatch.setattr("repowise.core.persistence.crud.get_import_edges_touching", _edges)
    rows = await st.link_rows(
        None, "r", Path("."), ["web/new.py"], ["web/new.py", "lib/edited.py"]
    )
    assert [(r["from"], r["to"]) for r in rows] == [
        ("lib/edited.py", "web/new.py"),
        ("web/new.py", "lib/api.py"),
    ]
    assert rows[0]["from_component"] == "lib" and rows[0]["to_component"] == "web"


def test_a_list_cut_short_says_so():
    files = [{"kind": "file", "status": "added", "path": f"f{i}.py"} for i in range(st.MAX_ROWS + 3)]
    facts = st.StructureFacts(files=files, dependencies=[], links=[], api=None, api_reason="too many")
    item = _structure(EvidenceInputs(structure=facts)).to_dict()
    assert item["value"]["files"]["added"] == st.MAX_ROWS + 3
    assert sum(r["kind"] == "file" for r in item["details"]) == st.MAX_ROWS
    notes = [(r["fact"], r["reason"]) for r in item["details"] if r["kind"] == "note"]
    assert notes == [("api", "too many"), ("files", f"listing the first {st.MAX_ROWS} of {st.MAX_ROWS + 3}")]


def _pf(path: str, *symbols: tuple[str, str]):
    from types import SimpleNamespace

    def sym(sid: str, kind: str):
        name = sid.rsplit("::", 1)[-1]
        parent = sid.split("::")[-2] if sid.count("::") > 1 else None
        return SimpleNamespace(
            id=sid, name=name, kind=kind, visibility="public", parent_name=parent,
            signature=f"def {name}()", start_line=1, end_line=2,
        )

    return SimpleNamespace(
        file_info=SimpleNamespace(path=path), symbols=[sym(f"{path}::{s}", k) for s, k in symbols]
    )


def test_a_move_pairs_on_the_qualified_name_not_the_bare_one():
    base = [
        _pf("a.py", ("Client", "class"), ("Client::connect", "method"), ("helper", "function")),
        _pf("b.py", ("Server", "class"), ("Server::connect", "method")),
    ]
    head = [
        _pf("a.py", ("Client", "class")),
        _pf("b.py", ("Server", "class"), ("Server::connect", "method")),
        _pf("c.py", ("helper", "function")),
    ]
    inputs = st.ApiInputs({"links": []}, base, head, st.public_ids(base), ("a.py", "b.py", "c.py"))
    rows = st.api_rows(st.api_impact(inputs), inputs)
    # `helper` moved to c.py; `Server::connect` surviving does not hide `Client::connect`.
    assert [(r["symbol_id"], r["change"], r["callers"]) for r in rows] == [
        ("a.py::Client::connect", "removed", None)
    ]


def test_a_dependency_another_manifest_already_declares_is_still_new_where_added():
    from types import SimpleNamespace

    base = {"a/requirements.txt": b"requests\n", "b/requirements.txt": b"flask\n"}
    head = {"a/requirements.txt": b"requests\n", "b/requirements.txt": b"flask\nrequests\n"}

    class _Source:
        def read(self, sha, paths):
            side = base if sha == "base" else head
            return {p: side[p] for p in paths if p in side}

    entries = [SimpleNamespace(base_path=p, head_path=p, path=p) for p in sorted(base)]
    rows = st.dependency_rows(_Source(), "base", "head", entries)
    assert [(r["change"], r["name"], r["manifest"]) for r in rows] == [
        ("added", "requests", "b/requirements.txt")
    ]


def test_a_file_compared_on_neither_side_leaves_the_api_partly_known():
    facts = st.StructureFacts(
        dependencies=[], links=[], api=[], api_reason="1 production file(s) could not be parsed"
    )
    item = _structure(EvidenceInputs(structure=facts)).to_dict()
    assert item["status"] == "unknown"
    assert {"kind": "note", "fact": "api", "reason": "1 production file(s) could not be parsed"} in item["details"]
