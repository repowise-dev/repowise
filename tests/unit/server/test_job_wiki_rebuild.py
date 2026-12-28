"""An index job and the one-time wiki rebuild a store-format upgrade asks for."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from repowise.core.persistence.crud import upsert_repository
from repowise.core.upgrade import STORE_FORMAT_VERSION
from tests.unit.server.test_job_provider_issue import (
    _AUTH,
    _PROVIDER,
    _page,
    _result,
    _run,
    _seed,
)

BEFORE_OWN_PAGES = 3


def _state(repo: Path) -> dict:
    return json.loads((repo / ".repowise" / "state.json").read_text(encoding="utf-8"))


async def _job_messages(session_factory, repo: Path, mode: str, pages: list) -> list[str]:
    """Run a *mode* job on a wiki below the shared-database step; return its warnings."""
    job_id = await _seed(session_factory, repo, mode)
    (repo / ".repowise").mkdir(exist_ok=True)
    (repo / ".repowise" / "state.json").write_text(
        json.dumps({"store_format_version": BEFORE_OWN_PAGES, "docs_mode": "llm"}),
        encoding="utf-8",
    )
    with (
        patch("repowise.server.job_executor.JobProgressCallback.on_message") as on_message,
        patch("repowise.server.job_executor._read_head_sha", return_value="head"),
        patch("repowise.server.job_executor._incremental_page_regen", AsyncMock(return_value=[])),
    ):
        job, _ = await _run(
            session_factory,
            job_id,
            pipeline=AsyncMock(return_value=_result(pages)),
            provider=_PROVIDER,
        )
    assert job.status == "completed"
    return [c.args[1] for c in on_message.call_args_list if c.args[0] == "warning"]


async def _share_the_database(session_factory) -> None:
    async with session_factory() as session:
        await upsert_repository(session, name="other", local_path="/other")
        await session.commit()


@pytest.mark.parametrize("shared", [True, False])
async def test_a_sync_names_the_rebuild_it_cannot_do(
    session_factory, tmp_path: Path, shared: bool
) -> None:
    if shared:
        await _share_the_database(session_factory)

    warnings = await _job_messages(session_factory, tmp_path, "sync", [])

    assert any("Run a full resync to rebuild this wiki" in w for w in warnings) is shared
    assert _state(tmp_path)["store_format_version"] == BEFORE_OWN_PAGES


@pytest.mark.parametrize(
    ("page", "settled"), [(_page("a"), True), (_page("a", _AUTH), False)], ids=["clean", "failed"]
)
async def test_a_full_resync_settles_the_rebuild_when_every_page_was_written(
    session_factory, tmp_path: Path, page, settled: bool
) -> None:
    await _share_the_database(session_factory)

    await _job_messages(session_factory, tmp_path, "full_resync", [page])

    version = _state(tmp_path)["store_format_version"]
    assert version == (STORE_FORMAT_VERSION if settled else BEFORE_OWN_PAGES)
