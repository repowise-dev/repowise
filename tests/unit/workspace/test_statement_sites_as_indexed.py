"""Sites read for evidence after the checkout moved on from the index.

The stored symbols hold the lines of the last index, so a site is read from the
text that index saw, and names no function when that text cannot be had.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

import pytest
from sqlalchemy import select

from repowise.core.persistence.crud import list_statement_sites, stored_sites_fingerprint
from repowise.core.persistence.database import (
    create_engine,
    create_session_factory,
    get_session,
)
from repowise.core.persistence.models import EvidenceRun, Repository
from repowise.core.workspace.statement_sites import ensure_statement_sites
from repowise.core.workspace.update import get_head_commit, update_single_repo_index
from repowise.core.workspace.update.workspace_pass import _write_repo_state
from tests.unit.workspace.test_update_graph_patch_relocated import _commit, _git

_DB = (
    "def load_events(client):\n"
    "    rows = client.table('events').select('id').execute()\n"
    "    return rows\n"
    "\n\n"
    "def other_job(client):\n"
    + "".join(f"    step_{i} = {i}\n" for i in range(12))
    + "    return 1\n"
)
_SHIFTED = "".join(f"# note {i}\n" for i in range(7)) + _DB


def _update(repo: Path, *, full: bool = False) -> None:
    result = asyncio.run(update_single_repo_index(repo))
    assert result.error is None and result.updated
    _write_repo_state(repo, "repo", get_head_commit(repo) or "", full, result)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "svc"
    root.mkdir()
    _git(root, "init")
    _git(root, "config", "user.email", "t@t.com")
    _git(root, "config", "user.name", "T")
    _git(root, "config", "core.autocrlf", "false")
    (root / ".gitignore").write_text(".repowise/\n")
    (root / "db.py").write_text(_DB, newline="\n")
    _commit(root, "initial")
    return root


def _read(repo: Path, *, evidence: bool = False) -> tuple[list[tuple[int, str | None]], bool]:
    """The (line, function) of each site a first evidence file finds, and whether
    the read counts as up to date."""

    async def run() -> tuple[list[tuple[int, str | None]], bool]:
        engine = create_engine(f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo_id = (await session.execute(select(Repository.id))).scalar_one()
                await ensure_statement_sites(session, repo_id, repo)
                if evidence:
                    session.add(
                        EvidenceRun(
                            repository_id=repo_id,
                            run_key="k",
                            kind="statement_stats",
                            format="f",
                            source="cli",
                            workload_name="w",
                            workload_class="production",
                        )
                    )
                sites = await list_statement_sites(session, repo_id)
                current = await stored_sites_fingerprint(session, repo_id) is not None
                return [(s.line, s.symbol_id) for s in sites], current
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _uncommitted(repo: Path) -> None:
    (repo / "db.py").write_text(_SHIFTED, newline="\n")


def _committed(repo: Path) -> None:
    _uncommitted(repo)
    _commit(repo, "notes")


def _deleted(repo: Path) -> None:
    (repo / "db.py").unlink()


def _crlf(repo: Path) -> None:
    (repo / "db.py").write_text(_DB, newline="\r\n")


@pytest.mark.parametrize("edit", [_uncommitted, _committed, _deleted, _crlf])
def test_a_file_that_moved_on_is_read_as_indexed(repo: Path, edit: Callable[[Path], None]) -> None:
    _update(repo, full=True)
    edit(repo)
    assert _read(repo) == ([(2, "db.py::load_events")], True)


def test_an_index_of_uncommitted_text_reads_that_text(repo: Path) -> None:
    _uncommitted(repo)
    _update(repo, full=True)
    assert _read(repo) == ([(9, "db.py::load_events")], True)


def test_a_file_whose_indexed_text_is_gone_names_no_function_until_the_next_update(
    repo: Path,
) -> None:
    _uncommitted(repo)
    _update(repo, full=True)
    (repo / "db.py").write_text("# one more\n" + _SHIFTED, newline="\n")

    assert _read(repo, evidence=True) == ([(10, None)], False)

    _commit(repo, "notes")
    _update(repo)
    assert _read(repo) == ([(10, "db.py::load_events")], True)


def test_without_a_record_of_the_indexed_files_no_function_is_named(repo: Path) -> None:
    _update(repo, full=True)
    (repo / ".repowise" / "resolved_imports.pkl").unlink()
    assert _read(repo) == ([(2, None)], False)


def test_a_run_without_graph_patching_reads_the_sites_as_it_indexes(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REPOWISE_INCREMENTAL_GRAPH", "0")
    _update(repo, full=True)
    _uncommitted(repo)
    assert _read(repo) == ([(2, "db.py::load_events")], True)
