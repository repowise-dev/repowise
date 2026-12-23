"""A run that cannot list a folder stops, and the stored index stays as it was."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import subprocess
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from repowise.cli.main import cli
from repowise.core.update_lock import release_own_update_lock

_HEADLESS = ("--index-only", "--no-hook", "--no-codex", "--no-workspace", "--force", "-y")
_TABLES = (
    "graph_nodes",
    "graph_edges",
    "wiki_symbols",
    "wiki_pages",
    "health_file_metrics",
    "health_findings",
    "dead_code_findings",
    "repositories",
)


def _git(repo: Path, *args: str) -> str:
    identity = ("-c", "user.name=t", "-c", "user.email=t@e.x")
    done = subprocess.run(
        ["git", *identity, *args], cwd=repo, check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def _run(command: str, repo: Path, *args: str):
    try:
        return CliRunner().invoke(cli, [command, str(repo), *args])
    finally:
        # A command frees its lock when its process ends; here one process runs several.
        release_own_update_lock(repo)


def _state(repo: Path) -> dict:
    return json.loads((repo / ".repowise" / "state.json").read_text(encoding="utf-8"))


def _stored(repo: Path) -> dict[str, list]:
    """Every row of the tables a missing file is pruned from, and the checkpoint."""
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        rows = {t: sorted(conn.execute(f"SELECT * FROM {t}").fetchall(), key=repr) for t in _TABLES}
    return {**rows, "last_sync_commit": _state(repo)["last_sync_commit"]}


def _files(repo: Path) -> set[str]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        found = conn.execute("SELECT node_id FROM graph_nodes WHERE node_type = 'file'")
        return {row[0] for row in found}


def _assert_stopped(result) -> None:
    """Exit 1 with the message alone: click ended the command, no exception escaped it."""
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "Cannot list the folder 'billing'" in " ".join(result.output.split())
    assert "Traceback" not in result.output


@pytest.fixture
def plain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("REPOWISE_DB_URL", "REPOWISE_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("REPOWISE_SKIP_EDITOR_SETUP", "1")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    root = tmp_path / "repo"
    (root / "billing").mkdir(parents=True)
    (root / "billing" / "settle.py").write_text(
        "def settle_invoice():\n    return 1\n", encoding="utf-8"
    )
    (root / "app.py").write_text(
        "from billing.settle import settle_invoice\n\nsettle_invoice()\n", encoding="utf-8"
    )
    return root


@pytest.fixture
def repo(plain: Path) -> Path:
    _git(plain, "init", "-q", "-b", "main")
    _git(plain, "add", "-A")
    _git(plain, "commit", "-qm", "init")
    return plain


@pytest.fixture
def indexed(repo: Path) -> Path:
    done = _run("init", repo, *_HEADLESS)
    assert done.exit_code == 0, done.output
    assert "billing/settle.py" in _files(repo)
    return repo


def test_init_and_update_stop_and_a_later_update_catches_up(
    indexed: Path, deny_listing: Callable
) -> None:
    before = _stored(indexed)
    (indexed / "app.py").write_text("def start():\n    return 2\n", encoding="utf-8")
    (indexed / "billing" / "refund.py").write_text("def refund():\n    pass\n", encoding="utf-8")
    _git(indexed, "add", "app.py", "billing")
    _git(indexed, "commit", "-qm", "change")
    deny_listing(indexed / "billing")

    _assert_stopped(_run("init", indexed, *_HEADLESS))
    assert _stored(indexed) == before
    _assert_stopped(_run("update", indexed, "--index-only"))
    assert _stored(indexed) == before

    deny_listing(indexed / "billing", None)
    done = _run("update", indexed, "--index-only")

    assert done.exit_code == 0, done.output
    assert {"app.py", "billing/settle.py", "billing/refund.py"} <= _files(indexed), done.output
    assert _state(indexed)["last_sync_commit"] == _git(indexed, "rev-parse", "HEAD")


def test_a_first_init_stops_and_the_next_one_is_complete(
    repo: Path, deny_listing: Callable
) -> None:
    deny_listing(repo / "billing")
    _assert_stopped(_run("init", repo, *_HEADLESS))

    deny_listing(repo / "billing", None)
    done = _run("init", repo, *_HEADLESS)
    assert done.exit_code == 0, done.output
    assert "billing/settle.py" in _files(repo)


def test_a_live_analysis_stops(indexed: Path, deny_listing: Callable) -> None:
    before = _stored(indexed)
    deny_listing(indexed / "billing")
    _assert_stopped(_run("dead-code", indexed, "--min-confidence", "0.0"))
    _assert_stopped(_run("health", indexed, "--recompute"))
    assert _stored(indexed) == before


def test_status_and_update_stop_without_git(plain: Path, deny_listing: Callable) -> None:
    done = _run("init", plain, *_HEADLESS)
    assert done.exit_code == 0, done.output
    before = _stored(plain)
    deny_listing(plain / "billing")

    _assert_stopped(_run("status", plain))
    _assert_stopped(_run("update", plain, "--index-only"))
    assert _stored(plain) == before


def _index_job(repo: Path) -> tuple[str, str | None]:
    """Run one server ``index_only`` job on *repo*'s own store: ``(status, error)``."""
    from repowise.core.persistence import create_engine, create_session_factory, crud
    from repowise.core.persistence.database import resolve_db_url
    from repowise.server.job_executor import execute_job

    async def run() -> tuple[str, str | None]:
        engine = create_engine(resolve_db_url(repo))
        sessions = create_session_factory(engine)
        try:
            async with sessions() as session:
                row = await crud.get_repository_by_path(session, str(repo))
                job = await crud.upsert_generation_job(
                    session, repository_id=row.id, config={"mode": "index_only"}
                )
                await session.commit()
                job_id = job.id
            app_state = SimpleNamespace(session_factory=sessions, fts=None, vector_store=None)
            await execute_job(job_id, app_state)
            async with sessions() as session:
                job = await crud.get_generation_job(session, job_id)
                return job.status, job.error_message
        finally:
            await engine.dispose()

    return asyncio.run(run())


def test_a_server_job_fails_with_the_message_and_a_retry_completes(
    indexed: Path, deny_listing: Callable
) -> None:
    before = _stored(indexed)
    (indexed / "app.py").write_text("def start():\n    return 2\n", encoding="utf-8")
    _git(indexed, "commit", "-qam", "change")
    deny_listing(indexed / "billing")

    status, error = _index_job(indexed)

    assert status == "failed"
    assert error is not None
    assert "Cannot list the folder 'billing'" in error
    assert _stored(indexed) == before

    deny_listing(indexed / "billing", None)
    assert _index_job(indexed) == ("completed", None)
    assert "billing/settle.py" in _files(indexed)
    assert _state(indexed)["last_sync_commit"] == _git(indexed, "rev-parse", "HEAD")
