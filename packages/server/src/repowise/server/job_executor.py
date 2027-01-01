"""Background job executor for server-triggered pipeline runs.

Bridges the gap between the REST endpoints (which create pending jobs)
and the core pipeline (which does the actual work).  Uses the same
``run_pipeline()`` and ``persist_pipeline_result()`` as the CLI — zero
duplication.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import structlog
from sqlalchemy.exc import DBAPIError, OperationalError

from repowise.core.cancellation import (
    CancellationToken,
    PipelineCancelled,
    get_active_token,
    set_active_token,
)
from repowise.core.docs_mode import DocsMode
from repowise.core.generation.models import count_stub_fallbacks
from repowise.core.ingestion.document_sections import embed_section_pages, section_fts_rows
from repowise.core.persistence.crud import (
    claim_pending_job,
    finish_job_if_status,
    get_repository,
    update_job_status,
)
from repowise.core.persistence.database import get_session, refresh_planner_stats
from repowise.core.persistence.models import GenerationJob
from repowise.core.pipeline import persist_pipeline_result, run_pipeline
from repowise.core.pipeline.index_persistence import publish_index_persistence
from repowise.core.pipeline.modes import OrchestratorMode
from repowise.core.providers.llm.resolve import background_model_allowed
from repowise.core.redaction import redact_secrets
from repowise.core.repo_config import create_repowise_dir
from repowise.core.update_lock import release_update_lock, try_acquire_update_lock
from repowise.server.job_events import JobEventBuffer, create_event_buffer

# The ``noqa: F401`` names live in the sibling job modules and are re-exported
# because the repos router and the tests import them from here.
from repowise.server.job_generate import (  # noqa: F401
    _build_generate_intent,
    _build_generation_config,
    _effective_cascade,
    _ranked_coverage_pct,
    _resolve_generate_scope,
    _run_generate_job,
)
from repowise.server.job_incremental import (
    _incremental_page_regen,
    _plan_incremental_page_regen,  # noqa: F401
    _read_sync_changes,
)
from repowise.server.job_records import (
    _complete_job_row,
    _failure_fields,
    _finalize_job_status,
    _provider_issue,
)
from repowise.server.job_state import (
    _load_state,  # noqa: F401
    _persist_initial_index_state,
    _read_head_sha,
    _stamp_last_sync_commit,
    newer_health_analyzer,
    owed_wiki_rebuild,
)
from repowise.server.managed_checkout import sync_managed_checkout
from repowise.server.services.areas import warm_area_model
from repowise.server.services.coupling import warm_coupling_model

logger = structlog.get_logger(__name__)


def _repo_file_settings(repo: Any, repo_path: str) -> dict[str, Any]:
    """The repo's ``exclude_patterns`` and ``wiki_style`` as a job sees them.

    ``.repowise/config.yaml`` is their home; a legacy ``settings_json`` value
    applies only while the file lacks the key (``resolve_file_settings``). A
    malformed source is ignored.
    """
    from repowise.core.repo_config import FILE_SETTING_KEYS, resolve_file_settings

    try:
        stored = json.loads(getattr(repo, "settings_json", "") or "{}")
    except (TypeError, ValueError):
        logger.debug("repo_settings_json_unparsable", repo_path=repo_path)
        stored = {}
    if not isinstance(stored, dict):
        stored = {}
    try:
        return resolve_file_settings(Path(repo_path), stored)
    except Exception:
        logger.debug("repo_config_yaml_unreadable", repo_path=repo_path)
        return {key: stored[key] for key in FILE_SETTING_KEYS if key in stored}


def _repo_exclude_patterns(repo: Any, repo_path: str) -> list[str]:
    """A server job's exclude patterns, de-duplicated, non-strings dropped."""
    values = _repo_file_settings(repo, repo_path).get("exclude_patterns")
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(v for v in values if isinstance(v, str)))


def _repo_wiki_style(repo: Any, repo_path: str) -> str:
    """A server job's wiki style; an unknown value resolves to the default."""
    from repowise.core.generation.styles import resolve_style

    style = _repo_file_settings(repo, repo_path).get("wiki_style")
    return resolve_style(style, repo_path=repo_path).name


# Job modes execute_job handles; "generate" and "single_page" go to _run_generate_job.
VALID_JOB_MODES: set[str] = {
    "sync",
    "full_resync",
    "initial_index",
    "index_only",
    "generate",
    "single_page",
}


