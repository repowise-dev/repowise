"""A function's recent commits leave its stored count with the periodic re-score."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import git as gitpython
import pytest
from sqlalchemy import select

from repowise.core.persistence.crud import upsert_git_function_blame_bulk, upsert_repository
from repowise.core.persistence.models import GitFunctionBlame
from repowise.core.pipeline.incremental.recent_counts import (
    _author_times,
    recount_recent_commits,
)

DAY = 86400
START = 1_700_000_000


class History:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.repo = gitpython.Repo.init(root)

    def commit(self, day: int, authored: int | None = None) -> str:
        who = {"NAME": "Ada", "EMAIL": "ada@example.invalid"}
        env = {f"GIT_{role}_{k}": v for role in ("AUTHOR", "COMMITTER") for k, v in who.items()}
        env["GIT_COMMITTER_DATE"] = f"{START + day * DAY} +0000"
        env["GIT_AUTHOR_DATE"] = f"{START + (day if authored is None else authored) * DAY} +0000"
        self.repo.git.commit(
            "--allow-empty", "--no-gpg-sign", "-m", f"day {day}", env={**os.environ, **env}
        )
        return self.repo.head.commit.hexsha


@pytest.fixture
async def store(tmp_path: Path, async_session):
    await upsert_repository(async_session, repo_id="r", name="r", local_path=str(tmp_path))
    return async_session


async def _blamed(session, **functions: tuple[int, list[str]]) -> None:
    rows = [
        {
            "symbol_id": f"a.py::{name}",
            "file_path": "a.py",
            "function_name": name,
            "mod_count": len(shas),
            "recent_mod_count": recent,
            "commit_shas_json": json.dumps(shas),
        }
        for name, (recent, shas) in functions.items()
    ]
    await upsert_git_function_blame_bulk(session, "r", rows)


async def _counts(session) -> dict[str, int]:
    session.expire_all()
    rows = (await session.execute(select(GitFunctionBlame))).scalars()
    return {row.function_name: row.recent_mod_count for row in rows}


@pytest.mark.asyncio
async def test_commits_that_left_the_window_no_longer_count(tmp_path, store) -> None:
    history = History(tmp_path)
    first, second = history.commit(0), history.commit(50)
    history.commit(95)
    await _blamed(store, both=(2, [second, first]), old=(1, [first]), new=(1, [second]))

    assert await recount_recent_commits(store, "r", tmp_path) == 2
    assert await _counts(store) == {"both": 1, "old": 0, "new": 1}


@pytest.mark.asyncio
async def test_a_rebased_commit_counts_by_its_author_date(tmp_path, store) -> None:
    history = History(tmp_path)
    rebased = history.commit(60, authored=0)
    history.commit(95)
    await _blamed(store, f=(1, [rebased]))

    assert await recount_recent_commits(store, "r", tmp_path) == 1
    assert await _counts(store) == {"f": 0}


@pytest.mark.asyncio
async def test_an_older_checkout_counts_commits_in_again(tmp_path, store) -> None:
    history = History(tmp_path)
    first = history.commit(0)
    history.commit(80)
    await _blamed(store, f=(0, [first]))

    assert await recount_recent_commits(store, "r", tmp_path) == 1
    assert await _counts(store) == {"f": 1}


@pytest.mark.asyncio
async def test_a_row_whose_commits_cannot_all_be_dated_stays(tmp_path, store) -> None:
    history = History(tmp_path)
    first = history.commit(0)
    history.commit(95)
    await _blamed(store, cut=(2, [first, "f" * 40]), whole=(1, [first]))

    assert await recount_recent_commits(store, "r", tmp_path) == 1
    assert await _counts(store) == {"cut": 2, "whole": 0}


@pytest.mark.asyncio
async def test_a_folder_without_git_is_left_alone(tmp_path, store) -> None:
    await _blamed(store, f=(1, ["a" * 40]))
    assert await recount_recent_commits(store, "r", tmp_path) == 0


@pytest.mark.asyncio
async def test_a_git_that_times_out_leaves_the_counts(tmp_path, store, monkeypatch) -> None:
    first = History(tmp_path).commit(0)
    await _blamed(store, f=(3, [first]))

    def stuck(*_args, **_kwargs):
        raise subprocess.TimeoutExpired("git", 60)

    monkeypatch.setattr("repowise.core.analysis.git_cli.run_git", stuck)
    assert await recount_recent_commits(store, "r", tmp_path) == 0
    assert await _counts(store) == {"f": 3}


def test_only_the_dates_are_asked_of_git(tmp_path) -> None:
    history = History(tmp_path)
    first = history.commit(0)
    with history.repo.config_writer() as config:
        config.set_value("log", "showSignature", "true")
        config.set_value("log", "decorate", "full")
    assert _author_times(tmp_path, [first, "f" * 40]) == {first: START}
