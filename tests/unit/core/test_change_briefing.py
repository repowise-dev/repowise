"""The "since you looked" briefing: window, deterministic sections, shapes kept once,
prose written once per window and depth, and held to its rules."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core.changes import briefing as br


def _git(root: Path, *args: str) -> str:
    env = {
        "PATH": __import__("os").environ["PATH"],
        "GIT_AUTHOR_NAME": "Ann",
        "GIT_AUTHOR_EMAIL": "ann@example.com",
        "GIT_COMMITTER_NAME": "Ann",
        "GIT_COMMITTER_EMAIL": "ann@example.com",
        "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", ""),
    }
    return subprocess.run(
        ["git", *args], cwd=root, env=env, check=True, capture_output=True, text=True
    ).stdout.strip()


class _Provider:
    provider_name = "fake"
    model_name = "fake-1"

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls: list[tuple[str, str]] = []

    async def generate(self, system, user, **kw):
        self.calls.append((system, user))
        return SimpleNamespace(content=self.reply)


def test_prose_is_held_to_its_rules():
    text = br.clean_prose("## The short version\n- Ranges work — at last [pr-7] [pr-99]", {"pr-7"})
    assert "—" not in text
    assert "[pr-7]" in text and "[pr-99]" not in text
    # A briefing always says what might break, even when the model left it out.
    assert text.endswith(f"{br.MIGHT_BREAK}\n\n{br.NOTHING_BREAKS}")
    kept = br.clean_prose(f"{br.MIGHT_BREAK}\n\n- `a` changed [pr-7]", {"pr-7"})
    assert kept.count(br.MIGHT_BREAK) == 1
    # Left out by the model while measured facts exist: the facts are listed, never "nothing".
    row = {"kind": "api", "change_id": "pr-7", "change": "removed", "symbol": "get", "path": "api.py"}
    filled = br.clean_prose("## The short version\n- x", {"pr-7"}, [row])
    assert "public get in api.py removed [pr-7]" in filled and br.NOTHING_BREAKS not in filled


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str, str]:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "commit.gpgsign", "false")
    (root / "src" / "a.py").write_text("def a(x):\n    return x\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "chore: seed")
    seed = _git(root, "rev-parse", "HEAD")
    (root / "src" / "a.py").write_text("def a(x, y):\n    return x\n", encoding="utf-8")
    (root / "src" / "web.py").write_text("def w():\n    return 3\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "feat: web (#7)")
    return root, seed, _git(root, "rev-parse", "HEAD")


def _row(cid: str, sha: str, when: datetime, files: list[dict]) -> dict:
    return {
        "change_id": cid,
        "identity_kind": "pr",
        "identity_value": cid.split("-")[-1],
        "shape": "squash",
        "forge": "github",
        "forge_ref": None,
        "title": f"title of {cid}",
        "merged_at": when,
        "head_sha": sha,
        "author_name": "Ann",
        "author_email": "ann@example.com",
        "commit_shas_json": json.dumps([sha]),
        "files_json": json.dumps(files),
        "files_changed": len(files),
        "category": "feature",
        "metadata_source": "git",
    }


@pytest.fixture
async def seeded(tmp_path, repo):
    """A store with three changes: production code, tests only, and an older one."""
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.crud import upsert_changes
    from repowise.core.persistence.database import get_session
    from repowise.core.persistence.models import GraphNode

    root, seed, head = repo
    newest = datetime(2026, 3, 10, tzinfo=UTC)
    rows = [
        _row("pr-7", head, newest, [
            {"path": "src/a.py", "added": 1, "deleted": 1},
            {"path": "src/web.py", "added": 2, "deleted": 0},
        ]),
        _row("pr-6", seed, newest - timedelta(days=3), [{"path": "tests/test_a.py", "added": 9, "deleted": 0}]),
        _row("pr-1", seed, newest - timedelta(days=20), [{"path": "src/a.py", "added": 2, "deleted": 0}]),
    ]
    engine = create_engine(f"sqlite+aiosqlite:///{(tmp_path / 'wiki.db').as_posix()}")
    await init_db(engine)
    factory = create_session_factory(engine)
    async with get_session(factory) as session:
        repo_id = (await upsert_repository(session, name="repo", local_path=str(root))).id
        await upsert_changes(session, repo_id, rows)
        for path in ("src/a.py", "src/web.py", "tests/test_a.py"):
            session.add(GraphNode(repository_id=repo_id, node_id=path, language="python"))
    yield factory, repo_id, root, newest
    await engine.dispose()


@pytest.mark.asyncio
async def test_a_window_is_ranked_and_its_shapes_read_once(seeded, monkeypatch):
    factory, repo_id, root, _newest = seeded
    monkeypatch.setattr(br, "prose_wanted", lambda _root: False)
    first = await br.briefing(factory, repo_id, root, br.Request(), wait=0)
    assert first["window"]["changes"] == 2  # 7 days back from the newest change
    assert first["window"]["production_changes"] == 1
    assert first["prose_status"] == "off"
    done = await br.briefing(factory, repo_id, root, br.Request(), wait=None)
    assert done["coverage"]["structure_pending"] == 0
    assert done["coverage"]["structure_read"] == 1
    theme = done["themes"][0]
    assert theme["highlight"] and [c["id"] for c in theme["changes"]] == ["pr-7"]
    assert theme["signals"]["lines"] == 4 and theme["signals"]["files_added"] == 1
    assert done["shape"]["files"]["added"] == 1
    assert [r["symbol"] for r in done["might_break"]] == ["a"]
    assert done["might_break"][0]["change_id"] == "pr-7"
    assert done["other_changes"] == 1

    import repowise.core.changes.collect as collect

    async def never(*a, **k):
        raise AssertionError("shape read twice")

    monkeypatch.setattr(collect, "change_structure", never)
    wide = await br.briefing(factory, repo_id, root, br.Request(window="30d"), wait=None)
    assert wide["window"]["changes"] == 3 and wide["coverage"]["structure_pending"] == 0


@pytest.mark.asyncio
async def test_prose_is_written_once_per_window_and_depth(seeded, monkeypatch):
    factory, repo_id, root, newest = seeded
    provider = _Provider("## The short version\n- A web entry point [pr-7] [pr-404]")
    monkeypatch.setattr(br, "prose_wanted", lambda _root: True)
    monkeypatch.setattr(
        "repowise.core.changes.summary.build_provider",
        lambda _root, tracker: setattr(provider, "_cost_tracker", tracker) or provider,
    )
    got = await br.briefing(factory, repo_id, root, br.Request(depth="technical"), wait=None)
    assert got["prose_status"] == "ready"
    assert "[pr-7]" in got["prose"] and "[pr-404]" not in got["prose"]
    assert br.MIGHT_BREAK in got["prose"]
    system, material = provider.calls[0]
    assert "engineer" in system
    assert "[pr-7]" in material and "public a in src/a.py changed incompatibly" in material
    again = await br.briefing(factory, repo_id, root, br.Request(depth="technical"), wait=0)
    assert again["prose"] == got["prose"] and len(provider.calls) == 1
    await br.briefing(factory, repo_id, root, br.Request(depth="plain"), wait=None)
    assert len(provider.calls) == 2
    # A reader's own marker: nothing merged since it is an empty window, and no call.
    later = br.Request(window=br.SINCE, since=newest + timedelta(hours=1))
    empty = await br.briefing(factory, repo_id, root, later, wait=None)
    assert empty["window"]["changes"] == 0 and empty["themes"] == []
    assert empty["prose_status"] == "none" and len(provider.calls) == 2


@pytest.mark.asyncio
async def test_no_changes_is_no_briefing_and_bad_input_is_refused(tmp_path):
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.database import get_session

    engine = create_engine(f"sqlite+aiosqlite:///{(tmp_path / 'wiki.db').as_posix()}")
    await init_db(engine)
    factory = create_session_factory(engine)
    try:
        async with get_session(factory) as session:
            repo_id = (await upsert_repository(session, name="r", local_path=str(tmp_path))).id
        assert await br.briefing(factory, repo_id, tmp_path, br.Request()) is None
        with pytest.raises(ValueError):
            br.Request(depth="deep")
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_prose_waits_for_structure_a_running_index_kept_from_being_kept(seeded, monkeypatch):
    factory, repo_id, root, _newest = seeded
    provider = _Provider("## The short version\n- x [pr-7]")
    monkeypatch.setattr(br, "prose_wanted", lambda _root: True)
    monkeypatch.setattr(
        "repowise.core.changes.summary.build_provider",
        lambda _root, tracker: setattr(provider, "_cost_tracker", tracker) or provider,
    )
    monkeypatch.setattr("repowise.core.pipeline.commit_health_drain._run_active", lambda _p: True)
    busy = await br.briefing(factory, repo_id, root, br.Request(), wait=None)
    # Nothing kept beside the index, and no prose that would say nothing breaks.
    assert busy["coverage"]["structure_pending"] == 1
    assert busy["prose"] is None and busy["prose_status"] == "writing"
    assert provider.calls == []


@pytest.mark.asyncio
async def test_a_failed_structure_read_is_kept_as_unknown_and_not_read_again(seeded, monkeypatch):
    factory, repo_id, root, _newest = seeded
    import repowise.core.changes.collect as collect

    calls = []

    async def broken(*a, **k):
        calls.append(1)
        raise OSError("git is gone")

    monkeypatch.setattr(collect, "change_structure", broken)
    monkeypatch.setattr(br, "prose_wanted", lambda _root: False)
    got = await br.briefing(factory, repo_id, root, br.Request(), wait=None)
    assert got["coverage"]["structure_failed"] == 1 and got["coverage"]["structure_read"] == 0
    assert got["coverage"]["structure_pending"] == 0
    assert got["might_break"] == [] and got["themes"][0]["signals"]["lines"] == 4
    await br.briefing(factory, repo_id, root, br.Request(), wait=None)
    assert len(calls) == 1