# Phase → numeric level mapping for job.current_level
_PHASE_LEVELS = {
    "traverse": 0,
    "parse": 0,
    "graph": 0,
    "git": 0,
    "co_change": 0,
    "dead_code": 1,
    "decisions": 1,
    "generation": 2,
}


class _PhaseCount:
    """One phase's progress within the active group of a JobProgressCallback."""

    __slots__ = ("completed", "done", "total")

    def __init__(self, total: int | None) -> None:
        self.completed = 0
        self.total = total
        self.done = False

    @property
    def open(self) -> bool:
        """Still running with a known total. A phase without one adds nothing
        to the denominator, so it never holds the group together."""
        return not self.done and self.total is not None and self.completed < self.total


class JobProgressCallback:
    """ProgressCallback that writes progress to the GenerationJob record.

    The SSE stream endpoint polls the job table, so updating the record
    is sufficient to push live progress to the frontend.

    Phases can run concurrently (ingestion beside git, the four analyses,
    generation beside its paid tier), so progress is counted per phase. The
    record shows the phases that are active together as one bar: the sum of
    their counts, each capped at its own total, over the sum of their totals.
    A phase that starts while another with a known total is still short of it
    joins that group; one that starts after every such phase finished begins a
    new group, as a sequential phase did before. ``on_phase_done`` finishes a
    phase early and ``on_stage`` starts a fresh group.
    """

    def __init__(
        self,
        job_id: str,
        session_factory: Any,
        events: JobEventBuffer | None = None,
    ) -> None:
        self._job_id = job_id
        self._session_factory = session_factory
        self._events = events
        # Phases of the active group; ticks arrive from worker threads.
        self._phases: dict[str, _PhaseCount] = {}
        self._lock = threading.Lock()
        self._phase = ""
        self._pending_flush = 0
        self._stopped = False
        # Track in-flight update tasks to cancel before final status write
        self._pending_tasks: set[asyncio.Task] = set()  # type: ignore[type-arg]
        # Batch DB writes: flush every N items to avoid per-item overhead
        self._flush_interval = 5
        # At most one write in flight and one per second, or a fast phase
        # contends with the pipeline's persist ("database is locked").
        self._min_write_interval_s = 1.0
        self._last_write_at: float = 0.0
        self._inflight: bool = False

    def on_phase_start(self, phase: str, total: int | None) -> None:
        self._phase = phase
        if self._events is not None:
            self._events.set_phase(phase, total)
        with self._lock:
            # Sequential phases start a new group, so the bar shows progress
            # within the current phase; concurrent ones join the running group.
            if not any(p.open for p in self._phases.values()):
                self._phases.clear()
            self._phases[phase] = _PhaseCount(total)
        self._pending_flush = 0
        # Force a write so the UI's phase label updates promptly.
        self._sync_job_status(force=True)
        logger.info("job_phase_start", job_id=self._job_id, phase=phase, total=total)

    def on_item_done(self, phase: str) -> None:
        with self._lock:
            # A tick for a sub-phase that was never started ("generation.llm"
            # without its own start) counts for its parent; any other unknown
            # phase is not part of the group and is not counted.
            count = self._phases.get(phase) or self._phases.get(phase.split(".", 1)[0])
            if count is None:
                return
            count.completed += 1
            self._pending_flush += 1
            if self._pending_flush < self._flush_interval:
                return
            self._pending_flush = 0
        self._sync_job_status()

    def on_phase_done(self, phase: str) -> None:
        with self._lock:
            count = self._phases.get(phase)
            if count is not None:
                count.done = True

    def on_stage(self, stage: str) -> None:
        with self._lock:
            self._phases.clear()

    def _progress_counts(self) -> tuple[int, int]:
        """The active group as ``(completed, total)`` for the job record.

        With no known total in the group the bar is indeterminate: total 0 and
        the raw count, as a single phase without a total was reported before.
        """
        with self._lock:
            counts = list(self._phases.values())
        known = [p for p in counts if p.total is not None]
        if not known:
            return sum(p.completed for p in counts), 0
        total = sum(p.total or 0 for p in known)
        return sum(min(p.completed, p.total or 0) for p in known), total

    def on_message(self, level: str, text: str) -> None:
        if self._events is not None:
            self._events.add(level, text)
        log_level = "info" if level == "notice" else level
        getattr(logger, log_level, logger.info)(text, job_id=self._job_id, phase=self._phase)

    def _sync_job_status(self, *, force: bool = False) -> None:
        """Fire-and-forget progress update in the current event loop.

        Throttled unless ``force=True``: skipped while a write is in flight or
        within ``_min_write_interval_s`` of the last.
        """
        if self._stopped:
            return

        if not force:
            if self._inflight:
                return
            now = time.monotonic()
            if now - self._last_write_at < self._min_write_interval_s:
                return

        try:
            loop = asyncio.get_running_loop()
            self._inflight = True
            self._last_write_at = time.monotonic()
            t = loop.create_task(self._async_update())
            self._pending_tasks.add(t)

            def _on_done(task: asyncio.Task) -> None:
                self._pending_tasks.discard(task)
                self._inflight = False

            t.add_done_callback(_on_done)
        except RuntimeError:
            pass  # No event loop — skip the update

    async def drain_and_stop(self) -> None:
        """Wait for in-flight progress updates to finish, then prevent new ones.

        Call before the final status write, or a late update can overwrite
        ``completed`` with ``running``. Tasks are not cancelled: one cancelled
        mid-write leaves the session dirty.
        """
        self._stopped = True
        if self._pending_tasks:
            await asyncio.gather(*self._pending_tasks, return_exceptions=True)
        self._pending_tasks.clear()

    async def _async_update(self) -> None:
        completed, total = self._progress_counts()
        try:
            async with get_session(self._session_factory) as session:
                await update_job_status(
                    session,
                    self._job_id,
                    "running",
                    completed_pages=completed,
                    total_pages=total,
                    current_level=_PHASE_LEVELS.get(self._phase, 0),
                )
        except Exception as exc:
            # Lock contention is recoverable: the next write carries the counts.
            msg = str(exc)
            if "database is locked" in msg or "OperationalError" in type(exc).__name__:
                logger.debug(
                    "progress_update_skipped_locked",
                    job_id=self._job_id,
                    phase=self._phase,
                )
            else:
                logger.debug("progress_update_failed", job_id=self._job_id, exc_info=True)


