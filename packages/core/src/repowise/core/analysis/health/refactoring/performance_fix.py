"""Structured refactoring plans for safely describable performance fixes."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from repowise.core.evidence.format_v1 import is_import_row
from repowise.core.ingestion.symbol_identity import file_of_symbol

from ..perf.actionability import BOUNDARY_NOUN, PerformanceFix
from ..perf.opportunities import PerformanceOpportunity
from ..perf.opportunity_rank import band
from .models import RefactoringSuggestion
from .preconditions import Applicability

# Per strategy: an optional step at the intervention, then one step per call
# site. Templates name the edit; the locations are the evidence's own, and
# ``{call}`` names the call each site repeats.
_STEPS: dict[str, tuple[str | None, str]] = {
    "batch_or_prefetch_io": (
        "Add a form of {sink} that takes every key at once",
        "Collect the keys before the loop and replace the per-key {call} with one batched call",
    ),
    "parallelize_independent_awaits": (
        None,
        "Run the independent {call}s concurrently, with a bound on how many at once",
    ),
    "replace_membership_collection": (None, "Build a set once before the loop and probe it"),
    "buffer_string_accumulation": (None, "Accumulate into a list and join once after the loop"),
    "shrink_lock_scope": ("Move the I/O in {sink} out of the locked section", ""),
    "push_reduction_into_query": (
        None,
        "Select one row per key in the query instead of reducing all rows here",
    ),
    "reduce_measured_self_time": (
        "Find the work {sink} repeats and cut it: cache the result, move it out "
        "of the loop that calls it, or call it less; then re-run the workload",
        "",
    ),
}
# Strategies whose edit is one per loop and variable, however many lines of
# the loop the markers fired on, with the step that names the variable.
_PER_LOOP_STEPS: dict[str, str] = {
    "replace_membership_collection": "Build a set from `{name}` once before the loop and probe it",
    "buffer_string_accumulation": "Collect `{name}` in a list and join it once after the loop",
}
# When the fix names the construct it uses, the step says it instead.
_API_STEPS: dict[str, tuple[str | None, str]] = {
    "batch_or_prefetch_io": (
        None,
        "Collect the keys before the loop and make one call with {api} in place of the "
        "per-key {call}",
    ),
    "parallelize_independent_awaits": (
        None,
        "Run the independent {call}s concurrently, each still inside {api}",
    ),
}

# What a site's loop walks, as a step names it; an unknown source adds nothing.
_ITERATES: dict[str, str] = {
    "query": "rows a query returns",
    "parameter": "a collection its caller passes in",
    "caller_key": "the rows of one key",
    "rare_subset": "the rows a filter keeps for a rare state",
    "config_table": "a registry or configuration table",
    "constant": "a fixed set",
    "listing": "a directory listing",
    "stream": "a stream as it arrives",
}


@dataclass(frozen=True, slots=True)
class PerformancePlanPolicy:
    """Whether authoritative plans are generated, and at what confidence floor.

    Read from analyzer configuration and carried to the writer that persists
    them, because that writer sees the merged stored findings and this module
    has no view of configuration.
    """

    enabled: bool = True
    min_confidence: str | None = None


def fix_steps(
    strategy: str,
    safety: str,
    intervention: str | None,
    sink: str | None,
    locations: list[dict[str, object]],
    api: str | None = None,
    boundary: str | None = None,
) -> list[dict[str, object]]:
    """Ordered edits for one plan; mechanical only when the strategy is proven.

    *sink* is the sink every site shares, or ``None``: a bulk form added to one
    member's sink would leave the other sites' calls per-key. *boundary* is the
    I/O kind every site's call reaches, which the step names.
    """
    steps = _intro_steps(strategy, intervention, sink, api)
    steps += _site_steps(strategy, safety, locations, api, boundary)
    return [{"order": index, **step} for index, step in enumerate(steps, 1)]


def _intro_steps(
    strategy: str, intervention: str | None, sink: str | None, api: str | None
) -> list[dict[str, object]]:
    """The step that comes before the sites', where the strategy has one."""
    intro, per_site = (_API_STEPS if api else _STEPS).get(strategy, (None, ""))
    steps: list[dict[str, object]] = []
    target = intervention or sink
    # With nothing to name, a site step says the whole edit; a strategy with no
    # site step keeps its intro whatever it can name.
    if intro and (target or not per_site):
        steps.append(
            {
                "action": intro.format(sink=(target or "the per-key call").rsplit("::", 1)[-1]),
                "symbol": target,
                "file_path": file_of_symbol(target) if target else None,
                "line": None,
                "applicability": "judgment",
            }
        )
    return steps


