"""Decision lanes a run without a model skipped, and the later run that fills them.

PRs, git history and code comments produce decisions only through a model, so a
keyless or ``--no-prose`` index records them as pending in ``state.json``. The
first run that has a model (``generate``, ``update --full``) runs exactly those
lanes through the index's own extraction entry point and clears them.
"""

from __future__ import annotations

import types
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: ``state.json`` key holding the lanes still waiting on a model.
PENDING_DECISION_LANES_KEY = "decision_lanes_pending"

#: ``state.json`` key holding the fingerprint of what a model last read for decisions.
DECISIONS_READ_KEY = "decisions_read"

#: Words for each source a model reads, in the order they are named to a user.
_LANE_WORDS: tuple[tuple[str, str], ...] = (
    ("pr", "PRs"),
    ("git_archaeology", "history"),
    ("comment", "comments"),
    ("inline_marker", "code markers"),
    ("adr", "ADR files"),
    ("session", "agent sessions"),
)

#: Pseudo page type the cost estimator prices one decision-extraction call as.
DECISION_CALL_TYPE = "decision_call"


def lanes_needing_model(repo_path: Path) -> tuple[str, ...]:
    """Enabled index sources that produce nothing without a model."""
    from repowise.core.analysis.decisions.policy import INDEX_SOURCE_KEYS, resolve_policy
    from repowise.core.repo_config import load_repo_config

    policy = resolve_policy(load_repo_config(repo_path)).policy
    return tuple(
        rt.key
        for rt in policy.runtime(provider_available=False)
        if rt.key in INDEX_SOURCE_KEYS and rt.status == "skipped_no_provider"
    )


def set_pending_decision_lanes(state: dict[str, Any], lanes: tuple[str, ...] | list[str]) -> None:
    """Store *lanes* as pending; an empty set removes the key."""
    if lanes:
        state[PENDING_DECISION_LANES_KEY] = list(lanes)
    else:
        state.pop(PENDING_DECISION_LANES_KEY, None)


def record_decision_lanes(
    state: dict[str, Any], repo_path: Path, report: Any, *, ran_with_model: bool
) -> None:
    """After a full extraction: pending is every model-only lane.

    With a model only those *report* names as failed, so a later run retries them.
    """
    lanes = lanes_needing_model(repo_path)
    if ran_with_model:
        failures = getattr(report, "failures", None) or {}
        lanes = tuple(lane for lane in lanes if lane in failures)
    set_pending_decision_lanes(state, lanes)


def pending_decision_lanes(state: Mapping[str, Any], repo_path: Path) -> tuple[str, ...]:
    """Pending lanes the repo's current decision policy still wants run."""
    stored = state.get(PENDING_DECISION_LANES_KEY)
    if not isinstance(stored, list) or not stored:
        return ()
    wanted = set(lanes_needing_model(repo_path))
    return tuple(key for key, _ in _LANE_WORDS if key in stored and key in wanted)


def lanes_label(lanes: tuple[str, ...] | list[str]) -> str:
    """``PRs, history and comments`` for the named lanes."""
    words = [word for key, word in _LANE_WORDS if key in lanes]
    if len(words) <= 1:
        return "".join(words)
    return f"{', '.join(words[:-1])} and {words[-1]}"


@dataclass(frozen=True)
class DecisionLanePlan:
    """The lanes a run will fill and the model calls they will make."""

    lanes: tuple[str, ...]
    calls: int

    def cost_plan(self) -> Any:
        from repowise.core.cost_estimator import PageTypePlan

        return PageTypePlan(page_type=DECISION_CALL_TYPE, count=self.calls, level=0)


def _extractor(repo_path: Path, inputs: Any, provider: Any = None) -> Any:
    from repowise.core.analysis.decision_extractor import DecisionExtractor
    from repowise.core.analysis.decisions.policy import resolve_policy
    from repowise.core.repo_config import load_repo_config

    return DecisionExtractor(
        repo_path=repo_path,
        provider=provider,
        graph=inputs.graph_builder.graph(),
        git_meta_map=inputs.git_meta_map,
        parsed_files=inputs.parsed_files,
        source_map=inputs.source_map,
        policy=resolve_policy(load_repo_config(repo_path)).policy,
    )


def plan_decision_lanes(
    state: Mapping[str, Any], repo_path: Path, inputs: Any
) -> DecisionLanePlan | None:
    """The pending lanes and their call count, or ``None`` when nothing is pending.

    *inputs* carries ``graph_builder``, ``git_meta_map``, ``parsed_files`` and
    ``source_map`` (a rehydrated repo).
    """
    lanes = pending_decision_lanes(state, repo_path)
    if not lanes:
        return None
    return DecisionLanePlan(lanes, _extractor(repo_path, inputs).planned_model_calls(lanes))


@dataclass(frozen=True)
class IndexDecisions:
    """What a whole extraction with a model reads: its price, and a hash of its input."""

    #: ``None`` when no enabled source has anything for a model.
    plan: DecisionLanePlan | None
    fingerprint: str