def get_cancel_tokens(app_state: Any) -> dict[str, CancellationToken]:
    """Per-job cancellation tokens, keyed by job id (created on demand)."""
    tokens = getattr(app_state, "job_cancel_tokens", None)
    if tokens is None:
        tokens = {}
        app_state.job_cancel_tokens = tokens
    return tokens


@dataclass(frozen=True)
class _JobSpec:
    """What a job row and its repository ask for, read in one session."""

    job_id: str
    repo_id: str
    repo_path: str
    config: dict
    mode: str
    exclude_patterns: list[str]
    wiki_style: str

    @property
    def is_full_resync(self) -> bool:
        return self.mode == "full_resync"

    @property
    def is_initial_index(self) -> bool:
        return self.mode == "initial_index"

    @property
    def is_index_only(self) -> bool:
        return self.mode == "index_only"


@dataclass
class _JobRun:
    """A started job plus the resources every step of it writes through."""

    spec: _JobSpec
    session_factory: Any
    fts: Any
    vector_store: Any
    llm_client: Any
    docs_skip_reason: str | None
    progress: JobProgressCallback
    start: float


@dataclass(frozen=True)
class _DocsPlan:
    """Which wiki an index job writes: model prose, templates, or none."""

    llm: bool
    deterministic: bool

    @classmethod
    def for_job(cls, spec: _JobSpec, llm_client: Any) -> _DocsPlan:
        want_docs = bool(spec.config.get("generate_docs", True))
        return cls(
            # LLM docs: an initial index or full resync with a provider configured.
            llm=(
                (spec.is_full_resync or spec.is_initial_index)
                and llm_client is not None
                and want_docs
            ),
            # Keyless first index: a template wiki, as `repowise init --index-only`
            # renders. Initial index only, so a keyless full_resync never
            # overwrites a model-written wiki with templates.
            deterministic=spec.is_initial_index and llm_client is None and want_docs,
        )

    @property
    def generate(self) -> bool:
        return self.llm or self.deterministic

    @property
    def pipeline_mode(self) -> OrchestratorMode:
        return OrchestratorMode.DETERMINISTIC if self.deterministic else OrchestratorMode.STANDARD

    @property
    def docs_mode(self) -> DocsMode:
        return "llm" if self.llm else "deterministic" if self.deterministic else "none"


