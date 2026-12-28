"""An update's fresh git rows carry the ranks the store gives them at persist."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from repowise.core.ingestion.git_indexer._constants import HOTSPOT_HIGH_COMMITS_90D as BUSY
from repowise.core.persistence import create_engine, create_session_factory, get_session
from repowise.core.persistence.crud import (
    get_all_git_metadata,
    upsert_git_metadata_bulk,
    upsert_repository,
)
from repowise.core.persistence.database import init_db, resolve_db_url
from repowise.core.pipeline.incremental import rebuild_graph_and_git
from repowise.core.pipeline.incremental.loaders import gone_git_paths, rank_fresh_git_rows
from repowise.core.pipeline.persist import persist_git_refresh

_RANKS = (
    "churn_percentile",
    "is_hotspot",
    "change_entropy_pct",
    "co_change_scatter_pct",
    "prior_defect_pct",
)


def _row(path: str, score: float, **fields) -> dict:
    return {
        "file_path": path,
        "temporal_hotspot_score": score,
        "commit_count_90d": BUSY,
        "change_entropy": score,
        "co_change_mass": score,
        "prior_defect_count": int(score),
        "is_hotspot": False,
        **fields,
    }


@pytest.mark.parametrize(
    ("removed", "aged", "hot"),
    [
        pytest.param([], [], False, id="busier files stand"),
        pytest.param(["m9.py", "m8.py", "m7.py"], [], True, id="busier files are deleted"),
        pytest.param([], ["m9.py", "m8.py", "m7.py"], True, id="busier files cooled down"),
    ],
)
async def test_a_fresh_row_is_ranked_as_the_store_ranks_it(tmp_path, removed, aged, hot) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    stored = [_row(f"m{i}.py", float(i)) for i in range(10)]
    stored.append(_row("notes.md", 50.0, history_only=True))
    # A deleted file is indexed too, with the commits that led up to its removal.
    fresh = {path: _row(path, 20.0) for path in removed} | {"m6.py": _row("m6.py", 6.5)}
    decay = {path: _row(path, 0.5, commit_count_90d=0) for path in aged}
    diffs = [SimpleNamespace(path=path, status="deleted") for path in removed]
    diffs.append(SimpleNamespace(path="m6.py", status="modified"))

    engine = create_engine(resolve_db_url(tmp_path))
    try:
        await init_db(engine)
        async with get_session(create_session_factory(engine)) as session:
            repo = await upsert_repository(
                session, name="ranks", local_path=str(tmp_path), url="https://example.test/r"
            )
            await upsert_git_metadata_bulk(session, repo.id, stored)
            await session.commit()

            await rank_fresh_git_rows(tmp_path, fresh, decay, diffs)
            ranked = {name: fresh["m6.py"][name] for name in _RANKS}

            await persist_git_refresh(
                session, repo.id, fresh, decay, None, gone_paths=gone_git_paths(tmp_path, diffs)
            )
            row = (await get_all_git_metadata(session, repo.id))["m6.py"]
            assert ranked == pytest.approx({name: getattr(row, name) for name in _RANKS})
            assert ranked["is_hotspot"] is hot
    finally:
        await engine.dispose()


async def test_an_idle_file_carries_the_flag_the_store_will_give_it(tmp_path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    stored = [_row(f"m{i}.py", float(i), is_hotspot=i >= 5) for i in range(8)]
    fresh = {"caf\u00e9.py": _row("caf\u00e9.py", 50.0), "m7.py": _row("m7.py", 7.0)}
    decay = {"m0.py": {"file_path": "m0.py", "commit_count_90d": 1}}
    diffs = [SimpleNamespace(path="m7.py", status="deleted")]

    engine = create_engine(resolve_db_url(tmp_path))
    try:
        await init_db(engine)
        async with get_session(create_session_factory(engine)) as session:
            repo = await upsert_repository(
                session, name="ranks", local_path=str(tmp_path), url="https://example.test/r"
            )
            await upsert_git_metadata_bulk(session, repo.id, stored)
            await session.commit()

            await rank_fresh_git_rows(tmp_path, fresh, decay, diffs)
            said = {row["file_path"]: row["is_hotspot"] for row in stored if row["is_hotspot"]}
            said |= {p: r["is_hotspot"] for p, r in decay.items() if "is_hotspot" in r}
            said |= {path: row["is_hotspot"] for path, row in fresh.items()}
            del said["m7.py"]

            await persist_git_refresh(
                session, repo.id, fresh, decay, None, gone_paths=gone_git_paths(tmp_path, diffs)
            )
            rows = await get_all_git_metadata(session, repo.id)
    finally:
        await engine.dispose()

    assert "is_hotspot" not in decay["m0.py"]
    assert {path for path, hot in said.items() if hot} == {
        path for path, row in rows.items() if row.is_hotspot
    }
    assert decay.keys() == {"m0.py", "m5.py"}


async def test_an_unreadable_store_costs_the_ranks_and_not_the_rows(tmp_path) -> None:
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    who = ["-c", "user.name=Ann", "-c", "user.email=ann@example.invalid"]
    for args in (["init", "-q"], ["add", "a.py"], [*who, "commit", "-qm", "feat: a"]):
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    said: list[str] = []

    *_, rows = await rebuild_graph_and_git(
        tmp_path, [SimpleNamespace(path="a.py", status="modified")], {}, [], log=said.append
    )

    assert rows["a.py"]["commit_count_90d"] == 1
    assert any("without their hotspot rank" in line for line in said)