def _site_steps(
    strategy: str,
    safety: str,
    locations: list[dict[str, object]],
    api: str | None,
    boundary: str | None = None,
) -> list[dict[str, object]]:
    """One step per place that changes: a call site, or a loop and variable."""
    _, per_site = (_API_STEPS if api else _STEPS).get(strategy, (None, ""))
    if not per_site:
        return []
    applicability: Applicability = "mechanical" if safety == "proven" else "judgment"
    named = _PER_LOOP_STEPS.get(strategy)
    if named and not api:
        return [
            {
                "action": (named.format(name=edit["subject"]) if edit.get("subject") else per_site)
                + _walks(edit.get("loop_iterates")),
                "symbol": edit.get("function_name"),
                "file_path": edit.get("file_path"),
                "line": edit.get("loop_line") or edit.get("line_start"),
                **({"loop_line": edit["loop_line"]} if edit.get("loop_line") else {}),
                **({"loop_iterates": what} if (what := edit.get("loop_iterates")) else {}),
                "applicability": applicability,
            }
            for edit in _loop_edits(locations)
        ]
    return [
        {
            "action": per_site.format(
                api=api, call=_call_phrase(location.get("call"), boundary)
            )
            + _walks(location.get("loop_iterates")),
            "symbol": location.get("function_name"),
            "file_path": location.get("file_path"),
            "line": location.get("line_start"),
            **({"loop_line": location["loop_line"]} if location.get("loop_line") else {}),
            **({"loop_iterates": what} if (what := location.get("loop_iterates")) else {}),
            "applicability": applicability,
        }
        for location in locations
    ]


def _loop_edits(locations: list[dict[str, object]]) -> list[dict[str, object]]:
    """The first location of each loop and variable.

    Eight ``out +=`` lines in one loop are one edit, and so are two probes of
    one list; a second variable in the same loop is another. A location with
    no loop line (evidence stored before the walk kept one) stays an edit of
    its own, since nothing says which loop it shares.
    """
    edits: dict[tuple[object, ...], dict[str, object]] = {}
    for location in locations:
        loop = location.get("loop_line")
        key = (
            (location.get("file_path"), loop, location.get("subject"))
            if loop
            else (location.get("file_path"), None, location.get("line_start"))
        )
        edits.setdefault(key, location)
    return list(edits.values())


def _call_phrase(call: object, boundary: str | None) -> str:
    """``session.get database call``: the call and the kind of I/O it does."""
    noun = BOUNDARY_NOUN.get(boundary or "")
    return " ".join(str(part) for part in (call, noun, "call") if part)


def _walks(iterates: object) -> str:
    phrase = _ITERATES.get(iterates) if isinstance(iterates, str) else None
    return f" (the loop walks {phrase})" if phrase else ""


_EFFORT_BANDS = ((1, "S"), (3, "M"), (8, "L"))
#: Strategies sized by the work, not by the places that change: finding what a
#: measured function repeats is reading and profiling before it is one edit.
_MEASURED_EFFORT = {"reduce_measured_self_time": "M"}


def edit_effort(sites: int) -> str:
    """Effort from how many places change, not the size of the file they sit in."""
    return band(sites, _EFFORT_BANDS, "XL")


def performance_fix_suggestions(
    opportunities: Iterable[PerformanceOpportunity],
    *,
    min_confidence: str | None = None,
) -> list[RefactoringSuggestion]:
    """Convert opportunities with a safe strategy into one closed plan type.

    This is intentionally a repo-level service, not a per-file detector: one
    cross-function cause can address observations in many caller files.
    """
    confidence_order = {"low": 0, "medium": 1, "high": 2}
    floor = confidence_order.get((min_confidence or "").lower(), 0)
    out: list[RefactoringSuggestion] = []
    for opportunity in opportunities:
        if opportunity.execution_context == "test":
            continue
        fix = opportunity.fix
        confidence = "high" if fix and fix.safety == "proven" else "medium"
        if fix is None or confidence_order[confidence] < floor:
            continue
        evidence = _fixable(opportunity, fix)
        if evidence:
            out.append(_suggestion(opportunity, fix, confidence, evidence))
    return out