async def execute_job(
    job_id: str,
    app_state: Any,
    session_factory_override: Any = None,
) -> None:
    """Execute a pending pipeline job in the background.

    The single entry point the endpoint starts with ``asyncio.create_task()``.
    Marks the job running, runs and persists the pipeline, then marks it
    ``completed``, ``failed`` or ``cancelled``.

    Job modes (``config_json.mode``): ``sync`` (default) indexes then
    regenerates only changed pages; ``full_resync`` regenerates all docs;
    ``initial_index`` is a first API-triggered index, also writing the
    baseline ``repowise init`` writes; ``index_only`` does no LLM work.

    In workspace mode, pass the per-repo session factory the route committed
    the job to as ``session_factory_override``, or the job is never found.
    """
    session_factory = session_factory_override or getattr(app_state, "session_factory", None)
    claim = asyncio.create_task(_claim_job(session_factory, job_id))
    try:
        job = await asyncio.shield(claim)
    except asyncio.CancelledError:
        # Let the transaction finish so cleanup knows whether this worker won
        # the claim. Shield cleanup too in case the caller cancels again.
        cleanup = asyncio.create_task(_cancel_committed_claim(claim, session_factory))
        await asyncio.shield(cleanup)
        raise
    if job is None:
        logger.info("job_not_pending", job_id=job_id)
        return
    await _execute_claimed_job(job, app_state, session_factory)


async def _claim_job(session_factory: Any, job_id: str) -> GenerationJob | None:
    try:
        async with get_session(session_factory) as session:
            return await claim_pending_job(session, job_id)
    except Exception:
        logger.exception("job_claim_failed", job_id=job_id)
        return None


async def _cancel_committed_claim(
    claim: asyncio.Task[GenerationJob | None], session_factory: Any
) -> None:
    job = await claim
    if job is None:
        return
    try:
        await _record_claim_cancellation(session_factory, job.id)
    except DBAPIError as exc:
        if not isinstance(exc, OperationalError) and not exc.connection_invalidated:
            raise
        logger.warning("job_claim_cancellation_retry", job_id=job.id)
        await _record_claim_cancellation(session_factory, job.id)


async def _record_claim_cancellation(session_factory: Any, job_id: str) -> None:
    async with get_session(session_factory) as session:
        await finish_job_if_status(
            session,
            job_id,
            expected_statuses=("running",),
            status="cancelled",
            reason="Worker cancelled",
        )


async def _execute_claimed_job(job: GenerationJob, app_state: Any, session_factory: Any) -> None:
    job_id = job.id
    start = time.monotonic()
    progress: JobProgressCallback | None = None
    # Only the claiming worker owns this token and the terminal status.
    cancel_token = CancellationToken()
    get_cancel_tokens(app_state)[job_id] = cancel_token
    set_active_token(cancel_token)

    try:
        spec = await _load_job_spec(session_factory, job)
        if spec is None:
            return
        fts = _resolve_job_fts(app_state, spec)
        vector_store = await _resolve_job_vector_store(app_state, spec)
        logger.info("job_started", job_id=job_id, repo_path=spec.repo_path, mode=spec.mode)
        llm_client, docs_skip_reason = _resolve_llm_client(spec)

        events = create_event_buffer(app_state, job_id)
        progress = JobProgressCallback(job_id, session_factory, events)
        run = _JobRun(
            spec=spec,
            session_factory=session_factory,
            fts=fts,
            vector_store=vector_store,
            llm_client=llm_client,
            docs_skip_reason=docs_skip_reason,
            progress=progress,
            start=start,
        )
        await _run_job_under_update_lock(run, app_state)

    except (PipelineCancelled, asyncio.CancelledError):
        # Record and swallow: nothing awaits a background task's result.
        logger.info("job_cancelled", job_id=job_id)
        await _finalize_job_status(
            app_state,
            session_factory,
            progress,
            job_id,
            status="cancelled",
            error_message="Cancelled by user" if cancel_token.cancelled else "Worker cancelled",
        )
    except Exception as exc:
        logger.exception("job_failed", job_id=job_id, error=redact_secrets(str(exc)))
        await _finalize_job_status(
            app_state, session_factory, progress, job_id, status="failed", **_failure_fields(exc)
        )
    finally:
        get_cancel_tokens(app_state).pop(job_id, None)
        if get_active_token() is cancel_token:
            set_active_token(None)


