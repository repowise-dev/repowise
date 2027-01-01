"""``repowise update`` re-parses newly covered extensions when language support expands."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from click.testing import CliRunner

from repowise.core.ingestion import language_set
from repowise.core.ingestion.change_detector import ChangeDetector
from repowise.core.ingestion.language_set import (
    SUPPORTED_EXTENSIONS_KEY,
    current_supported_extensions,
    language_set_moved,
    newly_covered_extensions,
    resolve_newly_covered_extensions,
    stamp_supported_extensions,
)


def _state(repo: Path) -> dict:
    return json.loads((repo / ".repowise" / "state.json").read_text(encoding="utf-8"))


async def _indexed_file_nodes(repo: Path) -> set[str]:
    from sqlalchemy import select

    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.database import resolve_db_url
    from repowise.core.persistence.models import GraphNode

    engine = create_engine(resolve_db_url(repo))
    try:
        async with get_session(create_session_factory(engine)) as session:
            rows = await session.execute(
                select(GraphNode.node_id).where(GraphNode.node_type == "file")
            )
            return set(rows.scalars())
    finally:
        await engine.dispose()


def _indexed_repo(tmp_path: Path, *, stamp: list[str] | None, add_vb: bool = False) -> Path:
    from repowise.cli.helpers import save_state
    from tests.unit.cli.test_update_e2e import _git, _index_full, _make_git_repo
    from tests.unit.cli.test_workspace_docs_pointer import (
        CURRENT_GIT_HISTORY,
        CURRENT_STORE_FORMAT,
    )

    repo = _make_git_repo(tmp_path)
    if add_vb:
        (repo / "src").mkdir(exist_ok=True)
        (repo / "src" / "Sample.vb").write_text(
            "Public Class Sample\n    Public Sub Hello()\n    End Sub\nEnd Class\n",
            encoding="utf-8",
        )
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "add vb file")
    _index_full(repo)
    state: dict = {
        "last_sync_commit": _git(repo, "rev-parse", "HEAD"),
        "docs_enabled": False,
        **CURRENT_GIT_HISTORY,
        **CURRENT_STORE_FORMAT,
    }
    if stamp is not None:
        state[SUPPORTED_EXTENSIONS_KEY] = stamp
    save_state(repo, state, full_index=False)
    return repo


def _update(repo: Path, monkeypatch) -> str:
    from repowise.cli.main import cli
    from repowise.core.update_lock import release_update_lock

    monkeypatch.chdir(repo.parent)
    try:
        result = CliRunner().invoke(cli, ["update", str(repo), "--no-workspace"])
    finally:
        release_update_lock(repo)
    assert result.exit_code == 0, result.output
    return result.output


def _forbid_language_work(monkeypatch) -> None:
    def _fail(*_args, **_kwargs):
        raise AssertionError("no language-set rework was owed")

    monkeypatch.setattr(ChangeDetector, "_newly_covered_extension_diffs", _fail)
    monkeypatch.setattr(language_set, "_tracked_supported_extensions", _fail)


def test_unchanged_language_set_is_a_noop(tmp_path, monkeypatch):
    current = sorted(current_supported_extensions())
    repo = _indexed_repo(tmp_path, stamp=current)
    assert not language_set_moved(_state(repo))

    _forbid_language_work(monkeypatch)
    output = _update(repo, monkeypatch)
    assert "Already up to date" in output
    assert _state(repo)[SUPPORTED_EXTENSIONS_KEY] == current


def test_language_set_change_reparses_only_newly_covered_extensions(tmp_path, monkeypatch):
    current = current_supported_extensions()
    without_vb = sorted(current - {".vb"})
    repo = _indexed_repo(tmp_path, stamp=without_vb, add_vb=True)

    # Simulate an older index that did not contain src/Sample.vb when built.
    detector = ChangeDetector(repo)
    diffs = detector.with_newly_covered_extensions([], newly_covered_extensions(without_vb))
    assert [d.path for d in diffs] == ["src/Sample.vb"]
    assert all(d.status == "added" for d in diffs)

    output = _update(repo, monkeypatch)
    assert "Supported languages changed" in output
    assert ".vb" in output
    assert "src/Sample.vb" in asyncio.run(_indexed_file_nodes(repo))
    assert _state(repo)[SUPPORTED_EXTENSIONS_KEY] == sorted(current)

    # Second update is stable and idempotent.
    with monkeypatch.context() as quiet:
        _forbid_language_work(quiet)
        second = _update(repo, monkeypatch)
    assert "Already up to date" in second


def test_unstamped_state_backfills_without_reparse_when_already_indexed(tmp_path, monkeypatch):
    repo = _indexed_repo(tmp_path, stamp=None, add_vb=False)
    assert SUPPORTED_EXTENSIONS_KEY not in _state(repo)

    monkeypatch.setattr(
        ChangeDetector, "_newly_covered_extension_diffs", lambda *_a: (_ for _ in ()).throw(
            AssertionError("should not re-parse already indexed files")
        )
    )
    output = _update(repo, monkeypatch)
    assert "Already up to date" in output
    assert _state(repo)[SUPPORTED_EXTENSIONS_KEY] == sorted(current_supported_extensions())


def test_unstamped_state_reindexes_missing_newly_supported_files(tmp_path, monkeypatch):
    from sqlalchemy import delete

    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.database import resolve_db_url
    from repowise.core.persistence.models import GraphNode

    repo = _indexed_repo(tmp_path, stamp=None, add_vb=True)

    # Drop the .vb node to simulate an index built by an older release (e.g. 0.48.0).
    async def _drop_vb() -> None:
        engine = create_engine(resolve_db_url(repo))
        try:
            async with get_session(create_session_factory(engine)) as session:
                await session.execute(
                    delete(GraphNode).where(GraphNode.node_id == "src/Sample.vb")
                )
        finally:
            await engine.dispose()

    asyncio.run(_drop_vb())
    assert "src/Sample.vb" not in asyncio.run(_indexed_file_nodes(repo))

    output = _update(repo, monkeypatch)
    assert "Supported languages changed" in output
    assert ".vb" in output
    assert "src/Sample.vb" in asyncio.run(_indexed_file_nodes(repo))
    assert _state(repo)[SUPPORTED_EXTENSIONS_KEY] == sorted(current_supported_extensions())


def test_invalid_supported_extensions_stamp_is_treated_as_unstamped(tmp_path):
    assert language_set_moved({"last_sync_commit": "abc", SUPPORTED_EXTENSIONS_KEY: "bad"})
    assert language_set_moved({"last_sync_commit": "abc", SUPPORTED_EXTENSIONS_KEY: [123]})
    state: dict = {"last_sync_commit": "abc"}
    stamp_supported_extensions(state)
    assert not language_set_moved(state)
    assert asyncio.run(resolve_newly_covered_extensions(tmp_path, state)) == frozenset()


def test_failed_store_read_leaves_stamp_absent_and_retries(tmp_path, monkeypatch):
    from repowise.core.ingestion import extractor_claims

    repo = _indexed_repo(tmp_path, stamp=None, add_vb=True)

    async def _fail_db(*_args, **_kwargs):
        raise RuntimeError("store temporarily unavailable")

    monkeypatch.setattr(extractor_claims, "_indexed_extensions", _fail_db)
    assert asyncio.run(resolve_newly_covered_extensions(repo, _state(repo))) is None
    _update(repo, monkeypatch)
    assert SUPPORTED_EXTENSIONS_KEY not in _state(repo)

    # Once the store read works again, the next update completes and stamps the set.
    monkeypatch.undo()
    _update(repo, monkeypatch)
    assert _state(repo)[SUPPORTED_EXTENSIONS_KEY] == sorted(current_supported_extensions())


def test_failed_git_listing_leaves_stamp_absent(tmp_path, monkeypatch):
    repo = _indexed_repo(tmp_path, stamp=None, add_vb=True)

    monkeypatch.setattr(language_set, "_tracked_supported_extensions", lambda *_a, **_k: None)
    assert asyncio.run(resolve_newly_covered_extensions(repo, _state(repo))) is None
    _update(repo, monkeypatch)
    assert SUPPORTED_EXTENSIONS_KEY not in _state(repo)
