"""`repowise update` backfills legacy pre-0.51 scope fields (#7325)."""

from __future__ import annotations

import pytest

from repowise.cli.commands.update_cmd import persistence
from repowise.core.index_scope import compact_index_scope, resolve_index_scope


@pytest.fixture
def no_config(monkeypatch):
    monkeypatch.setattr(persistence, "load_config", lambda _repo: {})


def _fts(value: bool | None):
    async def check(_repo):
        return value

    return check


def _legacy_state(*, docs_mode: str = "deterministic") -> dict:
    return {
        "docs_mode": docs_mode,
        "git_history_coverage": {"eligible_files": 126, "files_with_history": 126},
        "index_scope": {
            "run_mode": "unknown",
            "content_provenance": "template" if docs_mode == "deterministic" else "model",
            "git_tier": "unknown",
            "file_pages": {"eligible": 10, "generated": 10, "omitted": 0},
            "search": {"full_text": "unknown", "semantic": "unavailable"},
        },
    }


def test_legacy_state_backfills_standard_full_and_available(monkeypatch, no_config) -> None:
    monkeypatch.setattr(persistence, "_has_full_text_rows", _fts(True))
    state = _legacy_state()

    persistence._stamp_scope("repo", state, [])

    assert (state["run_mode"], state["git_tier"]) == ("standard", "full")
    scope = resolve_index_scope(state)
    assert scope["run_mode"] == "standard"
    assert scope["git_tier"] == "full"
    assert scope["search"]["full_text"] == "available"
    assert scope["search"]["semantic"] == "unavailable"
    assert compact_index_scope(scope)["status"] == "complete"


def test_legacy_docs_enabled_state_backfills_standard_and_full(monkeypatch, no_config) -> None:
    monkeypatch.setattr(persistence, "_has_full_text_rows", _fts(True))
    state = {
        "docs_enabled": True,
        "git_history_coverage": {"eligible_files": 8, "retained_commits": 40},
        "index_scope": {"search": {"full_text": "unknown", "semantic": "available"}},
    }

    persistence._stamp_scope("repo", state, [])

    assert (state["run_mode"], state["git_tier"]) == ("standard", "full")
    assert state["index_scope"]["search"]["full_text"] == "available"


def test_fast_index_stays_fast_and_preserves_stored_values(monkeypatch, no_config) -> None:
    probed = []

    async def fail_if_called(_repo):
        probed.append(True)
        return True

    monkeypatch.setattr(persistence, "_has_full_text_rows", fail_if_called)
    state = {
        "run_mode": "fast",
        "git_tier": "essential",
        "docs_mode": "none",
        "git_history_coverage": {"eligible_files": 50, "files_with_history": 50},
        "index_scope": {
            "content_provenance": "none",
            "analysis": {"skipped": ["generation"]},
            "search": {"full_text": "unavailable", "semantic": "unavailable"},
        },
    }

    persistence._stamp_scope("repo", state, [])

    assert not probed
    assert (state["run_mode"], state["git_tier"]) == ("fast", "essential")
    scope = resolve_index_scope(state)
    assert (scope["run_mode"], scope["git_tier"]) == ("fast", "essential")


def test_index_only_without_keys_never_promotes_to_standard_or_full(
    monkeypatch, no_config
) -> None:
    monkeypatch.setattr(persistence, "_has_full_text_rows", _fts(False))
    bare = {
        "docs_mode": "none",
        "git_history_coverage": {"eligible_files": 20, "files_with_history": 20},
    }
    persistence._stamp_scope("repo", bare, [])
    assert bare.get("run_mode") != "standard"
    assert bare.get("git_tier") != "full"
    assert bare["index_scope"]["search"]["full_text"] == "unavailable"

    skipped_gen = {
        "docs_mode": "none",
        "git_history_coverage": {"eligible_files": 20, "files_with_history": 20},
        "index_scope": {"content_provenance": "none", "analysis": {"skipped": ["generation"]}},
    }
    persistence._stamp_scope("repo", skipped_gen, [])
    assert skipped_gen["run_mode"] == "fast"
    assert skipped_gen["index_scope"]["git_tier"] == "unknown"