async def _load_job_spec(session_factory: Any, job: GenerationJob) -> _JobSpec | None:
    """Read the repository and validate the claimed job's mode."""
    job_id = job.id
    async with get_session(session_factory) as session:
        repo = await get_repository(session, job.repository_id)
        if repo is None:
            logger.error("repo_not_found", job_id=job_id, repo_id=job.repository_id)
            await update_job_status(session, job_id, "failed", error_message="Repository not found")
            return None

        repo_path = repo.local_path
        config = json.loads(job.config_json) if job.config_json else {}
        mode = str(config.get("mode") or "sync")
        spec = _JobSpec(
            job_id=job_id,
            repo_id=repo.id,
            repo_path=repo_path,
            config=config,
            mode=mode,
            # Both resolved while ``repo`` is still session-attached.
            exclude_patterns=_repo_exclude_patterns(repo, repo_path),
            wiki_style=_repo_wiki_style(repo, repo_path),
        )
        if mode not in VALID_JOB_MODES:
            valid_str = ", ".join(sorted(VALID_JOB_MODES))
            raise ValueError(f"Invalid job mode '{mode}'. Expected one of: {valid_str}")

    return spec


def _resolve_job_fts(app_state: Any, spec: _JobSpec) -> Any:
    """The repository's own fulltext index, where search reads it.

    A repository without a registered index (single-repo serve) uses the primary one.
    A member with its own database whose index failed to open gets ``None``
    (no fulltext writes), not the primary's index, which holds other pages."""
    repo_fts = (getattr(app_state, "workspace_fts", None) or {}).get(spec.repo_id)
    if repo_fts is not None:
        return repo_fts
    if spec.repo_id in (getattr(app_state, "workspace_sessions", None) or {}):
        return None
    return app_state.fts


async def _resolve_job_vector_store(app_state: Any, spec: _JobSpec) -> Any:
    """The repository's own vector store, like its routed SQL session.

    The global store is only a fallback for a partially initialized app state."""
    from repowise.server.search_helpers import resolve_repo_vector_store

    vector_store = await resolve_repo_vector_store(
        app_state,
        spec.repo_id,
        repo_path=spec.repo_path,
        create=True,
    )
    if vector_store is None:
        vector_store = app_state.vector_store
    return vector_store


def _resolve_llm_client(spec: _JobSpec) -> tuple[Any, str | None]:
    """The job's chat provider, or ``None`` and why docs will be skipped.

    Index-only jobs never ask for one. Nor does a sync, which a webhook or the
    poll starts, when the only provider is a key nobody chose. A job whose
    provider cannot be built continues without it: ingestion and analysis still work.
    """
    if spec.is_index_only:
        return None, None
    try:
        from repowise.server.provider_config import get_chat_provider_instance

        # The repo id reaches the UI picker's per-repo choice, which a
        # path-only resolve would skip for auto-detection.
        client = get_chat_provider_instance(repo_path=spec.repo_path, repo_id=spec.repo_id)
        # Asked second: the call above moves a choice from the legacy store to config.yaml.
        if spec.mode == "sync" and not background_model_allowed(spec.repo_path):
            return None, None
        return client, None
    except Exception as exc:
        from repowise.core.extras import MissingExtraError

        logger.warning("no_provider_configured", error=redact_secrets(str(exc)))
        if isinstance(exc, MissingExtraError):
            return None, redact_secrets(str(exc))  # already names the install command
        return None, f"no provider configured: {redact_secrets(str(exc))}"


async def _run_scoped_generation(run: _JobRun) -> None:
    """`repowise generate` over HTTP: write an explicit subset of pages via
    the shared core engine, not a full re-index. `single_page` is the
    legacy per-page regenerate alias for the same path."""
    if run.llm_client is None:
        raise RuntimeError(
            run.docs_skip_reason or "No LLM provider is configured for this repository."
        )
    spec = run.spec
    await _run_generate_job(
        job_id=spec.job_id,
        repo_id=spec.repo_id,
        repo_path=Path(spec.repo_path),
        config=spec.config,
        session_factory=run.session_factory,
        provider=run.llm_client,
        vector_store=run.vector_store,
        fts=run.fts,
        progress=run.progress,
        exclude_patterns=spec.exclude_patterns or [],
        wiki_style=spec.wiki_style,
        start=run.start,
    )


def _refuse_older_analyzer(repo_path: Path) -> None:
    """Fail the job before it writes health rows older than the stored ones."""
    from repowise.core.analysis.health import HEALTH_ANALYZER_VERSION

    stored = newer_health_analyzer(repo_path)
    if stored is not None:
        raise RuntimeError(
            f"The index holds health scores from analyzer version {stored}, newer "
            f"than this server's {HEALTH_ANALYZER_VERSION}. Restart `repowise serve` "
            "to load the upgraded package."
        )


