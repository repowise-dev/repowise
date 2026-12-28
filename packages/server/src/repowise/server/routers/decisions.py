"""/api/repos/{repo_id}/decisions — Architectural decision record endpoints."""

from __future__ import annotations

import contextlib
from dataclasses import replace
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.decisions.lifecycle import (
    AGREEMENT_KIND,
    ARCHITECTURAL_KIND,
    HISTORY_CURRENCIES,
    RETIRED_STATUSES,
    is_governing,
)
from repowise.core.analysis.decisions.provenance import holds_private_text
from repowise.core.analysis.decisions.review_queue import ReviewSignals, review_queue_order
from repowise.core.persistence import crud, decision_graph
from repowise.core.persistence.crud.decision_digest import recent_decisions
from repowise.core.persistence.crud.decision_health import decision_hotspot_files
from repowise.core.persistence.crud.decision_private import servable_rows
from repowise.core.persistence.crud.issue_links import decision_issues
from repowise.core.persistence.models import DecisionEvidence, DecisionRecord
from repowise.core.sessions.deliveries import decision_deliveries
from repowise.server.auth import LOCAL_PRINCIPAL, Principal
from repowise.server.deps import get_db_session, verify_api_key
from repowise.server.routers._local_git import local_repo_path
from repowise.server.schemas import (
    DecisionCodeEdge,
    DecisionCountsResponse,
    DecisionCreate,
    DecisionDiscoveryBudget,
    DecisionEvidenceListResponse,
    DecisionEvidenceResponse,
    DecisionGraphEdge,
    DecisionGraphNode,
    DecisionGraphResponse,
    DecisionHealthResponse,
    DecisionLaneCountsResponse,
    DecisionLineageEntry,
    DecisionLineageResponse,
    DecisionPinUpdate,
    DecisionRecentInfo,
    DecisionRecordResponse,
    DecisionSettings,
    DecisionSettingsUpdate,
    DecisionSourceState,
    DecisionStatusUpdate,
)
from repowise.server.schemas.decisions import (
    DecisionAgentPromptResponse,
    DecisionLinkedIssue,
    EvidencePreview,
)

router = APIRouter(
    tags=["decisions"],
    dependencies=[Depends(verify_api_key)],
)


def _accepter(principal: Principal | None) -> str:
    # Authentication kind describes a credential, not whether its holder is an agent.
    return principal.id if principal is not None and principal != LOCAL_PRINCIPAL else "web"


def _attach_signature(item: DecisionRecordResponse, signature) -> None:
    """Copy who signed onto a response row. A candidate is left null."""
    if signature is None:
        return
    item.accepter = signature.accepter or signature.artifact
    item.accepter_kind = signature.kind
    item.accepter_session = signature.session


async def _one_with_signature(session, repo_id: str, rec) -> DecisionRecordResponse:
    """One record, carrying its authority and who signed it.

    Both, never one: a consumer reading a null ``currency`` as "candidate"
    would otherwise call an accepted decision one and find a signature on it.
    """
    item = DecisionRecordResponse.from_orm(rec)
    item.currency = await crud.current_currency(session, rec)
    signatures = await crud.decision_signatures(session, repo_id, [rec])
    _attach_signature(item, signatures.get(rec.id))
    item.pinned = rec.id in await crud.pinned_decision_ids(session, repo_id)
    return item


def _in_lane(currency: str | None, lane: str) -> bool:
    """Whether a record at *currency* belongs in review lane *lane*.

    ``None`` means no acceptance row, which is the whole definition of a
    candidate. The accept/candidate half of this is pushed into SQL by
    ``list_decisions(accepted=...)``; only the currency, which comes from the
    record's scope and staleness rather than from the acceptance row, is
    resolved here.
    """
    if lane == "candidates":
        return currency is None
    if lane == "in_force":
        return currency is not None and currency not in HISTORY_CURRENCIES
    if lane == "governing":
        return currency is not None and is_governing(currency)
    if lane == "history":
        return currency in HISTORY_CURRENCIES
    return currency == lane


#: How many accepted records a currency-derived lane scans before paging in
#: Python. Matches the endpoint's own ``limit`` ceiling: past it the lane would
#: need the currency in SQL, which the derivation cannot give it.
_LANE_SCAN_CAP = 500


async def _with_pinned(
    session: AsyncSession, decisions: list, pinned: set[str], source: str | None
) -> list:
    """*decisions* plus any pinned record the scan window cut, so pinned rows always lead."""
    missing = pinned - {d.id for d in decisions}
    if not missing:
        return decisions
    q = select(DecisionRecord).where(
        DecisionRecord.id.in_(sorted(missing)), await servable_rows(session)
    )
    if source:
        q = q.where(DecisionRecord.source == source)
    return [*decisions, *(await session.execute(q)).scalars()]


