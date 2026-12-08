"""A host's finding statuses (``serving(..., finding_status=...)``) over a read-only store."""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.persistence.database import create_engine, read_only_url
from repowise.core.persistence.finding_status import STATUS_KEYS, status_overlay
from repowise.server.mcp_server import embed

_CALLS = [("get_dead_code", {}), ("get_health", {})]


@pytest.fixture
async def published(setup_mcp, health_data, session, engine) -> tuple[Path, str, dict]:
    """The fixture store with dead code, health findings and a plan, checkpointed,
    and one key per overlaid table."""
    from repowise.core.persistence import crud

    rid = health_data
    await crud.save_refactoring_suggestions(
        session,
        rid,
        [
            {
                "refactoring_type": "extract_method",
                "file_path": "src/auth/service.py",
                "target_symbol": "authenticate",
                "line_start": 10,
                "line_end": 80,
                "plan": {"groups": []},
                "evidence": {},
                "impact_delta": 1.2,
                "effort_bucket": "S",
                "blast_radius": {"dependents_count": 0},
                "confidence": "high",
                "source_biomarker": "complex_method",
            }
        ],
    )
    await crud.finalize_refactoring_opportunities(session, rid)
    await session.commit()
    keys = {}
    async with engine.connect() as conn:
        for table, column in STATUS_KEYS.items():
            row = await conn.execute(text(f"SELECT {column} FROM {table} ORDER BY {column}"))
            keys[table] = [r[0] for r in row]
        await conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
    assert all(keys.values()), keys
    return Path(engine.url.database), rid, keys


def _overlay(keys: dict) -> dict[str, dict[str, str]]:
    """One triaged row per table, with the status a person would give it."""
    return {
        "dead_code_findings": {keys["dead_code_findings"][0]: "false_positive"},
        "health_findings": {keys["health_findings"][0]: "dismissed"},
        "refactoring_opportunities": {keys["refactoring_opportunities"][0]: "resolved"},
        "refactoring_suggestions": {keys["refactoring_suggestions"][0]: "resolved"},
    }


async def _serve(path: Path, rid: str, tool: str, kwargs: dict, **serving) -> dict:
    import repowise.server.mcp_server as mcp_mod

    store = await embed.open_store(path, rid)
    try:
        with embed.serving(store.context("default"), telemetry=False, **serving):
            reply = await getattr(mcp_mod, tool)(**kwargs)
    finally:
        await store.dispose()
    assert "error" not in reply, reply
    return reply


def _body(reply: dict) -> str:
    return json.dumps({k: v for k, v in reply.items() if k != "_meta"}, sort_keys=True)


async def _written(path: Path, tmp_path: Path, overlay: dict) -> Path:
    """A copy of the store with *overlay*'s statuses written, as a triage write does."""
    copy = tmp_path / "written" / "wiki.db"
    copy.parent.mkdir()
    shutil.copyfile(path, copy)
    engine = create_engine(f"sqlite+aiosqlite:///{copy.as_posix()}")
    try:
        async with AsyncSession(engine) as session:
            for table, statuses in overlay.items():
                for key, status in statuses.items():
                    await session.execute(
                        text(f"UPDATE {table} SET status = :s WHERE {STATUS_KEYS[table]} = :k"),
                        {"s": status, "k": key},
                    )
            await session.commit()
        async with engine.connect() as conn:
            await conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
    finally:
        await engine.dispose()
    return copy


@pytest.mark.parametrize(("tool", "kwargs"), _CALLS)
async def test_no_overlay_serves_byte_identical_replies(published, tool, kwargs) -> None:
    path, rid, keys = published
    embed.release(rid)
    plain = await _serve(path, rid, tool, kwargs)
    for serving in ({"finding_status": None}, {"finding_status": {}}):
        embed.release(rid)
        assert _body(await _serve(path, rid, tool, kwargs, **serving)) == _body(plain)
    # Keys that name no stored row change nothing either.
    unmatched = {table: {"no-such-row": "resolved"} for table in keys}
    assert _body(await _serve(path, rid, tool, kwargs, finding_status=unmatched)) == _body(plain)


