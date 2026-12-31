"""What a profile run measured follows its function through an update."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from repowise.core.evidence.hotness import refresh_symbol_hotness
from repowise.core.persistence import create_engine, create_session_factory, get_session
from repowise.core.persistence.crud import save_evidence_run
from repowise.core.persistence.database import resolve_db_url
from repowise.core.workspace.update import update_single_repo_index
from tests.unit.persistence.test_symbol_hotness_store import _run
from tests.unit.workspace.test_incremental_update import (
    _git,
    forbid_full_pipeline,  # noqa: F401 (fixture)
)
from tests.unit.workspace.test_rescore_left_out import (
    _one_clock,  # noqa: F401 (fixture)
    _read,
    _repo_with_a_rename,
)

pytestmark = pytest.mark.usefixtures("forbid_full_pipeline")

_HOT = "SELECT symbol_id, freshness FROM symbol_hotness"


def _measure_busy(repo: Path) -> None:
    [(repo_id, digest, lineage)] = _read(
        repo,
        "SELECT repository_id, body_digest, lineage_id FROM function_facts "
        "WHERE symbol_id = 'busy.py::busy'",
    )
    cost = {
        "symbol_id": "busy.py::busy",
        "total_value": 300.0,
        "self_value": 150.0,
        "body_digest": digest,
        "lineage_id": lineage,
    }

    async def _save() -> None:
        engine = create_engine(resolve_db_url(repo))
        try:
            async with get_session(create_session_factory(engine)) as session:
                await save_evidence_run(
                    session, repo_id, _run("e"), [cost], history_runs=5, max_runs=50
                )
                await refresh_symbol_hotness(session, repo_id, head_commit=None, repo_path=repo)
        finally:
            await engine.dispose()

    asyncio.run(_save())


@pytest.mark.parametrize("rescored", [False, True], ids=["the change alone", "every file"])
@pytest.mark.parametrize(
    ("deleted", "measured"),
    [(False, "hectic.py::busy"), (True, "busy.py::busy")],
    ids=["renamed", "deleted"],
)
def test_a_measured_function_is_read_where_the_update_left_it(
    tmp_path: Path, deleted: bool, measured: str, rescored: bool
) -> None:
    repo, _ = _repo_with_a_rename(tmp_path, "repo")
    _measure_busy(repo)
    assert _read(repo, _HOT) == [("busy.py::busy", "body_unchanged")]
    if deleted:
        _git(repo, "rm", "hectic.py")
        _git(repo, "commit", "-m", "delete")

    assert asyncio.run(update_single_repo_index(repo, rescore_health=rescored)).error is None

    # Edited with the rename, or gone: no longer the body the run measured.
    assert _read(repo, _HOT) == [(measured, "stale")]
