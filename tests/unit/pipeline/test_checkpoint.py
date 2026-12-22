"""Unit tests for pipeline checkpoint/resume.

Exercise the real ``pipeline_hooks`` → queue → ``JobStore`` seam with a fresh
registry (no global-state leakage) and an in-memory fake JobStore.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

import repowise.core.pipeline.orchestrator as orchestrator
from repowise.core.persistence._interfaces.job_store import JobRecord, JobState
from repowise.core.pipeline.checkpoint import (
    DEFAULT_CHECKPOINT_PHASES,
    PhaseCheckpointer,
    find_completed_phases,
)
from repowise.core.registry import (
    HookPhase,
    HookProgressCallback,
    PipelineHookRegistry,
    pipeline_hooks,
)
from repowise.core.registry.plugins import load_plugins


class FakeJobStore:
    """In-memory JobStore tracking create/update calls for assertions."""

    def __init__(self) -> None:
        self.jobs: dict[str, JobRecord] = {}
        self.events: list[tuple[str, str]] = []  # (op, phase-or-state)
        self._seq = 0

    async def create_job(self, *, repository_id, phase, metadata=None) -> JobRecord:
        self._seq += 1
        jid = f"job{self._seq}"
        now = datetime.now(UTC)
        rec = JobRecord(
            jid, repository_id, phase, JobState.PENDING, None, now, now, None, metadata or {}
        )
        self.jobs[jid] = rec
        self.events.append(("create", phase))
        return rec

    async def update_state(self, job_id, state, *, cursor=None, error=None) -> JobRecord:
        old = self.jobs[job_id]
        rec = JobRecord(
            old.id, old.repository_id, old.phase, state, cursor or old.cursor,
            old.started_at, datetime.now(UTC), error, old.metadata,
        )
        self.jobs[job_id] = rec
        self.events.append(("state", f"{old.phase}:{state.value}"))
        return rec

    async def list_jobs(self, *, repository_id=None, phase=None, state=None, limit=100):
        return [
            j
            for j in self.jobs.values()
            if (repository_id is None or j.repository_id == repository_id)
            and (state is None or j.state == state)
        ]


async def _fire_phase(cb: HookProgressCallback, phase: str) -> None:
    cb.on_phase_start(phase, None)
    cb.on_phase_done(phase)


async def test_checkpointer_records_phase_lifecycle() -> None:
    registry = PipelineHookRegistry()
    store = FakeJobStore()
    cp = PhaseCheckpointer(store, "repo-1", phases=("parse", "git"), registry=registry)
    cb = HookProgressCallback(None, registry)

    async with cp:
        await _fire_phase(cb, "parse")
        await _fire_phase(cb, "git")

    # Two jobs created (parse, git), each RUNNING then COMPLETED, in order.
    assert store.events == [
        ("create", "parse"),
        ("state", "parse:running"),
        ("state", "parse:completed"),
        ("create", "git"),
        ("state", "git:running"),
        ("state", "git:completed"),
    ]


async def test_a_reannounced_phase_keeps_one_job() -> None:
    """git announces itself before its commit walk and again with the file total."""
    registry = PipelineHookRegistry()
    store = FakeJobStore()
    cp = PhaseCheckpointer(store, "repo-1", phases=("git",), registry=registry)
    cb = HookProgressCallback(None, registry)

    async with cp:
        cb.on_phase_start("git", None)
        cb.on_phase_start("git", 12)
        cb.on_phase_done("git")
        # A later run of the same phase opens a fresh job.
        await _fire_phase(cb, "git")

    assert store.events == [
        ("create", "git"),
        ("state", "git:running"),
        ("state", "git:completed"),
        ("create", "git"),
        ("state", "git:running"),
        ("state", "git:completed"),
    ]


async def test_checkpointer_ignores_untracked_phases() -> None:
    registry = PipelineHookRegistry()
    store = FakeJobStore()
    cp = PhaseCheckpointer(store, "repo-1", phases=("parse",), registry=registry)
    cb = HookProgressCallback(None, registry)

    async with cp:
        await _fire_phase(cb, "external_systems")  # not tracked
        await _fire_phase(cb, "parse")

    assert [e for e in store.events if e[0] == "create"] == [("create", "parse")]


async def test_checkpointer_unregisters_hooks_on_close() -> None:
    registry = PipelineHookRegistry()
    store = FakeJobStore()
    cp = PhaseCheckpointer(store, "repo-1", phases=("parse",), registry=registry)

    async with cp:
        assert registry.hooks_for("parse", HookPhase.PRE)
    # After close, the checkpointer's hooks are gone — no leakage into the
    # shared registry for the next run.
    assert not registry.hooks_for("parse", HookPhase.PRE)
    assert not registry.hooks_for("parse", HookPhase.POST)


async def test_find_completed_phases() -> None:
    store = FakeJobStore()
    j1 = await store.create_job(repository_id="r", phase="parse")
    await store.update_state(j1.id, JobState.COMPLETED)
    j2 = await store.create_job(repository_id="r", phase="git")
    await store.update_state(j2.id, JobState.RUNNING)

    done = await find_completed_phases(store, "r")
    assert done == {"parse"}


def test_default_phases_are_sane() -> None:
    assert "parse" in DEFAULT_CHECKPOINT_PHASES
    assert "generation" in DEFAULT_CHECKPOINT_PHASES


@pytest.mark.parametrize("phase", DEFAULT_CHECKPOINT_PHASES)
def test_default_phase_names_are_strings(phase: str) -> None:
    assert isinstance(phase, str) and phase


class BlockingJobStore(FakeJobStore):
    def __init__(self) -> None:
        super().__init__()
        self.write_started = asyncio.Event()
        self.release_writes = asyncio.Event()

    async def create_job(self, *, repository_id, phase, metadata=None) -> JobRecord:
        self.write_started.set()
        await self.release_writes.wait()
        return await super().create_job(
            repository_id=repository_id, phase=phase, metadata=metadata
        )


class StageFailure(Exception):
    pass


@pytest.fixture
def blocking_store():
    store = BlockingJobStore()
    yield store
    store.release_writes.set()


def _consumer_tasks() -> list[asyncio.Task]:
    return [
        task
        for task in asyncio.all_tasks()
        if getattr(task.get_coro(), "__qualname__", "") == "PhaseCheckpointer._consume"
    ]


def _hook_snapshot() -> dict:
    return {
        (phase, when): pipeline_hooks.hooks_for(phase, when)
        for phase in DEFAULT_CHECKPOINT_PHASES
        for when in HookPhase
    }


def _states_by_phase(store: FakeJobStore) -> dict[str, JobState]:
    return {job.phase: job.state for job in store.jobs.values()}


@pytest.fixture
async def global_hooks():
    load_plugins()
    saved = {key: list(hooks) for key, hooks in pipeline_hooks._hooks.items()}
    yield
    pipeline_hooks._hooks.clear()
    pipeline_hooks._hooks.update(saved)
    leftovers = _consumer_tasks()
    for task in leftovers:
        task.cancel()
    await asyncio.gather(*leftovers, return_exceptions=True)


async def test_aclose_keeps_unfinished_phase_running() -> None:
    registry = PipelineHookRegistry()
    store = FakeJobStore()
    cp = PhaseCheckpointer(store, "repo-1", phases=("parse", "git"), registry=registry)
    cb = HookProgressCallback(None, registry)

    await cp.start()
    await _fire_phase(cb, "parse")
    cb.on_phase_start("git", None)
    await cp.aclose()

    assert _states_by_phase(store) == {"parse": JobState.COMPLETED, "git": JobState.RUNNING}


async def test_aclose_returns_when_consumer_was_cancelled_with_event_queued() -> None:
    registry = PipelineHookRegistry()
    cp = PhaseCheckpointer(FakeJobStore(), "repo-1", phases=("parse",), registry=registry)
    cb = HookProgressCallback(None, registry)

    await cp.start()
    consumer = cp._consumer
    consumer.cancel()
    await asyncio.gather(consumer, return_exceptions=True)
    cb.on_phase_start("parse", None)

    await asyncio.wait_for(cp.aclose(), 1)

    assert not registry.hooks_for("parse", HookPhase.PRE)
    assert not registry.hooks_for("parse", HookPhase.POST)


async def test_cancelled_aclose_still_removes_hooks_and_stops_consumer(blocking_store) -> None:
    registry = PipelineHookRegistry()
    cp = PhaseCheckpointer(blocking_store, "repo-1", phases=("parse",), registry=registry)
    cb = HookProgressCallback(None, registry)

    await cp.start()
    consumer = cp._consumer
    cb.on_phase_start("parse", None)
    await asyncio.wait_for(blocking_store.write_started.wait(), 1)
    closing = asyncio.create_task(cp.aclose())
    await asyncio.sleep(0)
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing
    await asyncio.wait_for(asyncio.gather(consumer, return_exceptions=True), 1)

    assert not registry.hooks_for("parse", HookPhase.PRE)
    assert not registry.hooks_for("parse", HookPhase.POST)
    assert cp._consumer.done()


async def test_event_fired_during_close_does_not_reach_store(blocking_store) -> None:
    registry = PipelineHookRegistry()
    cp = PhaseCheckpointer(blocking_store, "repo-1", phases=("parse", "git"), registry=registry)
    cb = HookProgressCallback(None, registry)

    await cp.start()
    cb.on_phase_start("parse", None)
    await asyncio.wait_for(blocking_store.write_started.wait(), 1)
    closing = asyncio.create_task(cp.aclose())
    await asyncio.sleep(0)
    cb.on_phase_start("git", None)
    blocking_store.release_writes.set()
    await asyncio.wait_for(closing, 1)

    assert ("create", "git") not in blocking_store.events


@pytest.fixture
def failing_stages(monkeypatch):
    failure = StageFailure("ingestion failed")

    async def ingestion_that_raises(*_args, progress, **_kwargs):
        progress.on_phase_start("parse", None)
        raise failure

    async def git_stage(*_args, **_kwargs):
        return None, [], {}

    monkeypatch.setattr(orchestrator, "_run_ingestion", ingestion_that_raises)
    monkeypatch.setattr(orchestrator, "_run_git_indexing", git_stage)
    return failure


async def _run_expecting_failure(repo_path, store, failure) -> None:
    with pytest.raises(StageFailure) as raised:
        await orchestrator.run_pipeline(repo_path, job_store=store)
    assert raised.value is failure


async def test_failed_run_propagates_error_and_leaves_phase_running(
    tmp_path, global_hooks, failing_stages
) -> None:
    store = FakeJobStore()

    await _run_expecting_failure(tmp_path, store, failing_stages)

    assert _states_by_phase(store) == {"parse": JobState.RUNNING}


async def test_failed_run_restores_global_hooks(tmp_path, global_hooks, failing_stages) -> None:
    hooks_before = _hook_snapshot()

    await _run_expecting_failure(tmp_path, FakeJobStore(), failing_stages)

    assert _hook_snapshot() == hooks_before


async def test_failed_run_leaves_no_consumer_task(tmp_path, global_hooks, failing_stages) -> None:
    await _run_expecting_failure(tmp_path, FakeJobStore(), failing_stages)

    assert _consumer_tasks() == []


async def test_second_failed_run_does_not_write_to_first_store(
    tmp_path, global_hooks, failing_stages
) -> None:
    first_store = FakeJobStore()
    second_store = FakeJobStore()
    await _run_expecting_failure(tmp_path, first_store, failing_stages)
    first_store_events = list(first_store.events)

    await _run_expecting_failure(tmp_path, second_store, failing_stages)
    pipeline_hooks.fire("parse", HookPhase.POST)
    await asyncio.sleep(0)

    assert first_store.events == first_store_events
    assert second_store.events == [("create", "parse"), ("state", "parse:running")]


async def test_cancelled_run_cleans_up(tmp_path, global_hooks, monkeypatch) -> None:
    stage_started = asyncio.Event()

    async def ingestion_that_hangs(*_args, progress, **_kwargs):
        progress.on_phase_start("parse", None)
        stage_started.set()
        await asyncio.Event().wait()

    async def git_stage(*_args, **_kwargs):
        return None, [], {}

    monkeypatch.setattr(orchestrator, "_run_ingestion", ingestion_that_hangs)
    monkeypatch.setattr(orchestrator, "_run_git_indexing", git_stage)
    hooks_before = _hook_snapshot()
    store = FakeJobStore()

    run = asyncio.create_task(orchestrator.run_pipeline(tmp_path, job_store=store))
    await asyncio.wait_for(stage_started.wait(), 5)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(run, 5)

    assert _hook_snapshot() == hooks_before
    assert _consumer_tasks() == []
    assert _states_by_phase(store) == {"parse": JobState.RUNNING}
