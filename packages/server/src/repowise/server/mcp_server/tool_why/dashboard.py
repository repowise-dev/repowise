"""Dashboard mode: no query and no targets, the decision health summary."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path

from repowise.core.analysis.decisions.landing import evidence_landings
from repowise.core.analysis.decisions.lifecycle import RULE_DRIFTED, rule_drift_reason
from repowise.core.persistence.crud.decision_staleness import latest_grant_times
from repowise.core.persistence.database import get_session
from repowise.core.precedent.currency import GIT_TIMEOUT_S, decision_commits_since
from repowise.server.mcp_server import _state
from repowise.server.mcp_server._budget import (
    OmissionCollector,
    cap_collection,
)
from repowise.server.mcp_server._helpers import (
    _get_exclude_spec,
    _get_repo,
    _resolve_repo_context,
    filter_path_list,
)
from repowise.server.mcp_server._meta import build_meta as _build_meta
from repowise.server.mcp_server._why_evidence import (
    annotate_response_evidence_async,
)
from repowise.server.mcp_server.tool_why.caps import (
    _MAX_HEALTH_PROPOSED,
    _MAX_HEALTH_RETIRED,
    _MAX_HEALTH_STALE,
    _MAX_HEALTH_UNGOVERNED,
)
from repowise.server.mcp_server.tool_why.loading import _attach_decision_evidence


def _stale_row_currency(
    root: Path,
    decision: object,
    files: list[str],
    accepted_at: datetime | None = None,
    landings: dict | None = None,
) -> dict:
    """What git can say about one stale row: commits since, and files gone.

    Only keys git can answer are returned; a failed query omits them rather
    than guessing. ``commits_since`` counts over the record's whole scope from
    the anchor the stored staleness score uses (its birth, the landing of its
    evidence, or its latest reviewed grant, whichever is latest). ``files`` is
    the served, capped list, so ``moved_files`` never names a file the row
    does not show. *landings* is a read shared across rows; without it the
    row reads its own.
    """
    count = decision_commits_since(
        root,
        created_at=getattr(decision, "created_at", None),
        nodes=json.loads(getattr(decision, "affected_files_json", None) or "[]"),
        evidence_commits=_evidence_commits(decision),
        accepted_at=accepted_at,
        landings=landings,
    )
    extra: dict = {}
    if count is not None:
        extra["commits_since"] = count
    moved = [f for f in files if not (Path(root) / f).exists()]
    if moved:
        extra["moved_files"] = moved
    return extra


def _evidence_commits(decision: object) -> list[str]:
    return json.loads(getattr(decision, "evidence_commits_json", None) or "[]")


async def _add_stale_row_currency(
    session: object, repository_id: str, root: Path, rows: list[dict], stale: list
) -> None:
    """Stamp each served stale row with :func:`_stale_row_currency`.

    One landing read for all the rows, as the stored staleness score reads
    them, then the rows' counts side by side: a read per row walked the
    first-parent line once per row, one after the other.
    """
    by_id = {d.id: d for d in stale}
    served = [(row, by_id[row["id"]]) for row in rows if row["id"] in by_id]
    if not served:
        return
    grants = await latest_grant_times(session, repository_id, [d.id for _, d in served])
    landings = await asyncio.to_thread(
        evidence_landings,
        root,
        [sha for _, d in served for sha in _evidence_commits(d)],
        timeout=GIT_TIMEOUT_S,
    )
    extras = await asyncio.gather(
        *(
            asyncio.to_thread(
                _stale_row_currency, root, d, row["affected_files"], grants.get(d.id), landings
            )
            for row, d in served
        )
    )
    for (row, _), extra in zip(served, extras, strict=True):
        row.update(extra)


def _rule_changed(decision: object) -> dict:
    """``rule_changed`` naming what went away, on a row flagged because its rule drifted."""
    if getattr(decision, "rule_check", None) != RULE_DRIFTED:
        return {}
    return {"rule_changed": rule_drift_reason(decision.rule_check_basis)}


async def _why_health_dashboard(repo: str | None) -> dict:
    """Mode 1: no query — return the decision health dashboard."""
    from repowise.core.persistence.crud import get_decision_health_summary

    ctx = await _resolve_repo_context(repo)
    collector = OmissionCollector("get_why", repo_root=ctx.path)
    async with get_session(ctx.session_factory) as session:
        repository = await _get_repo(session)
        health = await get_decision_health_summary(session, repository.id)

        stale = health["stale_decisions"]
        proposed = health["proposed_awaiting_review"]
        ungoverned = health["ungoverned_hotspots"]
        retired = health["retired_decisions"]
        unscoped = health["unscoped_decisions"]

        result_data = {
            "mode": "health",
            "summary": (
                f"{health['summary'].get('active', 0)} active · "
                f"{health['summary'].get('stale', 0)} stale · "
                f"{len(proposed)} proposed · "
                f"{len(ungoverned)} ungoverned hotspots"
            ),
            "counts": health["summary"],
            "stale_decisions": [
                {
                    "id": d.id,
                    "title": d.title,
                    "staleness_score": d.staleness_score,
                    **_rule_changed(d),
                    "affected_files": filter_path_list(
                        json.loads(d.affected_files_json), _get_exclude_spec(ctx.path)
                    ),
                }
                for d in stale
            ],
            "proposed_awaiting_review": [
                {
                    "id": d.id,
                    "title": d.title,
                    "source": d.source,
                    "confidence": d.confidence,
                }
                for d in proposed
            ],
            "ungoverned_hotspots": ungoverned,
            "conflicts": list(health.get("conflicts", [])),
            # No other mode enumerates these lanes. ``active`` stays count-only:
            # every other mode exists to serve it.
            "retired_decisions": [
                {"id": d.id, "title": d.title, "lane": lane} for lane, d in retired
            ],
            "unscoped_decisions": [
                {"id": d.id, "title": d.title, "confidence": d.confidence} for d in unscoped
            ],
            "_meta": _build_meta(repository=repository),
        }
        for entry in result_data["stale_decisions"]:
            cap_collection(
                entry,
                "affected_files",
                entry["affected_files"],
                5,
                collector,
                label=f"health stale decision {entry['id']} :: affected_files beyond cap=5",
            )
        await _attach_decision_evidence(session, [*stale, *proposed])
        result_data = await annotate_response_evidence_async(
            result_data,
            ctx.alias,
            [*stale, *proposed],
            repo_root=ctx.path,
        )
        for key, cap in (
            ("stale_decisions", _MAX_HEALTH_STALE),
            ("proposed_awaiting_review", _MAX_HEALTH_PROPOSED),
            ("ungoverned_hotspots", _MAX_HEALTH_UNGOVERNED),
            ("conflicts", 10),
            ("retired_decisions", _MAX_HEALTH_RETIRED),
            ("unscoped_decisions", _MAX_HEALTH_RETIRED),
        ):
            cap_collection(
                result_data,
                key,
                result_data[key],
                cap,
                collector,
                label=f"health {key} beyond cap={cap}",
            )
        # After the cap, so the git cost is bounded by the rows actually served.
        if ctx.path is not None and _state.git_available():
            await _add_stale_row_currency(
                session, repository.id, Path(ctx.path), result_data["stale_decisions"], stale
            )
        collector.attach(result_data)
        return result_data
