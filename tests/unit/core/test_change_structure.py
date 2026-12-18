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
            "tests/test_api.py": "def helper():\n    return 4\n",
        },
    )
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "chore: seed")
    _write(
        root,
        {
            "pyproject.toml": _PYPROJECT.format(deps='"requests>=2", "httpx"'),
            "src/lib/api.py": "def public(a, b):\n    return a + b\n",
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
    # The private function and the test helper are gone too, but neither is API.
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
