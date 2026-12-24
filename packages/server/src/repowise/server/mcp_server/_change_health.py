"""Render a change-health comparison as the action-first half of the response.

The tool owns orchestration; this module owns what an agent is told first and
how little of it there is. Everything here is derived from the core delta, so
the MCP surface holds no comparison policy of its own.
"""

from __future__ import annotations

from typing import Any

from repowise.core.analysis.change_health.file_scores import (
    SCORE_BASIS,
    FileScoreDelta,
    score_change,
)
from repowise.core.analysis.change_health.models import ChangeFinding, ChangeHealthDelta
from repowise.core.analysis.review_directive import (
    CoveringTestEvidence,
    ReviewAction,
    ReviewDirective,
    review_directive,
    review_order,
)
from repowise.server.mcp_server._test_selection import THEN_THE_REST, UNAVAILABLE_REASON

#: Actionable findings carried in the default response. The rest are counted
#: and recoverable by an exact call, never silently dropped.
TOP_FINDINGS_LIMIT = 3

#: Reasons carried on the directive.
REASON_LIMIT = 3

#: Deleted sources listed with where their code went.
MOVED_TO_LIMIT = 10
#: Per-file score rows carried in ``health_delta.files``.
FILE_ROWS_LIMIT = 10
#: Changed symbols listed under ``include=["findings"]``; the total counts all.
CHANGED_SYMBOLS_LIMIT = 50

#: Findings whose next-action is carried in the default response.
_ACTIONABLE_FINDINGS = 2

#: Test ids rendered into a single run command.
_TESTS_SHOWN = 3

#: Actions that restate a status field (``health_delta.skipped``,
#: ``impacted_tests.status``) and name nothing in the diff: not rendered.
_STATUS_ONLY_ACTIONS = frozenset({"review_skipped_files", "establish_test_coverage"})


def directive(delta: ChangeHealthDelta, tests: dict[str, Any] | None) -> dict[str, Any]:
    """The first thing an agent reads: a verdict and what to do next.

    The verdict is decided by core. This caps it and renders it.
    """
    evidence = _test_evidence(tests)
    decided = review_directive(delta, evidence)
    return {
        "status": decided.status,
        "headline": decided.headline,
        "reasons": list(decided.reasons[:REASON_LIMIT]),
        "next_actions": _render_actions(decided, run_all=bool(evidence.run_all)),
    }


def _test_evidence(tests: dict[str, Any] | None) -> CoveringTestEvidence:
    """Translate the tool's test block into the lane core reasons over."""
    if not tests:
        # No block at all: the lane was never consulted, so there is nothing to
        # report and nothing to ask for.
        return CoveringTestEvidence()
    to_run = tuple(tests.get("tests_to_run") or ())
    state = "unavailable" if tests.get("status") == "no_index" else "available"
    run_all = None
    if tests.get("run_all"):
        run_all = (tests.get("reasons") or [UNAVAILABLE_REASON])[0]
    elif tests.get("status") == "degraded":
        run_all = tests["summary"]
    return CoveringTestEvidence(
        state=state, tests_to_run=to_run, basis=tests.get("basis"), run_all=run_all
    )


def _render_actions(decided: ReviewDirective, *, run_all: bool) -> list[str]:
    """Strings for the wire. Every cap and every join belongs here, not in core."""
    out: list[str] = []
    inspected = 0
    for action in decided.actions:
        rendered = _render_action(action, inspected, run_all)
        if rendered is None:
            continue
        if action.kind == "inspect_finding":
            inspected += 1
        out.append(rendered)
    return out


def _render_action(action: ReviewAction, inspected: int, run_all: bool) -> str | None:
    if action.kind in _STATUS_ONLY_ACTIONS:
        return None
    if action.kind == "inspect_finding":
        if inspected >= _ACTIONABLE_FINDINGS:
            return None
        return f"{action.explanation} ({action.targets[0]})"
    if action.kind == "run_tests" and action.targets:
        if run_all:  # the whole list is one batch, so it is named, not repeated
            return f"Run impacted_tests.tests_to_run first, {THEN_THE_REST}"
        return f"Run: {' '.join(action.targets[:_TESTS_SHOWN])}"
    if action.kind == "run_tests" and run_all:
        return "Run every test: impacted_tests says why."
    return action.explanation