def _pinned_first(decisions: list, pinned: set[str]) -> list:
    """*decisions* with the pinned ones first, each group in the order it came."""
    return sorted(decisions, key=lambda d: d.id not in pinned)


def _page_of_lane(
    decisions: list, currencies: dict, lane: str, page: slice, pinned: set[str]
) -> list:
    """The records of *decisions* in *lane*, pinned first, cut to *page*.

    ``candidates`` was already paged in SQL, and holds nothing pinned. Every
    other lane was over-fetched because its currency is derived, so its page
    is cut here.
    """
    in_lane = [d for d in decisions if _in_lane(currencies.get(d.id), lane)]
    if lane == "candidates":
        return in_lane
    return _pinned_first(in_lane, pinned)[page]


def _scan_window(
    lane: str | None, review: bool, limit: int, offset: int
) -> tuple[int | None, int]:
    """The ``(limit, offset)`` to read before the lane is filtered and paged.

    The review order reads hotspot and contract signals SQL does not hold, so
    it ranks the whole lane and pages after: ranking one page would put the
    most urgent record of page two below the least urgent of page one. A
    currency-derived lane over-fetches the accepted set for the same reason.
    """
    if review:
        return None, 0
    if lane is not None and lane != "candidates":
        return max(_LANE_SCAN_CAP, offset + limit), 0
    return limit, offset


async def _review_page(
    session, repo_id: str, decisions: list, currencies: dict, lane, page: slice, pinned: set[str]
):
    """*page* of *lane* in review order, pinned first, with every row's hotspot files read."""
    if lane is not None:
        decisions = [d for d in decisions if _in_lane(currencies.get(d.id), lane)]
    hot = await decision_hotspot_files(session, repo_id, decisions)
    ordered = review_queue_order(decisions, lambda d: _review_signals(d, hot))
    return _pinned_first(ordered, pinned)[page], hot


def _review_signals(record, hot: dict[str, list[str]]) -> ReviewSignals:
    """What the review order reads about *record*."""
    return ReviewSignals(
        acceptable=not crud.record_blockers(record),
        hot_files=len(hot.get(record.id, ())),
        staleness=record.staleness_score or 0.0,
        confidence=record.confidence or 0.0,
        created_at=record.created_at,
    )


async def _attach_deliveries(
    session: AsyncSession, repo_id: str, items: list[DecisionRecordResponse]
) -> None:
    """Give each row how often agents were shown it; left null without a readable ledger."""
    if not items:
        return
    repo = await crud.get_repository(session, repo_id)
    delivered = await decision_deliveries(
        session, repo.local_path if repo else None, [item.id for item in items]
    )
    if delivered is None:
        return
    for item in items:
        item.delivered_count = delivered[item.id].count
        item.last_delivered_at = delivered[item.id].last_at


async def _attach_evidence(session: AsyncSession, items: list[DecisionRecordResponse]) -> None:
    """Give each row its evidence count and its top-ranked quote as a preview."""
    if not items:
        return
    rows = (
        await session.execute(
            select(DecisionEvidence)
            .where(
                DecisionEvidence.decision_id.in_([item.id for item in items]),
                await servable_rows(session, DecisionEvidence),
            )
            .order_by(
                DecisionEvidence.source_rank.desc(),
                DecisionEvidence.confidence.desc(),
            )
        )
    ).scalars()
    counts: dict[str, int] = {}
    best: dict[str, DecisionEvidence] = {}
    for ev in rows:
        counts[ev.decision_id] = counts.get(ev.decision_id, 0) + 1
        # Rows arrive best-first, so the first row per decision wins.
        best.setdefault(ev.decision_id, ev)
    for item in items:
        item.evidence_count = counts.get(item.id, 0)
        top = best.get(item.id)
        if top is not None and top.source_quote:
            item.evidence_preview = EvidencePreview(
                source=top.source,
                source_quote=top.source_quote,
                verification=top.verification,
                evidence_file=top.evidence_file,
                evidence_line=top.evidence_line,
            )