def _fixable(opportunity: PerformanceOpportunity, fix: PerformanceFix) -> list[dict[str, Any]]:
    """The evidence the fix applies to. A call no batch can hold shares the cause
    with calls one can, but not their edit."""
    if fix.strategy != "batch_or_prefetch_io":
        return list(opportunity.evidence)
    return [item for item in opportunity.evidence if not item.get("loop_not_batchable")]


def _intervention(opportunity: PerformanceOpportunity, fix: PerformanceFix) -> str | None:
    """Where the edit lands. A lock fix edits the lock owner, the first node of
    its proven path, never the shared sink downstream of it."""
    anchor = opportunity.evidence[0]
    if fix.strategy == "shrink_lock_scope" and anchor.get("path"):
        return anchor["path"][0]
    return opportunity.intervention_symbol


def _site_locations(evidence: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """One location per call site and loop, whatever number of markers observed it.

    ``io_in_loop`` and ``nested_loop_with_io`` both fire on one call; that is one
    edit, not two.
    """
    sites: dict[tuple[Any, Any, Any], dict[str, Any]] = {}
    for item in evidence:
        key = (item["file_path"], item.get("line_start"), item.get("loop_line"))
        site = sites.setdefault(
            key,
            {
                "file_path": item["file_path"],
                "function_name": item.get("function_name"),
                "line_start": item.get("line_start"),
                "line_end": item.get("line_end"),
                **({"loop_line": item["loop_line"]} if item.get("loop_line") else {}),
            },
        )
        if "call" not in site and (call := _site_call(item)):
            site["call"] = call
        if "subject" not in site and item.get("subject"):
            site["subject"] = item["subject"]
        if "loop_iterates" not in site and item.get("loop_iterates"):
            site["loop_iterates"] = item["loop_iterates"]
    return list(sites.values())


def _site_call(item: dict[str, Any]) -> str | None:
    """The call the site repeats: the detector's text, else the helper hop.

    A cross-function path starts at the loop's own function (``path[0]``), so
    ``path[1]`` is the helper the loop calls at this site.
    """
    path = item.get("path") or ()
    hop = path[1] if len(path) > 1 and isinstance(path[1], str) else None
    return item.get("sink_call") or (hop.rsplit("::", 1)[-1] if hop else None)


def _shared_sink(opportunity: PerformanceOpportunity) -> str | None:
    """The sink every site reaches, or ``None`` when a site has none or they differ.

    Evidence is capped; past the cap only the members' resolved sinks are known,
    so a pathless member beyond it goes unseen (ceiling: carry a has-path count).
    """
    sinks = {item["path"][-1] if item.get("path") else None for item in opportunity.evidence}
    sink = sinks.pop() if len(sinks) == 1 else None
    if opportunity.evidence_truncated and sink != opportunity.terminal_sink:
        return None
    return sink


def _measured_step(
    steps: list[dict[str, object]], opportunity: PerformanceOpportunity
) -> list[dict[str, object]]:
    """A measured hotspot's one step, said as its action row's next step when a
    rule fired on what the run measured inside the function
    (``evidence.next_step``); else the generic step stands."""
    row = opportunity.measured_row or {}
    step = row.get("next_step")
    # A statement row's step is said by the edit on its line (:func:`_statement_step`).
    if not step or not steps or row.get("statements") is not None:
        return steps
    symbol = str(steps[0].get("symbol") or "")
    name = symbol.rsplit("::", 1)[-1]
    if is_import_row(symbol):  # an import row's step names its own place
        name = ""
    action = f"In {name}, {step['next']}" if name else str(step["next"])
    return [{**steps[0], "action": action}, *steps[1:]]


def _statement_step(
    edits: list[dict[str, object]], opportunity: PerformanceOpportunity
) -> list[dict[str, object]]:
    """A cause a production statement row confirmed: the edit on the
    statement's line says the row's N+1 step; every other edit stands."""
    row = opportunity.measured_row or {}
    step = row.get("next_step") or {}
    if row.get("statements") is None or step.get("line") is None:
        return edits
    return [
        {**e, "action": str(step["next"])} if e.get("line") == step["line"] else e for e in edits
    ]


def _suggestion(
    opportunity: PerformanceOpportunity,
    fix: PerformanceFix,
    confidence: str,
    evidence: list[dict[str, Any]],
) -> RefactoringSuggestion:
    anchor = evidence[0]
    intervention = _intervention(opportunity, fix)
    target_file = file_of_symbol(intervention) if intervention else anchor["file_path"]
    in_anchor_file = target_file == anchor["file_path"]
    locations = _site_locations(evidence)
    left_out = len(_site_locations(opportunity.evidence)) - len(locations)
    # Ceiling: a left-out call past the evidence cap is still counted.
    total = max(opportunity.affected_call_sites_total - left_out, len(locations))
    files = {item["file_path"] for item in evidence}
    files_left_out = len({item["file_path"] for item in opportunity.evidence} - files)
    # A bulk form belongs on the per-key callee: the shared helper, else the one
    # sink the loop reaches. The loop's own function is where the keys are
    # collected, never what gains the bulk form.
    batched_on_helper = opportunity.intervention_kind == "shared_helper"
    intro = _intro_steps(
        fix.strategy,
        intervention if fix.strategy != "batch_or_prefetch_io" or batched_on_helper else None,
        _shared_sink(opportunity),
        fix.api,
    )
    intro = _measured_step(intro, opportunity)
    edits = _statement_step(
        _site_steps(fix.strategy, fix.safety, locations, fix.api, opportunity.boundary_kind),
        opportunity,
    )
    steps = [{"order": index, **step} for index, step in enumerate(intro + edits, 1)]
    # One edit per site, as before, less the sites a loop's one step covers.
    # Sites past the evidence cap stay one each: nothing says which share a loop.
    per_site = len(locations) if edits else 0
    sites = total - (per_site - len(edits))
    mechanical = sum(step["applicability"] == "mechanical" for step in steps)
    return RefactoringSuggestion(
        refactoring_type="performance_fix",
        file_path=target_file,
        target_symbol=intervention or str(anchor.get("function_name") or target_file),
        line_start=anchor.get("line_start") if in_anchor_file else None,
        line_end=anchor.get("line_end") if in_anchor_file else None,
        plan={
            "opportunity_id": opportunity.opportunity_id,
            "strategy": fix.strategy,
            "safety": fix.safety,
            "api": fix.api,
            "intervention_symbol": intervention,
            "affected_locations": locations,
            "affected_locations_total": total,
            "paths": [item["path"] for item in evidence if item.get("path")],
            "paths_total": opportunity.observations_total
            - (len(opportunity.evidence) - len(evidence)),
            "evidence_truncated": opportunity.evidence_truncated,
            "steps": steps,
            "mechanical_steps": mechanical,
            "judgment_steps": len(steps) - mechanical,
        },
        evidence={
            "biomarker_type": opportunity.biomarker_type,
            "biomarker_types": list(opportunity.biomarker_types),
            "boundary_kind": opportunity.boundary_kind,
            "execution_context": opportunity.execution_context,
            "provenance": opportunity.provenance,
            "reliable_entry_reachability": opportunity.reliable_entry_reachability,
            "rank_score": opportunity.rank_score,
            "rank_factors": opportunity.rank_factors,
            "rationale": fix.rationale,
            "observations_total": opportunity.observations_total,
            "affected_files_total": opportunity.affected_files_total,
        },
        # Performance is a separate score dimension and its findings
        # intentionally carry zero defect-health impact.
        impact_delta=0.0,
        effort_bucket=_MEASURED_EFFORT.get(fix.strategy)
        or edit_effort(sites + (len(intro) + per_site > len(locations))),
        blast_radius={
            "files": sorted(files),
            "file_count": max(opportunity.affected_files_total - files_left_out, len(files)),
            "call_sites": total,
        },
        confidence=confidence,
        source_biomarker=opportunity.biomarker_type,
    )


__all__ = ["PerformancePlanPolicy", "edit_effort", "fix_steps", "performance_fix_suggestions"]