def patch_coverage_action(block: dict[str, Any] | None) -> str | None:
    """The next action for uncovered changed lines (else partly taken ones), ``None`` without.

    Names the scope and the tests to extend from the rows' hints, riskiest
    file first, so the agent writes the missing test where the suite already
    exercises the code. Files changed since the coverage was measured carry no
    figure; ``patch_coverage.freshness`` and ``file_counts.stale_file`` say so.
    """
    uncovered = block["coverable_line_count"] - block["covered_line_count"] if block else 0
    if uncovered <= 0:
        return _partial_action(block)
    lines = f"{uncovered} changed executable line{'' if uncovered == 1 else 's'}"
    lines += _scope_words(block["scope"].get("label") or "")
    tests = _hinted_tests(block["files"])
    text = f"{lines} {'is' if uncovered == 1 else 'are'} uncovered; "
    if tests:
        return text + f"extend {', '.join(tests[:_TESTS_SHOWN])}"
    return text + "add tests for them (patch_coverage.files)"


def _partial_action(block: dict[str, Any] | None) -> str | None:
    """The next action when every changed line ran but some took only part of their branches."""
    partial = _partial_line_count(block)
    if not partial:
        return None
    lines = f"{partial} changed line{'' if partial == 1 else 's'}"
    lines += _scope_words(block["scope"].get("label") or "")
    return (
        f"{lines} ran with a branch no test took; add tests for the other way through "
        "(patch_coverage.files[].partial_ranges)"
    )


def _partial_line_count(block: dict[str, Any] | None) -> int:
    branches = (block or {}).get("branches") or {}
    return branches.get("partial_line_count") or 0


def _hinted_tests(rows: list[dict[str, Any]]) -> list[str]:
    """Each hint's first test, in row order (riskiest file first), once each."""
    firsts = (hint["tests"][0] for row in rows for hint in row.get("hints") or () if hint["tests"])
    return list(dict.fromkeys(firsts))


def _scope_words(label: str) -> str:
    """``" since origin/main"`` for a branch diff, ``" in <label>"`` otherwise."""
    if "..." in label:
        return f" since {label.split('...', 1)[0]}"
    if label == "working tree":
        return " in the working tree"
    return f" in {label}" if label else ""


def new_duplication_block(delta: ChangeHealthDelta) -> dict[str, Any]:
    """The clones the change introduces, apart from the scored delta.

    A comparison that never ran checks nothing: the block says so rather
    than reading as a clean bill.
    """
    if delta.new_duplication is None:
        return {
            "status": "unavailable",
            "reason": "No health comparison ran, so new duplication was not checked.",
            "pairs_total": 0,
            "pairs": [],
        }
    return delta.new_duplication.as_dict()


def health_delta_block(
    delta: ChangeHealthDelta, *, revspec: str | None, full: bool = False
) -> dict[str, Any]:
    """The compact delta: what got worse, how much was compared, and how sure.

    ``files`` rows leave out the structure deductions their scores already
    state; *full* keeps them.
    """
    emitted = review_order(delta.findings)[:TOP_FINDINGS_LIMIT]
    block: dict[str, Any] = {
        "status": delta.status,
        "explanation": delta.explanation,
        "basis": delta.comparison_basis,
        "introduced": delta.introduced_total,
        "worsened": delta.worsened_total,
        "resolved": delta.resolved_total,
        "by_dimension": _counts(delta.findings, "dimension"),
        "by_severity": _counts(delta.findings, "severity"),
        "scope": delta.scope.as_dict(),
        "top_findings": [finding_row(f, revspec) for f in emitted],
        "findings_total": len(delta.findings),
        "findings_emitted": len(emitted),
    }
    if delta.base is not None:
        block["base"] = delta.base.as_dict()
    if delta.head is not None:
        block["head"] = delta.head.as_dict()
    if delta.fingerprint is not None:
        block["analyzer"] = {**delta.fingerprint.as_dict(), "context": delta.context}
    if len(delta.findings) > len(emitted):
        block["findings_reduced_reason"] = "top_findings_cap"
        block["all_findings_via"] = _call(revspec, extra="include=['findings']")
    block.update(_nonzero(improved=delta.improved_total, moved=delta.moved_total))
    if delta.moved_to:
        block["moved_to"] = dict(list(delta.moved_to.items())[:MOVED_TO_LIMIT])
    if delta.files:
        block.update(_file_scores(delta.files, full=full))
    if delta.skipped:
        block["skipped"] = _skipped(delta.skipped)
    if delta.limits:
        block["limits"] = delta.limits
    return block