@router.get(
    "/api/repos/{repo_id}/decisions",
    response_model=list[DecisionRecordResponse],
)
async def list_decisions(
    repo_id: str,
    status: str | None = Query(None, description="Filter by status"),
    source: str | None = Query(None, description="Filter by source"),
    tag: str | None = Query(None, description="Filter by tag"),
    module: str | None = Query(None, description="Filter by module path"),
    include_proposed: bool = Query(True),
    lane: str | None = Query(
        None,
        pattern="^(candidates|in_force|recent|governing|active|needs_review|uncheckable|history)$",
        description=(
            "Review lane. candidates: never accepted (background). in_force: "
            "accepted and not retired, pinned first. recent: put in force in the "
            "last week, newest first (only ``source`` narrows it). governing: accepted "
            "and still binding. "
            "history: accepted and withdrawn. Applied after the page is fetched, "
            "because the lane is a join and not a column."
        ),
    ),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    sort: str = Query(
        "priority",
        pattern="^(priority|recent|review)$",
        description=(
            "priority: confirmed rules first, then likeliest proposals. recent: newest "
            "first. review: what most needs a person first (acceptable, hotspot files, "
            "scope changed), ranked over the whole lane before paging."
        ),
    ),
    session: AsyncSession = Depends(get_db_session),
) -> list[DecisionRecordResponse]:
    """List architectural decision records for a repository.

    Each row carries an ``evidence_preview`` (the top-ranked evidence row's
    verbatim quote) plus the total ``evidence_count``, so the table can show
    provenance without N+1 calls to the per-decision /evidence endpoint, and a
    ``currency`` naming what its acceptance currently amounts to. A row with no
    ``currency`` is a candidate: nobody has accepted it.

    Defaults to ``sort=priority``. Newest-first buried every confirmed
    decision under the unreviewed proposals the indexer had just mined, so
    page one was entirely machine guesses.
    """
    if lane == "recent":
        return await _recent_page(session, repo_id, source, slice(offset, offset + limit))
    # Acceptance is a SQL predicate, but every lane except ``candidates`` also
    # filters on a derived currency, so those over-fetch the accepted set (small,
    # since each acceptance is a human action) and are paged after derivation.
    review = sort == "review"
    scan_limit, scan_offset = _scan_window(lane, review, limit, offset)
    decisions = await crud.list_decisions(
        session,
        repo_id,
        status=status,
        source=source,
        tag=tag,
        module=module,
        include_proposed=include_proposed,
        accepted=None if lane is None else lane != "candidates",
        # History has to reach a decision that was accepted and then dismissed,
        # which carries a tombstone status the default listing hides.
        include_dismissed=lane == "history",
        limit=scan_limit,
        offset=scan_offset,
        sort="priority" if review else sort,
    )
    pinned = await crud.pinned_decision_ids(session, repo_id)
    if lane == "in_force" and not (status or tag or module):
        decisions = await _with_pinned(session, decisions, pinned, source)
    currencies = await crud.decision_currencies(session, repo_id, decisions)
    page = slice(offset, offset + limit)
    if review:
        decisions, hot = await _review_page(
            session, repo_id, decisions, currencies, lane, page, pinned
        )
    else:
        if lane is not None:
            decisions = _page_of_lane(decisions, currencies, lane, page, pinned)
        hot = await decision_hotspot_files(session, repo_id, decisions)
    return await _list_items(session, repo_id, decisions, currencies, hot, pinned)


async def _list_items(
    session: AsyncSession,
    repo_id: str,
    decisions: list,
    currencies: dict,
    hot: dict[str, list[str]],
    pinned: set[str],
) -> list[DecisionRecordResponse]:
    """List rows for *decisions*, each with its currency, signer, pin and evidence."""
    signatures = await crud.decision_signatures(session, repo_id, decisions)
    items = [DecisionRecordResponse.from_orm(d) for d in decisions]
    for item in items:
        item.currency = currencies.get(item.id)
        item.hotspot_files = hot.get(item.id, [])
        item.pinned = item.id in pinned
        _attach_signature(item, signatures.get(item.id))
    await _attach_evidence(session, items)
    await _attach_deliveries(session, repo_id, items)
    return items


async def _recent_page(
    session: AsyncSession, repo_id: str, source: str | None, page: slice
) -> list[DecisionRecordResponse]:
    """*page* of the decisions put in force in the last week, newest first.

    Each row carries ``recent``: when, who, and the commit it landed in.
    """
    recent, _total = await recent_decisions(session, repo_id)
    records = {
        r.id: r
        for r in (
            await session.execute(
                select(DecisionRecord).where(
                    DecisionRecord.id.in_([r.id for r in recent]), await servable_rows(session)
                )
            )
        ).scalars()
    }
    rows = [r for r in recent if r.id in records and (not source or records[r.id].source == source)]
    rows = rows[page]
    decisions = [records[r.id] for r in rows]
    currencies = await crud.decision_currencies(session, repo_id, decisions)
    hot = await decision_hotspot_files(session, repo_id, decisions)
    pinned = {r.id for r in rows if r.pinned}
    items = await _list_items(session, repo_id, decisions, currencies, hot, pinned)
    for item, row in zip(items, rows, strict=True):
        item.recent = DecisionRecentInfo(
            at=row.at,
            signer=row.signer,
            signer_kind=row.signer_kind,
            signer_session=row.signer_session,
            commit=row.commit,
            landed_on=row.landed_on,
        )
    return items


