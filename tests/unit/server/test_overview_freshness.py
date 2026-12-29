"""The repo Overview says whether its index holds the checkout's HEAD.

Three answers, as the dashboard's repo rows give them: current, behind, and
``None`` when either commit cannot be read, so "could not tell" never reads
as current.
"""

from __future__ import annotations

from pathlib import Path

from httpx import AsyncClient

from repowise.core.persistence import crud
from repowise.core.persistence.database import get_session
from tests.unit.server.conftest import create_test_repo

INDEXED = "a" * 40
MOVED = "b" * 40


async def _overview_repo(client: AsyncClient, app, head_file: str | None) -> dict:
    created = await create_test_repo(client)
    if head_file is not None:
        # A detached HEAD: the file holds the SHA itself.
        (Path(created["local_path"]) / ".git" / "HEAD").write_text(head_file + "\n")
    async with get_session(app.state.session_factory) as session:
        (await crud.get_repository(session, created["id"])).head_commit = INDEXED
        await session.commit()
    resp = await client.get(f"/api/repos/{created['id']}/overview-summary")
    assert resp.status_code == 200
    return resp.json()["repo"]


async def test_index_at_head_reads_current(client: AsyncClient, app) -> None:
    repo = await _overview_repo(client, app, INDEXED)
    assert repo["index_behind"] is False
    assert repo["live_head"] == INDEXED[:12]


async def test_moved_head_reads_behind(client: AsyncClient, app) -> None:
    repo = await _overview_repo(client, app, MOVED)
    assert repo["index_behind"] is True
    assert repo["live_head"] == MOVED[:12]


async def test_unreadable_head_is_unknown_not_current(client: AsyncClient, app) -> None:
    repo = await _overview_repo(client, app, None)
    assert repo["index_behind"] is None
    assert repo["live_head"] is None
