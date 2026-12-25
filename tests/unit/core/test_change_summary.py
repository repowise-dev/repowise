"""Change summaries: the reply, the cache, the background start and the surfaces."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core.changes import summary as sm
from repowise.core.changes import summary_job


def test_a_reply_keeps_the_fields_and_drops_the_rest():
    content = "```json\n" + json.dumps(
        {
            "headline": "Downloads can now resume — by byte range",
            "before_after": "Before, whole files. Now, ranges.",
            "mechanism": "  ",
            "architecture": "none",
            "watch": "One range only.",
            "significance": "major",
        }
    ) + "\n```"
    got = sm.read_reply(content)
    assert got == {
        "headline": "Downloads can now resume, by byte range",
        "before_after": "Before, whole files. Now, ranges.",
        "architecture": "none",
        "watch": "One range only.",
    }


@pytest.mark.parametrize("content", ["not json", "[]", json.dumps({"mechanism": "x"})])
def test_a_reply_without_a_headline_is_no_summary(content):
    assert sm.read_reply(content) is None


def test_a_long_headline_is_cut_to_its_budget():
    got = sm.read_reply(json.dumps({"headline": "x" * 300}))
    assert len(got["headline"]) == sm.HEADLINE_CHARS


def test_summaries_stay_off_without_a_model_offline_or_switched_off(tmp_path, monkeypatch):
    from repowise.core.providers.llm import registry

    monkeypatch.setattr(registry, "provider_available_for_repo", lambda _p: True)
    assert sm.summaries_wanted(tmp_path)
    monkeypatch.setenv("REPOWISE_OFFLINE", "1")
    assert not sm.summaries_wanted(tmp_path)
    monkeypatch.delenv("REPOWISE_OFFLINE")
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / "config.yaml").write_text("changes:\n  summaries: false\n")
    assert not sm.summaries_wanted(tmp_path)
    (tmp_path / ".repowise" / "config.yaml").write_text("")
    monkeypatch.setattr(registry, "provider_available_for_repo", lambda _p: False)
    assert not sm.summaries_wanted(tmp_path)


def test_no_run_starts_while_one_runs_or_background_is_off(tmp_path, monkeypatch):
    spawned = []
    monkeypatch.setattr("repowise.core.spawn.spawn_detached", lambda argv, cwd: spawned.append(argv))
    (tmp_path / ".repowise").mkdir()
    monkeypatch.setenv(summary_job.BACKGROUND_ENV, "0")
    assert not summary_job.start(tmp_path, "r")
    monkeypatch.setenv(summary_job.BACKGROUND_ENV, "1")
    assert summary_job.start(tmp_path, "r") and len(spawned) == 1
    # A reader waits out the cooldown after a run; an update does not.
    (tmp_path / ".repowise" / "change_summaries.log").write_text("ran\n")
    assert not summary_job.start(tmp_path, "r", reader=True)
    assert summary_job.start(tmp_path, "r")
    from repowise.core.update_lock import (
        release_change_summary_lock,
        try_acquire_change_summary_lock,
    )

    assert try_acquire_change_summary_lock(tmp_path) is None
    try:
        assert not summary_job.start(tmp_path, "r")
    finally:
        release_change_summary_lock(tmp_path)


# -- the run, against a real repository and store --------------------------------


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


class _Provider:
    provider_name = "fake"
    model_name = "fake-1"

    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def generate(self, system, user, **kw):
        self.prompts.append(user)
        reply = {"headline": "Adds a web entry point", "watch": "none"}
        return SimpleNamespace(content=json.dumps(reply))


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str]:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "commit.gpgsign", "false")
    (root / "a.py").write_text("def a(x):\n    return x\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "chore: seed")
    (root / "a.py").write_text("def a(x, y):\n    return x\n", encoding="utf-8")
    (root / "web.py").write_text("def w():\n    return 3\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "feat: web (#7)")
    return root, _git(root, "rev-parse", "HEAD")


@pytest.mark.asyncio
async def test_a_run_summarises_once_and_a_rebuild_keeps_the_summary(tmp_path, repo, monkeypatch):
    from repowise.core.changes.record import change_record
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.crud import delete_changes, get_change, upsert_changes
    from repowise.core.persistence.database import get_session

    root, head = repo
    engine = create_engine(f"sqlite+aiosqlite:///{(tmp_path / 'wiki.db').as_posix()}")
    await init_db(engine)
    factory = create_session_factory(engine)
    row = {
        "change_id": "pr-7",
        "identity_kind": "pr",
        "identity_value": "7",
        "shape": "squash",
        "forge": "github",
        "forge_ref": "#7",
        "title": "feat: web (#7)",
        "merged_at": datetime(2026, 3, 1, tzinfo=UTC),
        "head_sha": head,
        "author_name": "Ann",
        "author_email": "ann@example.com",
        "commit_shas_json": json.dumps([head]),
        "files_json": json.dumps(
            [{"path": "a.py", "added": 1, "deleted": 1}, {"path": "web.py", "added": 2, "deleted": 0}]
        ),
        "files_changed": 2,
        "category": "feature",
        "metadata_source": "git",
    }
    try:
        async with get_session(factory) as session:
            repo_id = (await upsert_repository(session, name="repo", local_path=str(root))).id
            await upsert_changes(session, repo_id, [row])
        provider = _Provider()
        # While an index runs, the run waits before it calls or writes.
        busy_checks = iter([True, True])
        monkeypatch.setattr(sm, "QUIET_POLL_SECONDS", 0.0)
        stop = lambda: next(busy_checks, False)  # noqa: E731
        # A store that refuses the write loses that one summary, never the run.
        import repowise.core.persistence.crud as crud

        real = crud.keep_change_summary

        async def busy(*a, **k):
            raise RuntimeError("database is locked")

        monkeypatch.setattr(crud, "keep_change_summary", busy)
        try:
            assert await sm.summarize_pending(factory, repo_id, root, provider, stop=stop) == 0
        finally:
            monkeypatch.setattr(crud, "keep_change_summary", real)
        assert next(busy_checks, None) is None  # both busy checks were waited out
        provider.prompts.clear()
        assert await sm.summarize_pending(factory, repo_id, root, provider) == 1
        # The model is told the measured facts, so it cannot contradict them.
        assert '"files_added": [\n  "web.py"\n ]' in provider.prompts[0]
        assert "a.py::a signature" in provider.prompts[0]
        # The same head under the same prompt is never sent again.
        assert await sm.summarize_pending(factory, repo_id, root, provider) == 0
        assert len(provider.prompts) == 1
        async with get_session(factory) as session:
            await delete_changes(session, repo_id)
            await upsert_changes(session, repo_id, [row])
        assert await sm.summarize_pending(factory, repo_id, root, provider) == 0
        async with get_session(factory) as session:
            kept = await sm.summaries_for(session, repo_id, [head])
            record = change_record(await get_change(session, repo_id, "pr-7"), summary=kept[head])
        assert record["summary"] == {"headline": "Adds a web entry point", "watch": "none"}
        # A reply that is not the asked-for JSON is kept as nothing: never paid
        # for again, and every reader sees no summary.
        async with get_session(factory) as session:
            from sqlalchemy import delete

            from repowise.core.persistence.models import ChangeSummary

            await session.execute(delete(ChangeSummary))

        async def prose(system, user, **kw):
            provider.prompts.append(user)
            return SimpleNamespace(content="Sure! Here is a summary.")

        provider.generate = prose
        provider.prompts.clear()
        assert await sm.summarize_pending(factory, repo_id, root, provider) == 0
        assert await sm.summarize_pending(factory, repo_id, root, provider) == 0
        assert len(provider.prompts) == 1
        async with get_session(factory) as session:
            assert await sm.summaries_for(session, repo_id, [head]) == {}
    finally:
        await engine.dispose()


def test_a_list_row_shows_the_headline_only_where_it_fits_the_title():
    from repowise.server.mcp_server._changes import _what

    row = SimpleNamespace(title="feat(api): rework the download handler for range requests")
    assert _what(row, "Downloads can resume") == {"headline": "Downloads can resume"}
    assert _what(row, "x" * 80) == {"title": row.title}
    assert _what(row, None) == {"title": row.title}
    # Escaping counts: a headline that only fits unescaped does not replace the title.
    assert _what(SimpleNamespace(title="abcdefgh"), '"q"q"q"q') == {"title": "abcdefgh"}


def test_the_cli_prints_the_summary_and_leaves_out_none():
    from repowise.cli.commands.changes_cmd import summary_lines

    assert summary_lines(None) == []
    lines = summary_lines(
        {"headline": "H", "before_after": "Before, a. Now, b.", "architecture": "none", "watch": "W"}
    )
    assert lines == ["", "H", "Before, a. Now, b.", "Keep in mind: W", ""]
