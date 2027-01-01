"""The runtime evidence route payloads, built from rows a host already read.

The server's ``/api/repos/{id}/evidence/*`` handlers read their rows from the
store and return these; a host that keeps evidence elsewhere builds the same
payloads (the ``server.schemas.runtime_evidence`` models) from its own rows.
Nothing here reads a store.

- :func:`status_payload`: the ``status`` route (newest run per workload,
  freshness, whether anything is ranked and the command that moves it on);
- :func:`runs_payload`: the ``runs`` route (every stored run, newest first);
- :func:`measured_payload`: the ``measured`` route from a ``measured_costs``
  view (or ``None``) and the repository's ``measured_status`` token;
- :func:`functions_payload` / :func:`function_payload`: the ``functions``
  route from ``symbol_hotness`` rows, each with its ``next_step``
  (:mod:`.next_step`) from the static performance findings the host passes;
- :func:`owner_history_payload`: a measured function's owner and last change
  from its ``git_function_blame`` row and the newest commit's row;
- :func:`weighted_callers`: a measured row's production callers, the ones its
  run measured first with the share each drove.
"""

from __future__ import annotations

import json
import posixpath
from collections.abc import Iterable, Mapping, Sequence
from datetime import timedelta
from typing import Any

from repowise.core.ingestion.languages.registry import REGISTRY
from repowise.core.ingestion.symbol_identity import file_of_symbol

from .hotness import SUPERSEDED
from .next_step import next_step
from .status import evidence_status, run_status


def _command(status: str) -> str | None:
    # Deferred: the persistence package imports this one's siblings.
    from repowise.core.persistence.crud.analysis.evidence import unranked_command

    return unranked_command(status)


def status_payload(runs: Iterable[Any], status: str, head_commit: str | None) -> dict[str, Any]:
    """The ``status`` route: *runs* are every stored run (``list_evidence_runs``),
    *status* the ``measured_status`` token, *head_commit* the indexed commit."""
    return {
        "status": status,
        "command": _command(status),
        **evidence_status(runs, head_commit),
    }


def runs_payload(runs: Iterable[Any], head_commit: str | None) -> dict[str, Any]:
    """The ``runs`` route: each stored run's status against *head_commit*, in
    the order given (newest first from ``list_evidence_runs``)."""
    return {
        "reference_commit": head_commit,
        "runs": [run_status(run, head_commit) for run in runs],
    }


def view_ranks(view: Mapping[str, Any] | None) -> bool:
    """Whether a ``measured_costs`` *view* measured anything: a statement
    window that joined no function lists its run, and ranks nothing."""
    if view is None:
        return False
    statements = view.get("statements") or {}
    return bool(
        view.get("measured")
        or view.get("measured_in_tests")
        or view.get("benchmarks")
        or view.get("routes")
        or statements.get("total")
    )


#: Groups of a ``measured_costs`` view whose rows a speed answer leads with,
#: in that order: never unit-test runs or benchmarks alone.
LEAD_ROW_GROUPS = ("measured", "routes", "statements")


def newer_run_brief(newer: Mapping[str, Any]) -> dict[str, Any]:
    """A ``measured_costs`` run's ``newer_run`` as the agent surfaces show it:
    the commit (twelve characters), the day it was measured, why it ranks
    nothing and, when one is known, its ``note`` (most of its time outside
    repo code, or too few samples), so rows of the older run read as such."""
    commit = newer.get("commit")
    out: dict[str, Any] = {"commit": commit[:12] if commit else None}
    measured_at = newer.get("measured_at")
    if measured_at:
        out["measured_on"] = str(measured_at)[:10]
    out["reason"] = newer["reason"]
    if newer.get("note"):
        out["note"] = newer["note"]
    return out


def view_leads(view: Mapping[str, Any] | None) -> bool:
    """Whether a ``measured_costs`` *view* ranks a function a speed answer leads with."""
    return any(((view or {}).get(group) or {}).get("rows") for group in LEAD_ROW_GROUPS)


def measured_payload(view: Mapping[str, Any] | None, status: str) -> dict[str, Any]:
    """The ``measured`` route from a ``measured_costs`` *view*.

    With no view, or one that ranks nothing (:func:`view_ranks`), *status*
    (the repository's ``measured_status``) says why; ``measured`` then reads
    ``not_ranked``: something is ranked, just not in the asked run (an older
    run of its workload, or one that ranks nothing). A statement window that
    joined no function still lists its run under ``statements``.
    """
    if not view_ranks(view):
        if status == "measured":
            status = "not_ranked"
        return {
            "basis": "unknown",
            "status": status,
            "command": _command(status),
            "measured": None,
            "measured_in_tests": None,
            "statements": (view or {}).get("statements"),
            "benchmarks": None,
        }
    assert view is not None
    return {
        "basis": "measured",
        "status": "measured",
        "command": None,
        "measured": view.get("measured"),
        "measured_in_tests": view.get("measured_in_tests"),
        "statements": view.get("statements"),
        # Only when a route run names a handler, so every other payload is unchanged.
        **({"routes": view["routes"]} if view.get("routes") else {}),
        "benchmarks": view.get("benchmarks"),
    }