async def _run_job_under_update_lock(run: _JobRun, app_state: Any) -> None:
    """Serialize index and generation writers with the repository's CLI writers."""
    repo_path = Path(run.spec.repo_path)
    head = await asyncio.to_thread(_read_head_sha, repo_path)
    # Acquired and released without an await, so a cancel cannot leak the lock.
    owner = try_acquire_update_lock(repo_path, head)
    if owner is not None:
        # The holder's run advances the baseline; nothing failed here.
        await _finalize_job_status(
            app_state,
            run.session_factory,
            run.progress,
            run.spec.job_id,
            status="cancelled",
            error_message=(
                f"Another repowise update, sync or generation (pid {owner.get('pid')}) is "
                "running on this repository, so this job did not run."
            ),
        )
        return
    try:
        scoped_generation = run.spec.mode in ("generate", "single_page")
        if not scoped_generation:
            await asyncio.to_thread(_refuse_older_analyzer, repo_path)
            # A checkout the server owns moves to its remote head first; any
            # other checkout is indexed as it stands.
            await asyncio.to_thread(sync_managed_checkout, repo_path)
        await _recover_job_decision_vectors(run)
        if scoped_generation:
            await _run_scoped_generation(run)
        else:
            await _run_locked_index_job(run, app_state)
    finally:
        release_update_lock(repo_path)


async def _recover_job_decision_vectors(run: _JobRun) -> None:
    from repowise.core.persistence.decision_id_migration import recover_decision_vector_undo
    from repowise.core.persistence.vector_store.numpy_store import NumpyVectorStore

    store = run.vector_store
    if isinstance(store, NumpyVectorStore) and store.decision_rekey_pending():
        async with get_session(run.session_factory) as session:
            await recover_decision_vector_undo(session, run.spec.repo_id, store)


async def _run_locked_index_job(run: _JobRun, app_state: Any) -> None:
    """Index the repository, persist everything, and record the outcome."""
    spec = run.spec
    docs = _DocsPlan.for_job(spec, run.llm_client)
    if not docs.generate:
        owed = await owed_wiki_rebuild(Path(spec.repo_path), run.session_factory)
        if owed:
            how = "Run a full resync" if run.llm_client else "Run `repowise update` in the checkout"
            run.progress.on_message("warning", f"{owed} {how} to rebuild this wiki.")
    head = await asyncio.to_thread(_read_head_sha, Path(spec.repo_path))
    result = await _run_index_pipeline(run, docs)
    incremental_pages, gone = await _sync_incremental_pages(run, result, head)
    # Check again at the persistence boundary after the pipeline's read phase.
    await asyncio.to_thread(_refuse_older_analyzer, Path(spec.repo_path))
    swept_page_ids = await _persist_index_result(run, result, incremental_pages, gone=gone)

    all_pages = (result.generated_pages or []) + incremental_pages
    sections = getattr(result, "document_section_pages", None) or []
    await _refresh_fts(run.fts, run.spec.repo_id, swept_page_ids, all_pages, sections)
    await embed_section_pages(run.vector_store, sections)
    await refresh_planner_stats(run.session_factory.kw["bind"])
    await publish_index_persistence(spec.repo_id, Path(spec.repo_path))

    # Stop progress updates first, so none overwrites "completed".
    await run.progress.drain_and_stop()

    elapsed = time.monotonic() - run.start
    pages_generated = await _record_index_completion(run, docs, result, all_pages, elapsed)
    await _write_index_state(
        run,
        docs,
        head=head,
        total_pages=len(all_pages),
        health_rescored=getattr(result, "health_report", None) is not None,
        wiki_rewritten=docs.llm and bool(all_pages) and not count_stub_fallbacks(all_pages),
    )
    await _refresh_repo_contracts(Path(spec.repo_path), spec.job_id)
    await _reload_cross_repo_enricher(app_state, spec.job_id)
    # The area rollup and the coupling fold are read on the first dashboard
    # load after an index; fold them here, in the job's own task, instead.
    await warm_area_model(run.session_factory, spec.repo_id)
    await warm_coupling_model(run.session_factory, spec.repo_id)

    logger.info(
        "job_completed",
        job_id=spec.job_id,
        elapsed=round(elapsed, 1),
        files=result.file_count,
        symbols=result.symbol_count,
        pages=pages_generated,
    )