def plan_index_decisions(repo_path: Path, inputs: Any) -> IndexDecisions:
    """Plan the extraction an index runs. *inputs* as for :func:`plan_decision_lanes`."""
    from repowise.core.analysis.decisions.policy import resolve_policy
    from repowise.core.cost_estimator.heuristics import _TOKEN_HEURISTICS
    from repowise.core.repo_config import load_repo_config
    from repowise.core.sessions.miners.decisions import MAX_SESSION_CALLS

    policy = resolve_policy(load_repo_config(repo_path)).policy
    extractor = _extractor(repo_path, inputs)
    calls = {
        key: extractor.planned_model_calls((key,))
        for key in policy.enabled_index_sources()
        if policy.llm_allowed(key)
    }
    # The transcripts are not read yet, so these are ceilings. Discovery makes one
    # call, of up to its own token budget: count it as the calls that would fill.
    if policy.llm_allowed("session"):
        calls["session"] = MAX_SESSION_CALLS
    if policy.llm_allowed("session_discovery"):
        per_call = _TOKEN_HEURISTICS[DECISION_CALL_TYPE][0]
        extra = -(-policy.discovery.max_input_tokens // per_call)
        calls["session"] = calls.get("session", 0) + extra
    lanes = tuple(key for key, count in calls.items() if count)
    plan = DecisionLanePlan(lanes, sum(calls.values())) if lanes else None
    return IndexDecisions(plan, extractor.input_fingerprint())


def record_decisions_read(state: dict[str, Any], fingerprint: str | None) -> None:
    """Stamp what a model read this run; ``None`` (it read nothing) removes the stamp."""
    if fingerprint is None:
        state.pop(DECISIONS_READ_KEY, None)
    else:
        state[DECISIONS_READ_KEY] = fingerprint


async def planned_lane_calls(session: Any, repo_id: str, repo_path: Path) -> int:
    """The model calls :func:`plan_decision_lanes` plans for ``generate``, from the store alone.

    The planner reads only the graph and git history, both stored, so this
    skips the re-parse ``generate`` runs first and still plans the same calls.
    """
    import asyncio

    from repowise.core.pipeline.resume.rehydrate import rehydrate_git_meta_map
    from repowise.core.pipeline.upgrade import rehydrate_graph_builder
    from repowise.core.workspace.update.state import read_repo_state

    state = read_repo_state(repo_path)
    lanes = pending_decision_lanes(state, repo_path)
    if not lanes:
        return 0
    key = {"commit": state.get("last_sync_commit"), "lanes": list(lanes)}
    cached = _cached_lane_calls(repo_path, key)
    if cached is not None:
        return cached
    try:
        graph_builder = await rehydrate_graph_builder(session, repo_id, repo_path)
    except ValueError:
        # No stored graph: nothing generate could run the lanes against either.
        return 0
    inputs = types.SimpleNamespace(
        graph_builder=graph_builder,
        git_meta_map=await rehydrate_git_meta_map(session, repo_id),
        parsed_files=None,
        source_map=None,
    )
    # Centrality and file reads: off the loop, since the MCP server calls this.
    plan = await asyncio.to_thread(plan_decision_lanes, state, repo_path, inputs)
    calls = plan.calls if plan else 0
    _store_lane_calls(repo_path, key, calls)
    return calls


#: Planned lane calls for one indexed commit, beside ``state.json``.
_LANE_CALLS_CACHE = "decision_lane_calls.json"


def _cached_lane_calls(repo_path: Path, key: dict[str, Any]) -> int | None:
    """The count stored for *key*, or ``None`` when absent, unreadable or for another key.

    Planning loads the whole stored graph, tens of seconds on a large repo, and
    ``status``, ``doctor``, the MCP reply and the providers route all ask for
    the same number. It only moves when the index does, so the indexed commit
    and the pending lanes key it. Ceiling: the first reader after an index
    still pays once; planning at index time would lift that.
    """
    import json

    try:
        data = json.loads((repo_path / ".repowise" / _LANE_CALLS_CACHE).read_text("utf-8"))
        if data.get("key") == key and isinstance(data.get("calls"), int):
            return data["calls"]
    except (OSError, ValueError, AttributeError):
        pass
    return None


def _store_lane_calls(repo_path: Path, key: dict[str, Any], calls: int) -> None:
    import contextlib
    import json

    from repowise.core.fsutils import atomic_write_text

    directory = repo_path / ".repowise"
    if not key["commit"] or not directory.is_dir():
        return
    # A read-only store just plans again next time.
    with contextlib.suppress(OSError):
        atomic_write_text(directory / _LANE_CALLS_CACHE, json.dumps({"key": key, "calls": calls}))


@dataclass(frozen=True)
class DecisionLaneOutcome:
    """What a lane run found, and the lanes still pending after it."""

    found: int
    still_pending: tuple[str, ...]


async def run_decision_lanes(
    session_factory: Any,
    repo_id: str,
    repo_path: Path,
    plan: DecisionLanePlan,
    *,
    provider: Any,
    inputs: Any,
    vector_store: Any = None,
) -> DecisionLaneOutcome:
    """Run the planned lanes with *provider*, persist what they find.

    A lane that failed stays pending so the next model run retries it; one that
    ran and found nothing is done.
    """
    from repowise.core.persistence import get_session
    from repowise.core.pipeline.persist import persist_analysis
    from repowise.core.pipeline.phases.analysis import _run_decision_extraction

    report = await _run_decision_extraction(
        repo_path,
        llm_client=provider,
        graph_builder=inputs.graph_builder,
        git_meta_map=inputs.git_meta_map,
        parsed_files=inputs.parsed_files,
        source_map=inputs.source_map,
        progress=None,
        only_sources=plan.lanes,
    )
    if report is None:
        return DecisionLaneOutcome(found=0, still_pending=plan.lanes)
    failures = getattr(report, "failures", None) or {}
    # Only the decision fields: the other analyses were not rerun.
    result = types.SimpleNamespace(
        decision_report=report,
        dead_code_report=None,
        doc_drift_report=None,
        health_report=None,
        vector_store=vector_store,
        git_metadata_list=list(inputs.git_meta_map.values()),
        repo_path=repo_path,
    )
    async with get_session(session_factory) as session:
        await persist_analysis(result, session, repo_id)
    return DecisionLaneOutcome(
        found=len(report.decisions),
        still_pending=tuple(lane for lane in plan.lanes if lane in failures),
    )