def owner_history_payload(blame: Any, commit: Any | None) -> dict[str, Any]:
    """A function's owner and last change from its ``git_function_blame`` row.

    The owner wrote most of the function's current lines (``line_pct`` of
    them). The last change is the newest commit blame credits a current line
    to, with *commit* its ``git_commits`` row (``None`` when the commit is
    older than the indexed window: the sha alone, then). The change number
    comes from the commit subject. Built only from a function's own row: no
    row, no owner (never the file's).
    """
    from repowise.core.forges import change_number

    try:
        shas = json.loads(blame.commit_shas_json or "[]")
    except (TypeError, ValueError):
        shas = []
    last = None
    if isinstance(shas, list) and shas:
        subject = (commit.subject or None) if commit is not None else None
        at = commit.committed_at if commit is not None else None
        if at is not None:
            # The committer's own calendar day: ``committed_at`` is a UTC instant.
            at += timedelta(minutes=getattr(commit, "committed_offset_minutes", None) or 0)
        last = {
            "sha": str(shas[0]),
            "date": at.date().isoformat() if at is not None else None,
            "subject": subject,
            "pr": change_number(subject) if subject else None,
        }
    return {
        "owner": (
            {"name": blame.owner_name, "line_pct": blame.owner_line_pct}
            if blame.owner_name
            else None
        ),
        "last_change": last,
    }


def functions_payload(
    rows: Mapping[str, Any], findings: Sequence[Mapping[str, Any]] = ()
) -> dict[str, Any]:
    """The ``functions`` route from ``{symbol_id: symbol_hotness row}``, by id.

    *findings* are the repository's production performance findings as
    :func:`.next_step.static_finding` dicts (``crud.step_findings``); without
    them a row's step never says "batch" and never quotes a static finding."""
    return {"functions": [function_payload(row, findings) for _, row in sorted(rows.items())]}


def function_payload(row: Any, findings: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any]:
    """One ``symbol_hotness`` row as the route lists it, with its next step."""
    payload = _function_fields(row)
    if (waits := getattr(row, "own_wait_share", None)) is not None:
        payload["own_wait_share"] = waits
    # A function the newest run no longer measures has nothing to act on.
    if row.freshness == SUPERSEDED:
        payload["next_step"] = None
        return payload
    # The run's command reaches the step's verify, not the route's fields.
    facts = {**payload, "workload_command": getattr(row, "workload_command", None)}
    step = next_step(facts, file_language(payload["file_path"]), findings)
    payload["next_step"] = step.as_dict() if step else None
    return payload


def file_language(file_path: str) -> str:
    """The registry language of *file_path* by its extension; ``""`` when none."""
    return REGISTRY.from_extension(posixpath.splitext(file_path)[1]) if file_path else ""


def _function_fields(row: Any) -> dict[str, Any]:
    return {
        "symbol_id": row.symbol_id,
        "file_path": file_of_symbol(row.symbol_id),
        # Tiers above ranked are not calibrated, so no surface claims them.
        "tier": "ranked" if row.tier in ("ranked", "lead_candidate") else "measured",
        "rank": row.rank,
        "self_share": row.self_share,
        "total_share": row.total_share,
        "share_low": row.share_low,
        "share_high": row.share_high,
        "samples": row.samples,
        "run_samples": row.run_samples,
        "run_id": row.run_id,
        "run_count": row.run_count,
        "workload_name": row.workload_name,
        "workload_class": row.workload_class,
        "value_kind": row.value_kind,
        "ordering_only": row.ordering_only,
        "freshness": row.freshness,
        "evidence_commit_sha": row.evidence_commit_sha,
        "measured_at": row.measured_at,
        "repo_self_share": row.repo_self_share,
        "wait_share": row.wait_share,
        "library_share": row.library_share,
        "run_unlisted": row.run_unlisted,
        "inside": json_list(getattr(row, "inside_json", None)),
        "drivers": json_list(getattr(row, "drivers_json", None)),
    }


def weighted_callers(
    callers: Sequence[str], drivers_json: str | None, k: int
) -> tuple[list[str], dict[str, float]]:
    """A measured row's first *k* *callers* and the share each drove.

    *callers* are the function's production callers by the call graph, best
    first; *drivers_json* is its run's measured callers (``drivers``: up to
    three, each with the ``symbol`` it joined and its ``share`` of the
    function's time). The callers the run measured lead, heaviest first, so
    the caller that drives the cost is named first; the rest keep their
    order. A measured caller the graph does not list is not added: the list
    stays the graph's, ordered by what the run saw.
    """
    shares: dict[str, float] = {}
    for driver in json_list(drivers_json) or ():
        if not isinstance(driver, Mapping):
            continue
        symbol, share = driver.get("symbol"), driver.get("share")
        if isinstance(symbol, str) and isinstance(share, (int, float)):
            shares[symbol] = max(float(share), shares.get(symbol, 0.0))
    order = {caller: i for i, caller in enumerate(callers)}
    ranked = sorted(callers, key=lambda c: (c not in shares, -shares.get(c, 0.0), order[c]))
    listed = ranked[: max(k, 0)]
    return listed, {c: shares[c] for c in listed if c in shares}


def json_list(text: str | None) -> list[Any] | None:
    """A stored JSON list column; None when empty or unreadable."""
    if not text:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, list) and value else None


__all__ = [
    "LEAD_ROW_GROUPS",
    "file_language",
    "function_payload",
    "functions_payload",
    "json_list",
    "measured_payload",
    "newer_run_brief",
    "owner_history_payload",
    "runs_payload",
    "status_payload",
    "view_leads",
    "view_ranks",
    "weighted_callers",
]
