"""A sync through repowise itself: the plugin's export, read, joined and stored as error groups.

A small checkout is indexed by hand (two functions and one route), Sentry is
the fake in conftest.py, and each batch goes through repowise's own
``ingest_batch``, as ``repowise sources sync`` stores it.
"""

from __future__ import annotations

import asyncio
import copy
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import END, SECRET, FakeSentry, issue, latest_event
from repowise_sentry import ORG, PROJECTS, RUNTIME_ROOT, TOKEN, SentrySource
from sqlalchemy import select

from repowise.core.evidence.add import ingest_batch
from repowise.core.evidence.sources import FetchOutcome, SourceRequest, run_fetch
from repowise.core.persistence import create_session_factory, get_session
from repowise.core.persistence.database import create_engine, init_db
from repowise.core.persistence.models import (
    EvidenceErrorGroup,
    HealthFileMetric,
    HttpRoute,
    Repository,
    WikiSymbol,
)

FILES = {
    "app/users.py": "import os\n\n\ndef get_user(k):\n    return load(k)\n",
    "app/db.py": "def load(k):\n    return {}[k]\n",
}
SPANS = {"app/users.py::get_user": (4, 5), "app/db.py::load": (1, 2)}


@pytest.fixture
def indexed(tmp_path: Path) -> tuple[Path, str]:
    """A checkout with one commit, indexed by hand: (root, commit)."""
    import git as gitpython

    repo = gitpython.Repo.init(tmp_path)
    with repo.config_writer() as cw:
        cw.set_value("user", "name", "Alice")
        cw.set_value("user", "email", "alice@example.com")
    for path, text in FILES.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
    repo.index.add(list(FILES))
    head = repo.index.commit("app").hexsha
    repo.close()
    asyncio.run(_index(tmp_path, head))
    return tmp_path, head


async def _index(root: Path, head: str) -> None:
    (root / ".repowise").mkdir()
    engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
    try:
        await init_db(engine)
        async with get_session(create_session_factory(engine)) as session:
            session.add(
                Repository(id="r1", name="t", local_path=str(root), url="", head_commit=head)
            )
            await session.flush()
            session.add(
                HttpRoute(
                    repository_id="r1",
                    method="GET",
                    path="/api/users/{id}",
                    file_path="app/users.py",
                    line=4,
                    framework="flask",
                    handler_symbol_id="app/users.py::get_user",
                )
            )
            for path in FILES:
                session.add(HealthFileMetric(repository_id="r1", file_path=path))
            for sid, (start, end) in SPANS.items():
                path, name = sid.split("::")
                session.add(
                    WikiSymbol(
                        repository_id="r1",
                        file_path=path,
                        symbol_id=sid,
                        name=name,
                        qualified_name=name,
                        kind="function",
                        start_line=start,
                        end_line=end,
                    )
                )
    finally:
        await engine.dispose()


def _event(commit: str) -> dict[str, Any]:
    """The fixture event raised in app/db.py::load, called from get_user, at *commit*."""
    event = copy.deepcopy(latest_event())
    event["release"] = {"version": commit, "shortVersion": commit[:12]}
    event["tags"] = [t for t in event["tags"] if t["key"] != "release"]
    library, _ = event["entries"][0]["data"]["values"][0]["stacktrace"]["frames"]
    event["entries"][0]["data"]["values"][0]["stacktrace"]["frames"] = [
        library,
        {
            "filename": "app/users.py",
            "absPath": "/app/app/users.py",
            "module": "app.users",
            "function": "get_user",
            "lineNo": 5,
            "inApp": True,
        },
        {
            "filename": "app/db.py",
            "absPath": "/app/app/db.py",
            "module": "app.db",
            "function": "load",
            "lineNo": 2,
            "inApp": True,
        },
    ]
    return event


def _sync(root: Path, sentry: FakeSentry) -> FetchOutcome:
    request = SourceRequest(
        "r1",
        until=END,
        cursor=(END - timedelta(days=1)).isoformat(),
        settings={ORG.key: "acme", PROJECTS.key: ["api"], RUNTIME_ROOT.key: "/app"},
        credentials={TOKEN.key: SECRET},
    )

    async def run() -> FetchOutcome:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo = await session.get(Repository, "r1")
                return await run_fetch(
                    SentrySource(transport=sentry.transport()),
                    request,
                    lambda batch: ingest_batch(session, repo, batch, repo_path=root),
                )
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _groups(root: Path) -> list[EvidenceErrorGroup]:
    async def read() -> list[EvidenceErrorGroup]:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                rows = await session.execute(select(EvidenceErrorGroup))
                return list(rows.scalars())
        finally:
            await engine.dispose()

    return asyncio.run(read())


def test_a_synced_window_is_stored_as_groups_placed_on_the_raising_function(
    indexed, sentry: FakeSentry
) -> None:
    root, head = indexed
    sentry.issues[("1801", "production")] = [issue("4211", "812", 97), issue("4212", "5", None)]
    sentry.events[("4211", "production")] = _event(head)
    outcome = _sync(root, sentry)
    assert (outcome.status, outcome.cursor) == ("ok", "2026-12-06T00:00:00Z"), outcome.error
    rows = {g.group_key: g for g in _groups(root)}
    placed = rows["sentry:sentry.io/acme/api:4211"]
    assert (placed.exc_type, placed.count, placed.users, placed.seen_scope) == (
        "KeyError",
        812,
        97,
        "window",
    )
    assert (placed.raised_symbol_id, placed.sample_commit) == ("app/db.py::load", head)
    assert (placed.method, placed.handler_symbol_id) == ("GET", "app/users.py::get_user")
    # No sample: the issue keeps its counts and type, with nothing placed.
    unplaced = rows["sentry:sentry.io/acme/api:4212"]
    assert (unplaced.exc_type, unplaced.count, unplaced.raised_symbol_id) == ("KeyError", 5, None)


def test_an_empty_window_is_stored_and_a_retry_stores_nothing_new(
    indexed, sentry: FakeSentry
) -> None:
    root, _ = indexed
    first = _sync(root, sentry)
    assert first.status == "ok" and first.stored, first.error
    assert _groups(root) == []
    # The same window read again is the same run.
    again = _sync(root, sentry)
    assert again.status == "ok"
    assert [r.get("stored") for r in again.stored] == [r.get("stored") for r in first.stored]