async def _run_index_pipeline(run: _JobRun, docs: _DocsPlan) -> Any:
    spec = run.spec
    if spec.is_initial_index:
        # First index of an API-registered repo: make sure the repo-local
        # data directory exists before the pipeline writes artifacts.
        create_repowise_dir(spec.repo_path)
        if docs.deterministic:
            run.progress.on_message(
                "info",
                "No LLM provider configured; rendering a template wiki from the "
                "code's structure (no model, no cost). Configure a provider and "
                "run a full resync to write the wiki with a model.",
            )

    return await run_pipeline(
        Path(spec.repo_path),
        generate_docs=docs.generate,
        llm_client=run.llm_client,
        vector_store=run.vector_store,
        progress=run.progress,
        exclude_patterns=spec.exclude_patterns or None,
        wiki_style=spec.wiki_style,
        mode=docs.pipeline_mode,
    )


async def _sync_incremental_pages(
    run: _JobRun, result: Any, head: str | None
) -> tuple[list, set[str]]:
    """Incremental page regeneration for sync mode.

    Sync indexes without docs, then regenerates only the pages affected by
    recent changes.
    """
    spec = run.spec
    if spec.mode != "sync":
        return [], set()

    from git.exc import BadName, GitError

    from repowise.core.pipeline.persist.tombstones import gone_file_paths

    try:
        changes = await asyncio.to_thread(
            _read_sync_changes, Path(spec.repo_path), spec.config, head
        )
    except (BadName, GitError, OSError, ValueError) as exc:
        logger.warning("sync_change_detection_failed", error=redact_secrets(str(exc)))
        return [], set()
    gone = gone_file_paths(changes.file_diffs)
    if run.llm_client is None:
        return [], gone
    # The vector store re-embeds re-rendered pages; prior pages let an
    # unchanged prompt reuse its page instead of re-billing.
    from repowise.core.persistence import load_prior_pages

    async with get_session(run.session_factory) as session:
        prior_pages = await load_prior_pages(session, spec.repo_id)
    pages = await _incremental_page_regen(
        Path(spec.repo_path),
        result,
        run.llm_client,
        spec.config,
        run.progress,
        repo_wiki_style=spec.wiki_style,
        head=head,
        vector_store=run.vector_store,
        prior_pages=prior_pages,
        session_factory=run.session_factory,
        repo_id=spec.repo_id,
        changes=changes,
    )
    return pages, gone


async def _persist_index_result(
    run: _JobRun, result: Any, incremental_pages: list, *, gone: set[str] | None = None
) -> Any:
    """Write the pipeline result and any regenerated pages; return the swept page ids."""
    repo_id = run.spec.repo_id
    async with get_session(run.session_factory) as session:
        swept_page_ids = await persist_pipeline_result(
            result, session, repo_id, progress=run.progress
        )

        if incremental_pages:
            from repowise.core.generation.related_pages import file_import_edges
            from repowise.core.persistence import upsert_pages_from_generated
            from repowise.core.persistence.crud import backfill_related_pages

            await upsert_pages_from_generated(session, incremental_pages, repo_id)

            # These pages land after persist_pipeline_result linked the wiki and
            # rebuilt the tree: they know the links of their own run only and
            # carry no placement, so do both again.
            await backfill_related_pages(
                session,
                repo_id,
                import_edges=file_import_edges(result.graph_builder),
                pagerank=result.graph_builder.pagerank(),
            )
            from repowise.core.pipeline.page_tree_sync import rebuild_page_tree

            await rebuild_page_tree(session, repo_id)

        if gone:
            from repowise.core.pipeline.persist.tombstones import mark_pages_naming_gone_files

            await mark_pages_naming_gone_files(session, repo_id, gone)

        # Every store is final: the views the overview and dashboard read.
        from repowise.core.persistence.crud.analysis.actions import write_read_snapshots

        await write_read_snapshots(session, repo_id)

        # Vector deletes before the SQL commit: a separate store, so no lock
        # conflict, and the idempotent delete keeps the durable commit last.
        if swept_page_ids and run.vector_store is not None:
            await run.vector_store.delete_many(swept_page_ids)
    return swept_page_ids


async def _refresh_fts(
    fts: Any, repo_id: str, swept_page_ids: Any, pages: list, section_pages: list | None = None
) -> None:
    """FTS writes, after the session closes: the index can share its SQLite
    file, whose write lock the session would hold."""
    if fts is None:
        return
    fts = fts.for_repository(repo_id)
    if swept_page_ids:
        await fts.delete_many(swept_page_ids)
    await fts.index_pages(pages)
    if section_pages:
        await fts.index_many(section_fts_rows(section_pages))