def test_missing_git_coverage_and_unreadable_fts_stay_unknown(monkeypatch, no_config) -> None:
    monkeypatch.setattr(persistence, "_has_full_text_rows", _fts(None))
    state = {"docs_mode": "deterministic"}

    persistence._stamp_scope("repo", state, [])

    assert state["run_mode"] == "standard"
    assert "git_tier" not in state
    scope = resolve_index_scope(state)
    assert scope["git_tier"] == "unknown"
    assert scope["search"]["full_text"] == "unknown"


def test_cleared_coverage_and_failed_git_persist_do_not_backfill_git_tier(
    monkeypatch, no_config
) -> None:
    monkeypatch.setattr(persistence, "_has_full_text_rows", _fts(True))
    cleared = {
        "docs_mode": "deterministic",
        "index_scope": {
            "git_history_coverage": {"eligible_files": 10, "files_with_history": 10},
        },
    }
    persistence._stamp_scope("repo", cleared, [])
    assert cleared["index_scope"]["git_history_coverage"] is None
    assert "git_tier" not in cleared
    assert cleared["index_scope"]["git_tier"] == "unknown"

    failed = _legacy_state()
    persistence._stamp_scope("repo", failed, ["Git persist"])
    assert "git_tier" not in failed
    assert failed["index_scope"]["git_tier"] == "unknown"


@pytest.mark.asyncio
async def test_full_text_probe_scopes_to_repo_and_live_pages(tmp_path, monkeypatch) -> None:
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.crud import upsert_page
    from repowise.core.persistence.search import FullTextSearch
    from tests.unit.persistence.helpers import make_page_kwargs

    repo_a = tmp_path / "repo-a"
    repo_b = tmp_path / "repo-b"
    repo_a.mkdir()
    repo_b.mkdir()
    url = f"sqlite+aiosqlite:///{(tmp_path / 'wiki.db').as_posix()}"
    monkeypatch.setattr("repowise.cli.helpers.get_db_url_for_repo", lambda _repo: url)

    # Missing database file returns None without creating an empty file.
    assert await persistence._has_full_text_rows(repo_a) is None
    assert not (tmp_path / "wiki.db").exists()

    engine = create_engine(url)
    await init_db(engine)
    async with get_session(create_session_factory(engine)) as session:
        a = await upsert_repository(session, name="a", local_path=str(repo_a))
        b = await upsert_repository(session, name="b", local_path=str(repo_b))
    # Repairable missing page_fts table returns None (unknown), not False (unavailable).
    from sqlalchemy import text

    async with engine.begin() as conn:
        await conn.execute(text("DROP TABLE IF EXISTS page_fts"))
    assert await persistence._has_full_text_rows(repo_a) is None

    fts = FullTextSearch(engine)
    await fts.ensure_index()
    async with get_session(create_session_factory(engine)) as session:
        await upsert_page(
            session, **make_page_kwargs(b.id, page_id="file_page:b.py", target_path="b.py")
        )
        await upsert_page(
            session,
            **make_page_kwargs(
                a.id, page_id="file_page:gone.py", target_path="gone.py", freshness_status="tombstone"
            ),
        )
    await fts.for_repository(b.id).index("file_page:b.py", "b.py", "repo b content", target_path="b.py")
    await fts.for_repository(a.id).index(
        "file_page:gone.py", "gone.py", "tombstoned content", target_path="gone.py"
    )
    assert await persistence._has_full_text_rows(repo_a) is False

    async with get_session(create_session_factory(engine)) as session:
        await upsert_page(
            session, **make_page_kwargs(a.id, page_id="file_page:a.py", target_path="a.py")
        )
    await fts.for_repository(a.id).index("file_page:a.py", "a.py", "repo a content", target_path="a.py")
    await engine.dispose()

    assert await persistence._has_full_text_rows(repo_a) is True
