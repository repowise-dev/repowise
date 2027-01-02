"""One-line summaries of chat tool results, used as artifact titles."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from repowise.core.analysis.dead_code.serving import left_out, need_a_look_text, not_judged_text


def _overview_summary(result: dict[str, Any]) -> str:
    title = result.get("title", "")
    modules = len(result.get("key_modules", []))
    return f"Overview: {title} ({modules} key modules)"


def _context_summary(result: dict[str, Any]) -> str:
    targets = result.get("targets", {})
    return f"Context for {len(targets)} target(s)"


def _risk_summary(result: dict[str, Any]) -> str:
    targets = result.get("targets", {})
    increasing = sum(1 for t in targets.values() if t.get("trend") == "increasing")
    bug_prone = sum(1 for t in targets.values() if t.get("risk_type") == "bug-prone")
    parts = [f"Risk assessment for {len(targets)} file(s)"]
    if increasing:
        parts.append(f"{increasing} increasing")
    if bug_prone:
        parts.append(f"{bug_prone} bug-prone")
    return ", ".join(parts)


def _change_risk_summary(result: dict[str, Any]) -> str:
    ref = result.get("ref", "change")
    # The tercile ranks diff size, so the summary names the size label, not a verdict.
    # The label ships only with include=["scales"]; the percentile always does.
    label = result.get("classification") or result.get("review_priority")
    size = label or "unranked"
    pct = result.get("risk_percentile")
    if pct is not None:
        return f"Diff size for {ref}: {label} (p{pct})" if label else f"Diff size for {ref}: p{pct}"
    score = result.get("score")
    if score is not None:
        return f"Diff size for {ref}: {size} (score {score})"
    return f"Diff size for {ref}: {size}"


def _why_path_summary(result: dict[str, Any]) -> str:
    decisions = result.get("decisions", [])
    # ``decisions`` is capped by the path-mode projection; report what
    # governs the file, not how many survived the cap.
    total = result.get("decisions_total", len(decisions))
    return ", ".join([f"{total} decision(s)", *_why_history_parts(result)])


def _why_history_parts(result: dict[str, Any]) -> list[str]:
    """Alignment and author, which come only with the history; absent, not unknown."""
    parts = []
    score = (result.get("alignment") or {}).get("score")
    if score is not None:
        parts.append(f"alignment: {score}")
    origin = result.get("origin_story") or {}
    if origin.get("available") and origin.get("primary_author"):
        parts.append(f"author: {origin['primary_author']}")
    return parts


def _why_summary(result: dict[str, Any]) -> str:
    mode = result.get("mode", "")
    if mode == "health":
        counts = result.get("counts", {})
        return f"Decision health: {counts.get('active', 0)} active, {counts.get('stale', 0)} stale"
    if mode == "path":
        return _why_path_summary(result)
    decisions = result.get("decisions", [])
    return f"Found {len(decisions)} decision(s)"


def _search_summary(result: dict[str, Any]) -> str:
    results = result.get("results", [])
    return f"Found {len(results)} result(s)"


def _dead_code_summary(result: dict[str, Any]) -> str:
    summary = result.get("summary", {})
    tiers = result.get("tiers", {})
    high_count = tiers.get("high", {}).get("count", 0)
    total = summary.get("total_findings", 0)
    lines = summary.get("deletable_lines", 0)
    line = f"{total} findings ({high_count} high-confidence), {lines} lines safe to delete"
    if more := need_a_look_text(left_out(summary), "ask for the low tier"):
        line += f"; {more}"
    if not_judged := not_judged_text(summary.get("not_judged") or {}, units=False):
        line += f"; not judged for {not_judged}"
    return line


_SUMMARIZERS: dict[str, Callable[[dict[str, Any]], str]] = {
    "get_overview": _overview_summary,
    "get_context": _context_summary,
    "get_risk": _risk_summary,
    "get_change_risk": _change_risk_summary,
    "get_why": _why_summary,
    "search_codebase": _search_summary,
    "get_dead_code": _dead_code_summary,
}


def _build_tool_summary(tool_name: str, result: dict[str, Any]) -> str:
    """Build a short summary string from a tool result."""
    if "error" in result:
        return f"Error: {result['error']}"
    summarize = _SUMMARIZERS.get(tool_name)
    return summarize(result) if summarize else "Completed"
