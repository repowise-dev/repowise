"""get_health targeted mode: the files and modules the caller named."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from typing import Any

from repowise.core.analysis.finding_registry import split_held
from repowise.core.analysis.health.aggregation import group_rollup
from repowise.core.analysis.health.rows import scored_rows
from repowise.core.analysis.health.trends import file_trend
from repowise.server.mcp_server.tool_health.loading import HealthData, history_of
from repowise.server.mcp_server.tool_health.paging import Pager, health_call
from repowise.server.mcp_server.tool_health.request import HealthRequest
from repowise.server.mcp_server.tool_health.serialize import _serialize_finding, _serialize_metric
from repowise.server.mcp_server.tool_health.targets import (
    _module_matches,
    _normalize_module_name,
    _unresolved_targets,
)


@dataclass(frozen=True)
class ModeTotals:
    """Totals only the mode builder knows; ``None`` means the mode has no such list."""

    metrics: int | None
    trends: int | None
    modules: int


def build_targeted(
    data: HealthData, req: HealthRequest, pager: Pager, repo_root: Any
) -> tuple[dict[str, Any], ModeTotals]:
    """Metrics, findings and trends for exactly the named targets."""
    pop = data.pop
    findings_total = data.findings.findings_total
    metric_payload = _metric_payload(data)
    module_rollup = _targeted_module_rollups(pop.all_metrics, req, data.deductions)
    result: dict[str, Any] = {
        "mode": "targets",
        "targets": req.raw_targets,
        # ``metrics_total`` makes a trim visible: a ``module:`` target expands
        # to a file count the caller cannot infer from what they passed.
        **({"modules": module_rollup} if req.module_targets else {}),
        "metrics": pager.bound(metric_payload, "metrics"),
        "metrics_total": len(metric_payload),
        "findings": pager.bound(
            [
                _serialize_finding(
                    f, data.reference_repository, data.findings.lower_priority.get(f.id)
                )
                for f in data.findings.finding_rows
            ],
            "findings",
            cap=req.targeted_findings_cap,
        ),
        "findings_total": findings_total,
        **_findings_hidden(data, req),
        # Which reading the scores are on; last, so identity keys lead.
        "scope": pop.reported_scope,
        "counts": pop.reported_counts,
    }
    unresolved = _unresolved_targets(
        file_targets=pop.file_targets,
        module_targets=req.module_targets,
        matched_modules=pop.matched_modules,
        resolved_paths={m.file_path for m in data.metric_rows},
        excluded_paths=pop.excluded_paths,
        unscored_paths=pop.unscored_paths,
        repo_root=repo_root,
        unanalysed_paths=pop.unanalysed_paths,
        out_of_scope_paths=pop.out_of_scope_paths,
    )
    if unresolved:
        result["unresolved"] = unresolved
        if any(u["reason"] == "no_such_module" for u in unresolved):
            # ``module:`` has no discovery call, so list the valid names.
            result["known_modules"] = sorted({m.module for m in pop.all_metrics if m.module})
    trends = _file_trends(data)
    if trends:
        result["trends"] = pager.bound(trends, "trends")
    if req.module_targets and not req.only and not req.include_set:
        _defer_to_secondary_rankings(result, req, findings_total, len(trends))
    return result, ModeTotals(
        metrics=len(metric_payload), trends=len(trends), modules=len(module_rollup)
    )


def _findings_hidden(data: HealthData, req: HealthRequest) -> dict[str, str]:
    """One line beside ``findings`` naming what was kept off it: rows a hold
    keeps back, with the points they still deduct, and rows of the dimensions
    that cost none. The list is then never read as the whole. Absent when
    nothing was left out."""
    held = data.findings.held_rows
    asked = sorted(req.dimension_filter)
    parts = []
    if held:
        points = sum(float(f.health_impact or 0.0) for f in held)
        parts.append(
            f"{len(held)} held-back findings ({_tally(_holds(held, data))}) carry {points:.2f} "
            'points of total_deduction not listed here; '
            f'include={json.dumps([*asked, "unverified"])} lists them.'
        )
    if unranked := data.findings.unranked_rows:
        dimensions = Counter(f.dimension for f in unranked)
        # A held row needs both words before the call lists it.
        both = req.include_unverified or _holds(unranked, data)
        include = json.dumps([*sorted(dimensions), *(["unverified"] if both else [])])
        parts.append(
            f"Not listed, as they cost no points: {_tally(dimensions)}; include={include} lists them."
        )
    return {"findings_hidden": " ".join(parts)} if parts else {}


def _holds(rows: list[Any], data: HealthData) -> dict[str, int]:
    return split_held("health", rows, data.pop.files, kind="biomarker_type")[1]


def _tally(counts: dict[str, int]) -> str:
    return ", ".join(f"{key} {n}" for key, n in sorted(counts.items()))


def _targeted_module_rollups(
    metrics: list[Any], req: HealthRequest, deductions: Any
) -> list[dict[str, Any]]:
    """One rollup per named module target, under the name the caller passed.

    A nested ``module:`` name selects the files under that directory, which no
    single ``module`` value names, so each row folds the files its own target
    resolved to instead of filtering on a top-level module equality.
    """
    rows = []
    for target in req.module_targets:
        name = _normalize_module_name(target)
        selected = [m for m in scored_rows(metrics) if _module_matches(m, name)]
        if selected:
            rows.append({"module": name, **group_rollup(selected, deductions)})
    rows.sort(key=lambda row: (row["average_health"], row["module"]))
    return rows


def _metric_payload(data: HealthData) -> list[dict[str, Any]]:
    rows = []
    for m in data.metric_rows:
        row = _serialize_metric(
            m,
            data.leads.get(m.file_path),
            is_test=m.file_path in data.test_paths,
            history=history_of(data, m.file_path),
        )
        if m.file_path in data.signals_by_path:
            row["signals"] = data.signals_by_path[m.file_path]
        rows.append(row)
    return rows


def _file_trends(data: HealthData) -> list[dict[str, Any]]:
    """Per-file score trajectory for each target, omitted when a file has
    fewer than 2 snapshots rather than drawn as a flat line."""
    trends = []
    for m in data.metric_rows:
        t = file_trend(data.snapshots, m.file_path)
        if not t.points:
            continue
        series = [round(p.score, 2) for p in t.points]
        entry: dict[str, Any] = {
            "file_path": t.file_path,
            "series": series,
            "current": t.current,
            "delta": t.delta,
            "declining": t.declining,
        }
        trends.append(entry)
    return trends


def _defer_to_secondary_rankings(
    result: dict[str, Any], req: HealthRequest, findings_total: int, trends_total: int
) -> None:
    """A bare ``module:`` call leads with the rollup; the ranked lists become calls."""
    result["secondary_rankings"] = {
        block: {
            "total": total,
            "call": health_call(
                targets=req.raw_targets,
                only=[block],
                repo=req.repo,
                limit=50,
                refactoring_view=req.refactoring_view,
            ),
        }
        for block, total in (("findings", findings_total), ("trends", trends_total))
    }
    for block in ("findings", "trends"):
        result.pop(block, None)
        result.pop(f"{block}_total", None)
    # It describes the list the call above opens.
    result.pop("findings_hidden", None)