#: ``10 - score`` under ``structure_only``, so a default row leaves them out.
_DERIVED_FILE_FIELDS = ("base_structure", "head_structure")


def _file_scores(rows: list[FileScoreDelta], *, full: bool = False) -> dict[str, Any]:
    """The changed files' scores before and after, and their base-nloc average."""
    shown = [r.as_dict() for r in rows]
    if not full:
        shown = [
            {k: v for k, v in row.items() if k not in _DERIVED_FILE_FIELDS}
            for row in shown
        ]
    out: dict[str, Any] = {
        "score_basis": SCORE_BASIS,
        "files": shown[:FILE_ROWS_LIMIT],
        "files_total": len(rows),
    }
    change = score_change(rows)
    if change is not None:
        out["score_change"] = change.as_dict()
    return out


def changed_symbol_rows(delta: ChangeHealthDelta) -> dict[str, Any]:
    """Every symbol the diff added, edited, deleted or moved, findings or not.

    Empty when the comparison touched no symbol, so the block does not grow.
    """
    if not delta.changed_symbols:
        return {}
    rows = []
    for changed in delta.changed_symbols[:CHANGED_SYMBOLS_LIMIT]:
        row: dict[str, Any] = {
            "path": changed.path,
            "symbol": changed.symbol,
            "change": changed.change,
            "lines": [changed.start_line, changed.end_line],
        }
        if changed.moved_from:
            row["moved_from"] = {"path": changed.moved_from[0], "symbol": changed.moved_from[1]}
        rows.append(row)
    return {"changed_symbols": rows, "changed_symbols_total": len(delta.changed_symbols)}


def finding_row(
    finding: ChangeFinding, revspec: str | None, *, inspect: bool = False
) -> dict[str, Any]:
    """One surfaced finding; *inspect* adds the exact call that expands it."""
    row: dict[str, Any] = {
        "id": finding.change_finding_id,
        "change": finding.change_kind,
        "dimension": finding.dimension,
        "biomarker": finding.biomarker_type,
        "severity": finding.severity,
        "path": finding.path,
        "reason": finding.reason,
        "attribution": {
            "basis": finding.attribution_basis,
            "confidence": finding.attribution_confidence,
            "why": finding.attribution_detail,
        },
    }
    if inspect:
        row["inspect"] = _call(revspec, extra=f"finding_id={finding.change_finding_id!r}")
    if finding.suggestion and finding.suggestion != finding.reason:
        row["suggestion"] = finding.suggestion
    if finding.symbol:
        row["symbol"] = finding.symbol
    if finding.line_start is not None:
        row["lines"] = [finding.line_start, finding.line_end or finding.line_start]
    if finding.severity_before:
        row["severity_before"] = finding.severity_before
    if finding.moved_from:
        row["moved_from"] = finding.moved_from
    if finding.opportunity_id:
        row["opportunity_id"] = finding.opportunity_id
        row["opportunity_rank"] = finding.opportunity_rank
    if finding.health_reference:
        row["health_reference"] = finding.health_reference
    return row


def finding_detail(finding: ChangeFinding, revspec: str | None) -> dict[str, Any]:
    """The drill-down view: the row plus the evidence behind it."""
    row = finding_row(finding, revspec)
    row["evidence"] = finding.evidence
    row["health_impact"] = finding.health_impact
    return row


# -- internals --------------------------------------------------------------


def _nonzero(**counts: int) -> dict[str, int]:
    """Only the counts that are set, so an ordinary change's block does not grow."""
    return {name: count for name, count in counts.items() if count}


def _counts(findings: list[ChangeFinding], attribute: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for finding in findings:
        key = str(getattr(finding, attribute))
        counts[key] = counts.get(key, 0) + 1
    return counts


def _skipped(skipped: dict[str, str]) -> dict[str, Any]:
    by_reason: dict[str, int] = {}
    for reason in skipped.values():
        by_reason[reason] = by_reason.get(reason, 0) + 1
    return {"total": len(skipped), "by_reason": by_reason}


def _call(revspec: str | None, *, extra: str) -> str:
    # Single-quoted by contract (tests and clients pin it); new calls use next_call.render_call.
    ref = f"revspec={revspec!r}, " if revspec else ""
    return f"get_change_risk({ref}{extra})"