@pytest.mark.parametrize("tables", [None, *[(t,) for t in STATUS_KEYS]])
@pytest.mark.parametrize(("tool", "kwargs"), _CALLS)
async def test_an_overlaid_status_serves_what_a_written_one_does(
    published, tmp_path, tool, kwargs, tables
) -> None:
    path, rid, keys = published
    overlay = {t: s for t, s in _overlay(keys).items() if tables is None or t in tables}
    embed.release(rid)
    # Served plain first, so a cached answer from that call is in place.
    plain = await _serve(path, rid, tool, kwargs)
    overlaid = await _serve(path, rid, tool, kwargs, finding_status=overlay)
    written = await _serve(await _written(path, tmp_path, overlay), rid, tool, kwargs)
    assert _body(overlaid) == _body(written)
    if tables is None:
        assert _body(overlaid) != _body(plain)
    # And the plain reply after it is the plain one again.
    assert _body(await _serve(path, rid, tool, kwargs)) == _body(plain)


async def test_concurrent_calls_each_read_their_own_overlay(published) -> None:
    path, rid, keys = published
    first, second = keys["dead_code_findings"][:2]
    overlays = [
        None,
        {"dead_code_findings": {first: "resolved"}},
        {"dead_code_findings": {second: "resolved"}},
    ]
    alone = []
    for overlay in overlays:
        embed.release(rid)
        alone.append(_body(await _serve(path, rid, "get_dead_code", {}, finding_status=overlay)))
    assert len(set(alone)) == 3
    together = await asyncio.gather(
        *(
            _serve(path, rid, "get_dead_code", {}, finding_status=overlay)
            for overlay in overlays * 3
        )
    )
    assert [_body(reply) for reply in together] == alone * 3


async def test_a_stored_view_is_a_miss_under_an_overlay_of_its_inputs(published) -> None:
    from repowise.core.persistence.read_snapshots import read_snapshot, refresh_snapshot

    path, rid, keys = published
    engine = create_engine(f"sqlite+aiosqlite:///{path.as_posix()}")
    try:
        async with AsyncSession(engine) as session:
            await refresh_snapshot(session, rid, "fix_first", "k", lambda: _ready([1]))
            await refresh_snapshot(session, rid, "test_masks", "k", lambda: _ready([2]))
            await session.commit()
        async with AsyncSession(engine) as session:
            with status_overlay({"health_findings": {keys["health_findings"][0]: "dismissed"}}):
                assert await read_snapshot(session, rid, "fix_first", "k") is None
                # A view keyed by the index state survives a status write.
                assert await read_snapshot(session, rid, "test_masks", "k") == [2]
            assert await read_snapshot(session, rid, "fix_first", "k") == [1]
    finally:
        await engine.dispose()


async def _ready(value):
    return value


async def test_the_overlay_reads_through_a_read_only_connection(published) -> None:
    path, _rid, keys = published
    key = keys["dead_code_findings"][0]
    engine = create_engine(read_only_url(path))
    try:
        with status_overlay({"dead_code_findings": {key: "resolved"}}):
            async with engine.connect() as conn:
                rows = await conn.execute(
                    text("SELECT status FROM dead_code_findings WHERE id = :k"), {"k": key}
                )
                assert rows.scalar() == "resolved"
        async with engine.connect() as conn:
            rows = await conn.execute(
                text("SELECT status FROM dead_code_findings WHERE id = :k"), {"k": key}
            )
            assert rows.scalar() == "open"
    finally:
        await engine.dispose()


def test_an_unknown_table_is_refused() -> None:
    with (
        pytest.raises(ValueError, match="file_metrics"),
        status_overlay({"file_metrics": {"a": "x"}}),
    ):
        pass


async def test_a_table_the_store_lacks_is_skipped(tmp_path) -> None:
    import sqlite3

    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE dead_code_findings (id TEXT PRIMARY KEY, status TEXT)")
        conn.execute("INSERT INTO dead_code_findings VALUES ('a', 'open')")
    engine = create_engine(read_only_url(path))
    try:
        overlay = {
            "dead_code_findings": {"a": "resolved"},
            "refactoring_suggestions": {"p": "resolved"},
        }
        with status_overlay(overlay):
            async with engine.connect() as conn:
                rows = await conn.execute(text("SELECT status FROM dead_code_findings"))
                assert rows.scalar() == "resolved"
    finally:
        await engine.dispose()