@router.get(
    "/api/repos/{repo_id}/decisions/health",
    response_model=DecisionHealthResponse,
)
async def decision_health(
    repo_id: str,
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Get decision health summary: stale, proposed, ungoverned hotspots."""
    summary = await crud.get_decision_health_summary(session, repo_id)
    return {
        "summary": summary["summary"],
        "stale_decisions": [DecisionRecordResponse.from_orm(d) for d in summary["stale_decisions"]],
        "proposed_awaiting_review": [
            DecisionRecordResponse.from_orm(d) for d in summary["proposed_awaiting_review"]
        ],
        "ungoverned_hotspots": summary["ungoverned_hotspots"],
    }


@router.get(
    "/api/repos/{repo_id}/decisions/counts",
    response_model=DecisionCountsResponse,
)
async def decision_counts(
    repo_id: str,
    source: str | None = Query(None, description="Filter by source"),
    tag: str | None = Query(None, description="Filter by tag"),
    module: str | None = Query(None, description="Filter by module path"),
    include_proposed: bool = Query(True),
    session: AsyncSession = Depends(get_db_session),
) -> DecisionCountsResponse:
    """Counts by status, as a grouped COUNT rather than a page of rows.

    Declared above ``/{decision_id}`` on purpose: FastAPI matches in
    declaration order, so a literal sub-path below it would be swallowed by
    the parameterised route and "counts" would be looked up as a decision id.
    """
    counts = await crud.count_decisions_by_status(
        session,
        repo_id,
        source=source,
        tag=tag,
        module=module,
        include_proposed=include_proposed,
    )
    return DecisionCountsResponse(
        total=counts["total"],
        active=counts["active"],
        proposed=counts["proposed"],
        superseded=counts["superseded"],
        deprecated=counts["deprecated"],
    )


@router.get(
    "/api/repos/{repo_id}/decisions/lane-counts",
    response_model=DecisionLaneCountsResponse,
)
async def decision_lane_counts(
    repo_id: str,
    session: AsyncSession = Depends(get_db_session),
) -> DecisionLaneCountsResponse:
    """Counts per review lane.

    Separate from ``/counts``, which groups the ``status`` column. That column
    is the projection kept in step for readers that predate the acceptance
    split, so its ``active`` and this endpoint's ``active`` are different
    questions: a record can be stored active and have no acceptance at all.
    A tab row must not be labelled from the other one's answer.

    Declared above ``/{decision_id}`` for the same reason ``/counts`` is:
    FastAPI matches in declaration order.
    """
    counts = await crud.count_decisions_by_lane(session, repo_id)
    _recent, recent_count = await recent_decisions(session, repo_id)
    return DecisionLaneCountsResponse(
        **counts,
        pinned=len(await crud.pinned_decision_ids(session, repo_id)),
        recent=recent_count,
    )


@router.get(
    "/api/repos/{repo_id}/decisions/agent-prompt",
    response_model=DecisionAgentPromptResponse,
)
async def decision_agent_prompt(
    repo_id: str,
    kind: Literal[
        "discover", "review_all", "add", "agreements", "review", "pin", "unpin", "veto", "edit"
    ] = Query("discover"),
    decision_id: str | None = Query(
        None, description="The record a review, pin, unpin, veto or edit prompt is about."
    ),
    session: AsyncSession = Depends(get_db_session),
) -> DecisionAgentPromptResponse:
    """A prompt for the reader's agent, the text the CLI prints for the same pass.

    ``discover`` names the background records on the busiest files for the
    agent to check, put in force or dismiss; ``review_all`` has it page through
    every background record the same way, empty when none is left; ``add`` has it record what nobody
    wrote down; ``agreements`` moves working agreements into CLAUDE.md. The
    rest are about one record, named by ``decision_id``: ``review`` checks a
    background record, ``pin`` / ``unpin`` mark one as law or not, ``veto``
    takes one out of force and ``edit`` replaces it with a corrected one.
    Declared above ``/{decision_id}`` for the same reason ``/counts`` is.
    """
    from repowise.core.agent_prompts.decisions import (
        RECORD_PROMPT_KINDS,
        decision_record_prompt,
    )
    from repowise.core.persistence.crud.decision_discovery import decision_prompt_for

    if kind in RECORD_PROMPT_KINDS:
        if not decision_id:
            raise HTTPException(status_code=400, detail=f"kind={kind} needs a decision_id")
        rec = await _decision_in_repo(session, repo_id, decision_id)
        prompt = decision_record_prompt(kind, {"id": rec.id, "title": rec.title})
    else:
        prompt = await decision_prompt_for(session, repo_id, kind)
    return DecisionAgentPromptResponse(**prompt.as_dict())


@router.get(
    "/api/repos/{repo_id}/decisions/graph",
    response_model=DecisionGraphResponse,
)
async def get_decision_graph(
    repo_id: str,
    limit: int = Query(200, ge=1, le=500),
    session: AsyncSession = Depends(get_db_session),
) -> DecisionGraphResponse:
    """Return the full decision graph for a repository.

    Nodes are capped at *limit* (default 200), preferring active + superseded +
    proposed statuses. Decision→decision typed edges and decision→code links are
    returned without an additional cap (they scale with the node set).
    """
    # No status filter: every status is a node, capped in priority order.
    all_decisions = await crud.list_decisions(
        session,
        repo_id,
        include_proposed=True,
        limit=limit,
        offset=0,
    )

    nodes = [DecisionGraphNode.from_orm(d) for d in all_decisions]

    served = set(
        await session.scalars(
            select(DecisionRecord.id).where(
                DecisionRecord.repository_id == repo_id, await servable_rows(session)
            )
        )
    )
    raw_edges = await decision_graph.list_all_decision_edges(session, repo_id)
    decision_edges = [
        DecisionGraphEdge(
            src=e.src_decision_id,
            dst=e.dst_decision_id,
            kind=e.kind,
            confidence=e.confidence,
            evidence=e.evidence,
        )
        for e in raw_edges
        if e.src_decision_id in served and e.dst_decision_id in served
    ]

    raw_links = await decision_graph.list_decision_node_links(session, repo_id)
    code_edges = [
        DecisionCodeEdge(
            decision_id=lnk.decision_id,
            node_id=lnk.node_id,
            link_type=lnk.link_type,
        )
        for lnk in raw_links
        if lnk.decision_id in served
    ]

    return DecisionGraphResponse(nodes=nodes, decision_edges=decision_edges, code_edges=code_edges)


# ---------------------------------------------------------------------------
# Capture policy
#
# Declared before the dynamic ``/{decision_id}`` GET so the static ``settings``
# path wins. Backed by ``.repowise/config.yaml``, so it needs a local checkout.
# ---------------------------------------------------------------------------


def _settings_payload(repo_path: Path, resolution) -> DecisionSettings:
    from repowise.core.analysis.decisions.policy_store import policy_etag

    policy = resolution.policy
    available = _provider_available(repo_path)
    return DecisionSettings(
        enabled=policy.enabled,
        llm=policy.llm,
        preset=policy.preset_name(),
        agent_acceptance=policy.agent_acceptance,
        discovery=DecisionDiscoveryBudget(**policy.discovery.to_dict()),
        sources=[
            DecisionSourceState(**rt.to_dict())
            for rt in policy.runtime(provider_available=available)
        ],
        provider_available=available,
        warnings=list(resolution.warnings),
        legacy_keys=list(resolution.legacy_keys),
        etag=policy_etag(policy),
    )


def _load_policy_or_400(repo_path: Path):
    """Resolve the policy, turning an unparseable config into a 400.

    A malformed ``decisions:`` block is a warning, but a malformed *file* never
    reaches the resolver, so it would otherwise surface as a 500 with nothing
    the user could act on.
    """
    from repowise.core.analysis.decisions.policy_store import load_policy
    from repowise.core.repo_config import RepoConfigError

    try:
        return load_policy(repo_path)
    except RepoConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _provider_available(repo_path: Path) -> bool:
    """Whether a provider resolves, without constructing one."""
    from repowise.core.providers.llm.registry import provider_available_for_repo

    return provider_available_for_repo(repo_path)


@contextlib.contextmanager
def _value_error_as_400():
    """Report a policy the caller asked for but cannot have as a 400."""
    try:
        yield
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _apply_settings_update(policy, body: DecisionSettingsUpdate):
    """*policy* with the fields *body* sent applied, preset first."""
    from repowise.core.analysis.decisions.policy import preset_policy

    if body.preset is not None:
        with _value_error_as_400():
            # A preset names source membership, not a budget and not which
            # harnesses are read; what the caller did not send is theirs and
            # survives.
            policy = replace(
                preset_policy(body.preset),
                discovery=policy.discovery,
                harnesses=policy.harnesses,
                agent_acceptance=policy.agent_acceptance,
                capture_prompt=policy.capture_prompt,
                require_approval=policy.require_approval,
                sync=policy.sync,
                update_mining=policy.update_mining,
                session_start=policy.session_start,
                upkeep_prompt=policy.upkeep_prompt,
                stop_prompt=policy.stop_prompt,
                mode=policy.mode,
            )
    if body.enabled is not None:
        policy = policy.with_enabled(body.enabled)
    if body.llm is not None:
        policy = policy.with_llm(body.llm)
    if body.agent_acceptance is not None:
        policy = policy.with_agent_acceptance(body.agent_acceptance)
    return _apply_source_and_discovery_patches(policy, body)


def _apply_source_and_discovery_patches(policy, body: DecisionSettingsUpdate):
    with _value_error_as_400():
        for key, patch in (body.sources or {}).items():
            policy = policy.with_source(key, enabled=patch.enabled, llm=patch.llm)
        discovery = body.discovery.model_dump(exclude_none=True) if body.discovery else {}
        if discovery:
            policy = policy.with_discovery(**discovery)
    return policy


@router.get(
    "/api/repos/{repo_id}/decisions/settings",
    response_model=DecisionSettings,
)
async def get_decision_settings(
    repo_id: str,
    session: AsyncSession = Depends(get_db_session),
) -> DecisionSettings:
    """The resolved decision capture policy and source registry."""
    repo_path = await local_repo_path(session, repo_id)
    return _settings_payload(repo_path, _load_policy_or_400(repo_path))


@router.put(
    "/api/repos/{repo_id}/decisions/settings",
    response_model=DecisionSettings,
)
async def update_decision_settings(
    repo_id: str,
    body: DecisionSettingsUpdate,
    session: AsyncSession = Depends(get_db_session),
) -> DecisionSettings:
    """Apply a partial policy change to ``.repowise/config.yaml``.

    Omitted fields keep their current value, so a UI can send one switch.
    ``preset`` is applied before the per-source overrides.
    """
    from repowise.core.analysis.decisions.policy_store import PolicyConflictError, write_policy

    repo_path = await local_repo_path(session, repo_id)
    policy = _apply_settings_update(_load_policy_or_400(repo_path).policy, body)
    try:
        resolution = write_policy(repo_path, policy, expected_etag=body.etag)
    except PolicyConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _settings_payload(repo_path, resolution)


async def _live_decision_id(session: AsyncSession, decision_id: str) -> str:
    """The id a caller-supplied decision id names today.

    A retired id follows its alias, so ids written down before a decision moved
    onto a derived id keep working. A live record always wins: unlike
    ``resolve_decision_id`` alone, this never redirects to a merge target. An
    id with neither record nor alias resolves to itself, so the caller 404s.
    """
    if await crud.get_decision(session, decision_id) is not None:
        return decision_id
    return await crud.resolve_decision_id(session, decision_id) or decision_id


async def _decision_in_repo(
    session: AsyncSession, repo_id: str, decision_id: str, *, unserved: bool = False
):
    """The record *decision_id* names today, or a 404 unless it is in *repo_id*.

    *unserved* also returns one mined from a private file, whose text must not be sent.
    """
    live_id = await _live_decision_id(session, decision_id)
    rec = await crud.get_decision(session, live_id)
    if rec is None and unserved:
        rec = await session.get(DecisionRecord, live_id)
    if rec is None or rec.repository_id != repo_id:
        raise HTTPException(status_code=404, detail="Decision not found")
    return rec


@router.get(
    "/api/repos/{repo_id}/decisions/{decision_id}",
    response_model=DecisionRecordResponse,
)
async def get_decision(
    repo_id: str,
    decision_id: str,
    session: AsyncSession = Depends(get_db_session),
) -> DecisionRecordResponse:
    """Get a single decision record by ID."""
    rec = await _decision_in_repo(session, repo_id, decision_id)
    item = await _one_with_signature(session, repo_id, rec)
    await _attach_deliveries(session, repo_id, [item])
    issues = await decision_issues(session, repo_id, {rec.id: item.evidence_commits})
    if rec.id in issues:
        item.linked_issues = [DecisionLinkedIssue(**i) for i in issues[rec.id]]
    return item


@router.get(
    "/api/repos/{repo_id}/decisions/{decision_id}/evidence",
    response_model=DecisionEvidenceListResponse,
)
async def list_decision_evidence(
    repo_id: str,
    decision_id: str,
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Return provenance evidence rows for a single decision record.

    Returns ``{"evidence": [...]}`` where each item carries the verbatim source
    quote, evidence file/line/commit, per-source confidence, and verification
    badge (``exact`` | ``fuzzy`` | ``unverified``). 404 if the decision does not
    exist or belongs to a different repository.
    """
    rec = await _decision_in_repo(session, repo_id, decision_id)
    rows = await crud.list_decision_evidence(session, rec.id)
    return {
        "evidence": [
            DecisionEvidenceResponse.from_orm(r)
            for r in rows
            if not holds_private_text(r.source, r.evidence_file)
        ]
    }


@router.get(
    "/api/repos/{repo_id}/decisions/{decision_id}/lineage",
    response_model=DecisionLineageResponse,
)
async def get_decision_lineage(
    repo_id: str,
    decision_id: str,
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Return the lineage chain for a decision (root → … → current).

    Walks ``supersedes``/``refines`` edges back to the earliest ancestor so the
    UI can render a timeline. An isolated decision returns a single-entry chain.
    404 if the decision does not exist or belongs to a different repository.
    """
    rec = await _decision_in_repo(session, repo_id, decision_id)
    chain = await decision_graph.build_lineage_chain(session, rec.id)
    return {"lineage": [DecisionLineageEntry(**entry) for entry in chain]}


async def _is_accepted_with_scope(session: AsyncSession, existing) -> bool:
    """Whether *existing* is an accepted record that governs a scope.

    Asks what the stored record would lose, not what either side calls it: an
    agreement can be given a real scope.
    """
    if existing is None or not crud.names_a_scope(existing):
        return False
    return await crud.is_accepted(session, existing.id)


@router.post(
    "/api/repos/{repo_id}/decisions",
    response_model=DecisionRecordResponse,
    status_code=201,
)
async def create_decision(
    repo_id: str,
    body: DecisionCreate,
    session: AsyncSession = Depends(get_db_session),
    principal: Principal = Depends(verify_api_key),
) -> DecisionRecordResponse:
    """Create a decision record, accepting it when it names a scope.

    Typing a decision by hand is an acceptance, but it is recorded as one
    rather than written straight into the status column, so this surface and
    the CLI agree about what made the record govern.

    A record the acceptance contract will not take is stored as a candidate
    instead of being refused, which is what ``repowise decision add`` does with
    the same input. That covers a record naming no file or module, which cannot
    be checked against the code or reach an agent editing a governed file, and
    a record stating no reason, which has not said why it binds. Discarding the
    fields the author did fill in would be worse than keeping the entry
    unaccepted. The response's ``currency`` says which of the two happened, and
    a candidate's ``blockers`` name what is missing, such as decision text.
    """
    # ``upsert_decision`` dedups on the title and overwrites the scope, so a
    # scope-less re-post of an accepted decision would silently withdraw what
    # it governs. Refuse and name the record instead.
    existing = await crud.find_decision_by_title(
        session, repo_id, body.title, source="cli"
    )
    named = bool(body.affected_files or body.affected_modules)
    # What this body says, or what the record already is: a body naming no
    # kind must not un-agree a stored agreement.
    kind = body.kind or (existing.kind if existing is not None else ARCHITECTURAL_KIND)
    # An agreement names no file because its scope is the repository.
    # Requiring one would leave the noun permanently unacceptable.
    scoped = named or kind == AGREEMENT_KIND
    if not named and await _is_accepted_with_scope(session, existing):
        raise HTTPException(
            status_code=409,
            detail=(
                f"{existing.title!r} is already an accepted decision "
                f"({existing.id}). Recording it again without the files it "
                "governs would withdraw its scope. Edit it instead, or post it "
                "with affected_files."
            ),
        )

    rec = await crud.upsert_decision(
        session,
        repository_id=repo_id,
        title=body.title,
        status="proposed",
        context=body.context,
        decision=body.decision,
        rationale=body.rationale,
        alternatives=body.alternatives,
        consequences=body.consequences,
        affected_files=body.affected_files,
        affected_modules=body.affected_modules,
        tags=body.tags,
        # None when the body named none: ``upsert_decision`` then leaves an
        # existing record's noun alone.
        kind=body.kind,
        source="cli",
        # No confidence: upsert_decision scores a manual entry.
    )
    if scoped:
        # A refused acceptance (e.g. no rationale) keeps the record as a candidate.
        with contextlib.suppress(crud.AcceptanceRefusedError):
            await crud.accept_decision(session, rec, accepter=_accepter(principal), kind="person")
    item = await _one_with_signature(session, repo_id, rec)
    if item.currency is None:
        item.blockers = crud.record_blockers(rec)
    return item


async def _transition_status(
    session: AsyncSession,
    repo_id: str,
    decision_id: str,
    status: str,
    superseded_by: str | None,
    accepter: str,
    reason: str = "",
):
    """Move a decision to *status* as a person on the web, or 400/404.

    A refused confirm answers 400 with ``{"message", "blockers"}`` so the page
    can name each thing the record is missing.
    """
    # The successor is a caller-supplied id too, and storing a retired one
    # would record a pointer that no longer resolves.
    if superseded_by is not None:
        successor = await _decision_in_repo(session, repo_id, superseded_by)
        if successor.id == decision_id:
            raise HTTPException(
                status_code=400,
                detail="A decision cannot supersede itself",
            )
        superseded_by = successor.id
    try:
        rec = await crud.update_decision_status(
            session,
            decision_id,
            status,
            superseded_by=superseded_by,
            accepter=accepter,
            kind="person",
            reason=reason,
            # A person on the page: retiring a pinned decision is theirs to do.
            force=True,
        )
    except crud.AcceptanceRefusedError as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "message": "This decision cannot be confirmed as it stands.",
                "blockers": exc.blockers,
            },
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if rec is None:
        raise HTTPException(status_code=404, detail="Decision not found")
    return rec


async def _retire_unserved(
    session: AsyncSession, repo_id: str, rec, body: DecisionStatusUpdate, accepter: str
) -> DecisionRecordResponse:
    """Retire a decision mined from a private file, the one change it takes.

    The response carries none of its text.
    """
    if body.status not in RETIRED_STATUSES:
        raise HTTPException(status_code=404, detail="Decision not found")
    rec = await _transition_status(
        session, repo_id, rec.id, body.status, body.superseded_by, accepter, body.reason or ""
    )
    item = await _one_with_signature(session, repo_id, rec)
    return item.model_copy(
        update={
            **dict.fromkeys(("title", "context", "decision", "rationale"), ""),
            **{k: [] for k in ("alternatives", "consequences", "tags")},
        }
    )


@router.patch(
    "/api/repos/{repo_id}/decisions/{decision_id}",
    response_model=DecisionRecordResponse,
)
async def patch_decision(
    repo_id: str,
    decision_id: str,
    body: DecisionStatusUpdate,
    session: AsyncSession = Depends(get_db_session),
    principal: Principal = Depends(verify_api_key),
) -> DecisionRecordResponse:
    """Update a decision record.

    Accepts status transitions (confirm / deprecate / supersede) and / or
    governance edits (``affected_modules``, ``affected_files``). Any field
    left as ``None`` in the body is preserved, except that sending
    ``affected_files`` without ``affected_modules`` re-derives the modules
    from those files so the two halves of the scope cannot disagree.
    """
    rec = await _decision_in_repo(session, repo_id, decision_id, unserved=True)
    decision_id = rec.id

    if holds_private_text(rec.source, rec.evidence_file):
        return await _retire_unserved(session, repo_id, rec, body, _accepter(principal))

    if body.status is not None:
        rec = await _transition_status(
            session,
            repo_id,
            decision_id,
            body.status,
            body.superseded_by,
            _accepter(principal),
            body.reason or "",
        )
    elif body.superseded_by is not None:
        raise HTTPException(
            status_code=400,
            detail="superseded_by requires status='superseded'",
        )

    if body.affected_modules is not None or body.affected_files is not None:
        rec = await crud.update_decision_metadata(
            session,
            decision_id,
            affected_modules=body.affected_modules,
            affected_files=body.affected_files,
        )
        if rec is None:
            raise HTTPException(status_code=404, detail="Decision not found")

    assert rec is not None
    return await _one_with_signature(session, repo_id, rec)


@router.post(
    "/api/repos/{repo_id}/decisions/{decision_id}/reaffirm",
    response_model=DecisionRecordResponse,
)
async def reaffirm_decision(
    repo_id: str,
    decision_id: str,
    session: AsyncSession = Depends(get_db_session),
    principal: Principal = Depends(verify_api_key),
) -> DecisionRecordResponse:
    """Re-accept a governing decision after review, as a person on the web.

    What clears ``needs_review`` once someone has re-read the decision. Not a
    status transition: the status stays ``active`` and the acceptance log gains
    a ``reaffirmed`` row. 400 for a candidate or a withdrawn decision, which
    need a fresh acceptance instead.
    """
    rec = await _decision_in_repo(session, repo_id, decision_id)
    try:
        await crud.reaffirm_decision(session, rec, accepter=_accepter(principal), kind="person")
    except crud.AcceptanceRefusedError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return await _one_with_signature(session, repo_id, rec)


async def _set_pin(
    session: AsyncSession, repo_id: str, decision_id: str, pinned: bool,
    body: DecisionPinUpdate | None, accepter: str,
) -> DecisionRecordResponse:
    rec = await _decision_in_repo(session, repo_id, decision_id)
    try:
        await crud.set_pinned(
            session,
            rec,
            pinned,
            accepter=accepter,
            kind="person",
            reason=(body.reason or "") if body else "",
        )
    except crud.AcceptanceRefusedError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return await _one_with_signature(session, repo_id, rec)


@router.post(
    "/api/repos/{repo_id}/decisions/{decision_id}/pin",
    response_model=DecisionRecordResponse,
)
async def pin_decision(
    repo_id: str,
    decision_id: str,
    body: DecisionPinUpdate | None = None,
    session: AsyncSession = Depends(get_db_session),
    principal: Principal = Depends(verify_api_key),
) -> DecisionRecordResponse:
    """Pin a decision in force, as a person on the web: it is law until unpinned.

    An agent that tries to replace or retire a pinned decision is refused and
    told to ask. 400 for a record not in force, or one already pinned.
    """
    return await _set_pin(session, repo_id, decision_id, True, body, _accepter(principal))


@router.post(
    "/api/repos/{repo_id}/decisions/{decision_id}/unpin",
    response_model=DecisionRecordResponse,
)
async def unpin_decision(
    repo_id: str,
    decision_id: str,
    body: DecisionPinUpdate | None = None,
    session: AsyncSession = Depends(get_db_session),
    principal: Principal = Depends(verify_api_key),
) -> DecisionRecordResponse:
    """Unpin a decision, as a person on the web. It stays in force. 400 if not pinned."""
    return await _set_pin(session, repo_id, decision_id, False, body, _accepter(principal))
