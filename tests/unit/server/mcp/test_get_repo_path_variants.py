"""_get_repo finds a repository by any spelling of its path, not only the stored one."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from repowise.core.persistence.crud import repository as crud_repository
from repowise.core.persistence.database import (
    create_engine,
    create_session_factory,
    get_session,
    init_db,
    resolve_db_url,
)
from repowise.core.persistence.models import Repository
from repowise.server.mcp_server import _helpers, _state
from repowise.server.mcp_server._helpers import _get_repo


@pytest.fixture
async def repository(session, populated_db) -> Repository:
    return await session.get(Repository, populated_db)


async def test_finds_by_stored_path(session, repository):
    assert (await _get_repo(session, repository.local_path)).id == repository.id


async def test_finds_by_trailing_separator(session, repository):
    path = repository.local_path + ("\\" if sys.platform == "win32" else "/")
    assert (await _get_repo(session, path)).id == repository.id


async def test_finds_by_forward_slashes(session, repository):
    path = Path(repository.local_path).as_posix()
    assert (await _get_repo(session, path)).id == repository.id


async def test_finds_by_dotdot_segment(session, repository):
    path = str(Path(repository.local_path) / "sub" / "..")
    assert (await _get_repo(session, path)).id == repository.id


@pytest.mark.skipif(sys.platform != "win32", reason="case-insensitive paths")
async def test_finds_by_lowercase_path(session, repository):
    assert (await _get_repo(session, repository.local_path.lower())).id == repository.id


async def test_finds_by_id_and_name(session, repository):
    assert (await _get_repo(session, repository.id)).id == repository.id
    assert (await _get_repo(session, repository.name)).id == repository.id


async def _second_row(session, tmp_path) -> Repository:
    other = Repository(
        name="copy", local_path=str(tmp_path / "copy"), url="", default_branch="main"
    )
    session.add(other)
    await session.flush()
    return other


async def test_no_argument_serves_the_served_directory_row(
    session, repository, tmp_path, monkeypatch
):
    other = await _second_row(session, tmp_path)
    monkeypatch.setattr(_state, "_repo_path", other.local_path)
    assert (await _get_repo(session)).id == other.id
    monkeypatch.setattr(_state, "_repo_path", repository.local_path)
    assert (await _get_repo(session)).id == repository.id


async def test_no_argument_warns_when_no_row_matches_the_served_directory(
    session, repository, tmp_path, monkeypatch, caplog
):
    await _second_row(session, tmp_path)
    monkeypatch.setattr(_state, "_repo_path", str(tmp_path / "elsewhere"))
    with caplog.at_level("WARNING"):
        await _get_repo(session)
    assert "several repositories" in caplog.text


async def test_unknown_absolute_path_still_raises(session, repository, tmp_path):
    unknown = str(tmp_path / "elsewhere")
    with pytest.raises(LookupError, match="Repository not found"):
        await _get_repo(session, unknown)


@pytest.mark.parametrize("dot", [".", "./"])
async def test_dot_names_the_served_repo(session, repository, tmp_path, monkeypatch, dot):
    other = await _second_row(session, tmp_path)
    monkeypatch.setattr(_state, "_repo_path", other.local_path)
    assert (await _get_repo(session, dot)).id == other.id


async def test_unknown_relative_name_still_raises(session, repository):
    with pytest.raises(LookupError, match="Repository not found"):
        await _get_repo(session, "elsewhere")


async def _store_at(root: Path, *rows: str):
    """A store file inside *root* holding one row per path, as (engine, sessions)."""
    engine = create_engine(resolve_db_url(root))
    await init_db(engine)
    factory = create_session_factory(engine)
    async with get_session(factory) as session:
        for path in rows:
            session.add(Repository(name="r", local_path=path, url="", default_branch="main"))
    return engine, factory


@pytest.mark.parametrize(
    ("stored", "lookups"),
    [
        (["sub/.."], 1),  # another spelling of it goes through the lookup, which rewrites it
        (["."], 0),  # its own checkout: the workspace root's path is never looked up
        (["moved-from"], 1),  # a row naming another directory still goes through the lookup
        ([".", "copy"], 1),  # a split store is told apart by path
    ],
)
async def test_a_members_only_row_needs_no_lookup_by_path(tmp_path, monkeypatch, stored, lookups):
    root = tmp_path.resolve() / "member"
    (root / ".repowise").mkdir(parents=True)
    spelled = {".": str(root), "sub/..": f"{root}/sub/.."}
    paths = [spelled.get(p) or str(root.parent / p) for p in stored]
    engine, factory = await _store_at(root, *paths)
    asked: list[str] = []

    async def by_path(session, path):
        asked.append(path)
        return await crud_repository.get_repository_by_path(session, path)

    monkeypatch.setattr(_helpers, "get_repository_by_path", by_path)
    monkeypatch.setattr(_state, "_repo_path", str(root.parent))
    try:
        async with get_session(factory) as session:
            assert (await _get_repo(session)).local_path == paths[0]
        assert len(asked) == lookups
    finally:
        await engine.dispose()
