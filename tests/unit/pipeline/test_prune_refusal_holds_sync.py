"""A refused deleted-file prune holds the sync pointer (#5410).

The prune can decide a change set looks like a broken run rather than a commit
and refuse it, leaving the rows alone. That is not a failed step — nothing was
skipped and nothing threw — so it never reached ``failed_steps``. But it still
leaves the index behind the commit being recorded, and `last_sync_commit`
advanced anyway, which is how 1,597 stale paths survived a bulk rename while
the state claimed the repository was current.

A refusal must be visible to the caller as its own channel, distinct from both
``degraded`` (an error) and ``failed_steps`` (a skipped step).
"""

from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core.pipeline.incremental import persist_incremental_index
from repowise.core.pipeline.incremental.prune import prune_deleted_files


class _GraphStub:
    """Just enough graph for the prune's live-path pass: ``graph().nodes(data=True)``."""

    def graph(self):
        import networkx as nx

        return nx.DiGraph()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / ".repowise").mkdir()
    return tmp_path


async def test_a_refusal_is_its_own_channel_not_a_failed_step(repo):
    """A refusal lands in prune_refusals and nowhere else."""
    from repowise.core.pipeline import persist as persist_pkg

    async def _refuse(*_args, **_kwargs):
        # The shape prune_deleted_file_rows returns when the floor guard trips.
        return 0, ["Deleted-file prune refused for files: 1597 of 3013 paths looked deleted"]

    _real = persist_pkg.prune_deleted_file_rows
    persist_pkg.prune_deleted_file_rows = _refuse  # type: ignore[assignment]
    try:
        degraded: list[str] = []
        skipped: list[str] = []
        refusals: list[str] = []
        await prune_deleted_files(
            SimpleNamespace(begin_nested=nullcontext),
            "repo-id",
            repo,
            _GraphStub(),
            {"src/a.py"},
            health_report=None,
            skip=lambda step, _e: skipped.append(step),
            log=lambda _m: None,
            degraded=degraded,
            timings=None,
            prune_refusals=refusals,
        )
    finally:
        persist_pkg.prune_deleted_file_rows = _real  # type: ignore[assignment]

    assert len(refusals) == 1, "the refusal did not reach the caller at all"
    # Not an error and not a skipped step: it must not look like either, or a
    # caller reading those lists will either hide it or over-react to it.
    # ``skip`` is what feeds ``failed_steps`` in the writers.
    assert skipped == []
    assert not any(entry.startswith("Deleted-file prune:") for entry in degraded)


async def test_persist_aborts_on_refusal_before_publication(repo, monkeypatch):
    from repowise.core.pipeline.incremental import persist_index as inc
    from repowise.core.pipeline.incremental.prune import PruneHoldError

    async def _prune(*args, **kwargs):
        kwargs["prune_refusals"].append("prune refused")

    async def _publish(*args, **kwargs):
        pytest.fail("Refused transactions must not publish")

    monkeypatch.setattr(inc, "prune_deleted_files", _prune)
    monkeypatch.setattr(inc, "publish_index_persistence", _publish)
    with pytest.raises(PruneHoldError, match="Sync pointers held"):
        await persist_incremental_index(
            repo, object(), {"src/a.py": {"file_path": "src/a.py"}}, None, None, ["src/a.py"],
        )


def test_held_retry_without_a_commit_has_no_head_to_stamp(tmp_path):
    """A content-synced folder has no HEAD: its held retry must still run, or the hold never clears."""
    from types import SimpleNamespace

    from repowise.core.pipeline.incremental.persist_index import retry_update_head

    assert retry_update_head(SimpleNamespace(retry_prune=True, repo_path=tmp_path)) is None
    assert retry_update_head(SimpleNamespace(retry_prune=False, repo_path=tmp_path)) is None
