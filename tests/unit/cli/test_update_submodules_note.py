"""The index records the submodules it skipped, and an update keeps it current.

A full index writes ``.gitmodules``'s entries onto the repository row; a repo
that drops its ``.gitmodules`` ends the next ``repowise update`` with the key
cleared, so no tool names a submodule that is gone.
"""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

_GITMODULES = (
    '[submodule "libfoo"]\n'
    "\tpath = vendor/libfoo\n"
    "\turl = https://example.com/org/libfoo.git\n"
    '[submodule "bar"]\n'
    "\tpath = third_party/bar\n"
    "\turl = https://example.com/org/bar.git\n"
)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=str(repo), capture_output=True, text=True, check=True
    ).stdout.strip()


def _repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@t.com")
    _git(repo, "config", "user.name", "T")
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pkg" / "app.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    (repo / ".gitmodules").write_text(_GITMODULES, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "c0")
    return repo, _git(repo, "rev-parse", "HEAD")


async def _stored(repo: Path) -> list[dict[str, str]]:
    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import get_repository_by_path, unindexed_submodules

    engine = create_engine(get_db_url_for_repo(repo))
    try:
        async with get_session(create_session_factory(engine)) as session:
            return unindexed_submodules(await get_repository_by_path(session, str(repo)))
    finally:
        await engine.dispose()


async def _clear(repo: Path) -> None:
    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import get_repository_by_path, record_unindexed_submodules

    engine = create_engine(get_db_url_for_repo(repo))
    try:
        async with get_session(create_session_factory(engine)) as session:
            record_unindexed_submodules(await get_repository_by_path(session, str(repo)), [])
    finally:
        await engine.dispose()


def _indexed(tmp_path: Path, monkeypatch) -> Path:
    from repowise.cli.helpers import save_state
    from repowise.core.pipeline.full_index import index_repo_full

    monkeypatch.setenv("REPOWISE_SKIP_EDITOR_SETUP", "1")
    repo, c0 = _repo(tmp_path)
    asyncio.run(index_repo_full(repo))
    save_state(repo, {"last_sync_commit": c0, "last_docs_commit": c0, "docs_mode": "none"})
    return repo


def _update(repo: Path, message: str, *, drop_gitmodules: bool = False) -> None:
    from click.testing import CliRunner

    from repowise.cli.main import cli

    if drop_gitmodules:
        _git(repo, "rm", "-q", ".gitmodules")
    (repo / "pkg" / "app.py").write_text("def run():\n    return 2\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", message)
    result = CliRunner().invoke(cli, ["update", str(repo), "--no-workspace"])
    assert result.exit_code == 0, result.output


def test_a_full_index_and_an_update_record_the_skipped_submodules(
    tmp_path: Path, monkeypatch
) -> None:
    repo = _indexed(tmp_path, monkeypatch)
    assert asyncio.run(_stored(repo)) == [
        {"path": "third_party/bar", "url": "https://example.com/org/bar.git"},
        {"path": "vendor/libfoo", "url": "https://example.com/org/libfoo.git"},
    ]
    # An ordinary update (one source edit) writes the list too.
    asyncio.run(_clear(repo))
    _update(repo, "c1: edit")
    assert len(asyncio.run(_stored(repo))) == 2


def test_an_update_after_gitmodules_is_dropped_clears_the_list(tmp_path: Path, monkeypatch) -> None:
    repo = _indexed(tmp_path, monkeypatch)
    _update(repo, "c1: drop submodules", drop_gitmodules=True)
    assert asyncio.run(_stored(repo)) == []