def _provider_failed_to_load(run: _JobRun) -> bool:
    """Docs were skipped although a provider is configured for the repo.

    A repo with no provider at all is keyless on purpose, and a keyless first
    index writes templates by design; neither skip is a problem to report.
    """
    spec = run.spec
    if run.docs_skip_reason is None or spec.is_initial_index:
        return False
    try:
        from repowise.server.provider_config import get_active_provider

        provider_id, _ = get_active_provider(repo_id=spec.repo_id, repo_path=spec.repo_path)
    except Exception:
        # Best-effort reporting: an unreadable provider config must not fail
        # a job that already finished its work.
        logger.debug("provider_config_unreadable", job_id=spec.job_id, exc_info=True)
        return False
    return provider_id is not None


async def _record_index_completion(
    run: _JobRun, docs: _DocsPlan, result: Any, all_pages: list, elapsed: float
) -> int:
    """Mark the job completed with its run summary; return the pages generated.

    ``docs_mode`` says who wrote the docs this run, so a client can call a run
    with no model an index rather than a generation.
    """
    pages_generated = len(all_pages)
    # Stubs from failed provider calls count as failed, or an outage reads
    # as a clean run.
    stub_fallbacks = count_stub_fallbacks(all_pages)
    async with get_session(run.session_factory) as session:
        await _complete_job_row(
            session,
            run.spec.job_id,
            run.spec.config,
            {
                "total_input_tokens": sum(p.input_tokens for p in all_pages),
                "total_output_tokens": sum(p.output_tokens for p in all_pages),
                "elapsed_seconds": round(elapsed, 1),
                "file_count": result.file_count,
                "symbol_count": result.symbol_count,
                "pages_generated": pages_generated,
                "docs_mode": docs.docs_mode,
                "provider_issue": _provider_issue(
                    all_pages, docs_skipped=_provider_failed_to_load(run)
                ),
            },
            completed_pages=(
                pages_generated - stub_fallbacks if pages_generated else result.file_count
            ),
            failed_pages=stub_fallbacks,
            total_pages=pages_generated if pages_generated else result.file_count,
        )
    return pages_generated


async def _write_index_state(
    run: _JobRun,
    docs: _DocsPlan,
    *,
    head: str | None,
    total_pages: int,
    health_rescored: bool | None = None,
    wiki_rewritten: bool = False,
) -> None:
    """Update state.json so CLI incremental updates know the new baseline.

    An initial index also persists the full baseline (docs flags, run
    mode, config) that `repowise init` would have written. A run that
    rescored health stamps the analyzer version its rows came from.
    """
    spec = run.spec
    try:
        if spec.is_initial_index:
            await asyncio.to_thread(
                _persist_initial_index_state,
                Path(spec.repo_path),
                head=head,
                llm_client=run.llm_client,
                docs_mode=docs.docs_mode,
                docs_skip_reason=run.docs_skip_reason,
                total_pages=total_pages,
                wiki_style=spec.wiki_style,
                exclude_patterns=spec.exclude_patterns,
                health_rescored=health_rescored,
            )
        else:
            await asyncio.to_thread(
                _stamp_last_sync_commit,
                Path(spec.repo_path),
                head,
                health_rescored=health_rescored,
                wiki_rewritten=wiki_rewritten,
            )
    except Exception:
        logger.debug("state_json_update_failed", job_id=spec.job_id, exc_info=True)


async def _refresh_repo_contracts(repo_path: Path, job_id: str) -> None:
    """Re-read the repo's own contracts, as the CLI's update does. Best-effort."""
    from repowise.core.workspace.config import in_repo_contracts
    from repowise.core.workspace.repo_contracts import (
        drop_repo_contracts,
        run_repo_contract_extraction,
    )

    try:
        keeps = await asyncio.to_thread(in_repo_contracts, repo_path)
        if keeps:
            await run_repo_contract_extraction(repo_path)
        elif keeps is False:
            await asyncio.to_thread(drop_repo_contracts, repo_path)
    except Exception:
        logger.warning("repo_contracts_failed", job_id=job_id, exc_info=True)


async def _reload_cross_repo_enricher(app_state: Any, job_id: str) -> None:
    """Hot-reload cross-repo enricher if available (workspace mode)."""
    try:
        enricher = getattr(app_state, "cross_repo_enricher", None)
        if enricher is not None and hasattr(enricher, "reload"):
            from repowise.server.mcp_server._enrichment import reload_enricher

            await reload_enricher(enricher, getattr(app_state, "repo_registry", None))
    except Exception:
        logger.debug("enricher_reload_failed", job_id=job_id, exc_info=True)
