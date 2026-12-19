"""The last shaping passes over a get_health response, after every block is built."""

from __future__ import annotations

from typing import Any

from repowise.core.analysis.health.counts import COUNTS, DEFAULT_COUNTS
from repowise.core.analysis.health.scope import DEFAULT_SCOPE, SCOPES
from repowise.server.mcp_server.tool_health.paging import _stamp_collection
from repowise.server.mcp_server.tool_health.request import HealthRequest

# Orientation and caller-error reports survive any projection: without
# ``unresolved``, a typo'd target would read as an empty, healthy result.
_ALWAYS_KEPT = frozenset(
    {
        "mode",
        "targets",
        "targets_total",
        "targets_emitted",
        "unresolved",
        "unresolved_total",
        "unresolved_emitted",
        "known_modules",
        "known_modules_total",
        "known_modules_emitted",
        "unknown_include_keys",
        "unknown_include_keys_total",
        "unknown_include_keys_emitted",
        # A rejected filter value is a caller-error report too.
        "ignored_arguments",
        "ignored_arguments_hint",
        "recovery",
    }
)

# The miss seen in practice is a dimension or pillar name passed as a key.
_UNKNOWN_ONLY_HINT = (
    "`only` names response keys, such as fix_first, top_findings, "
    "performance_opportunities or refactoring_plans; a dimension such as "
    "performance is an `include` value. See docs/agent/MCP_TOOLS.md."
)

#: Keys built only when ``include`` asks (blocks.py, pillars.py): a missing
#: include, not a misspelling, is why such a key is absent.
_INCLUDE_OF_KEY = {
    **dict.fromkeys(
        ("performance_opportunities", "performance_summary", "performance_measured"),
        "performance",
    ),
    **dict.fromkeys(
        (
            "refactoring_opportunities",
            "refactoring_summary",
            "refactoring_plans",
            "suggestion_legend",
        ),
        "refactoring",
    ),
    **{
        k: k for k in ("trend", "coverage", "doc_drift", "untested_complexity", "what_if", "errors")
    },
}

#: Which control accepts each value, to name the right one for a swapped value.
_CONTROL_OF_VALUE = {**dict.fromkeys(COUNTS, "counts"), **dict.fromkeys(SCOPES, "scope")}

_PLAN_COMPANIONS = frozenset(
    {"refactoring_plans_status", "refactoring_plans_opportunities_total"}
)


def _name_rejected_controls(
    result: dict[str, Any], req: HealthRequest, reported_scope: str, reported_counts: str
) -> None:
    """A misspelled control falls back to the default, answering a different
    question under the name the caller asked for. The routes and the CLI
    reject outright; MCP cannot, so it names the value it dropped."""
    rejected = {
        name: raw
        for name, raw, resolved in (
            ("scope", req.scope, reported_scope),
            ("counts", req.counts, reported_counts),
        )
        if raw is not None and raw != resolved
    }
    if req.rejected_limit is not None:
        rejected["limit"] = req.rejected_limit
    if rejected:
        result["ignored_arguments"] = {**result.get("ignored_arguments", {}), **rejected}
    swapped = [
        f'{name}="{raw}" is a {other} value: did you mean {other}="{raw}"?'
        for name, raw in rejected.items()
        if (other := _CONTROL_OF_VALUE.get(raw)) and other != name
    ]
    if swapped:
        result["ignored_arguments_hint"] = " ".join(swapped)


def _name_uncounted_blocks(result: dict[str, Any], reported_counts: str) -> None:
    """Snapshots and the two ranked queues have no stored split to re-read, so
    they stay calibrated. Named, or a projected headline reads as if
    everything beside it were projected too."""
    if reported_counts != "code_shape":
        return
    unprojected = [
        key
        for key in ("trend", "trends", "refactoring_opportunities", "performance_opportunities")
        if key in result
    ]
    if unprojected:
        result["counts_not_applied_to"] = unprojected


def _project(
    result: dict[str, Any], req: HealthRequest, reported_scope: str, reported_counts: str
) -> dict[str, Any]:
    """Keep only what ``only`` names, plus what a caller needs to orient in it.

    ``include`` only adds blocks; ``only`` is the subtract half. Applied last
    so it can drop anything above, while ``mode`` and ``_meta`` always survive.
    """
    if not req.only:
        return result
    # Each kept list keeps its ``*_total`` siblings, so truncation stays visible,
    # and the scope its total is over, with what that scope left out.
    keep = (
        set(req.only_list)
        | _ALWAYS_KEPT
        | {f"{k}{suffix}" for k in req.only_list for suffix in _SIBLING_SUFFIXES}
    )
    # Which reading the numbers are on, only when it is not the default.
    if reported_scope != DEFAULT_SCOPE:
        keep |= {"scope"}
    if reported_counts != DEFAULT_COUNTS:
        keep |= {"counts", "unscored_files", "counts_not_applied_to"}
    if "refactoring_plans" in req.only_set:
        keep |= _PLAN_COMPANIONS
    # Name absent keys, so a misspelling is not mistaken for missing data.
    # Reported by what the caller passed, so a resolved alias is not "unknown".
    unknown = sorted(
        raw for raw, resolved in zip(req.only, req.only_list, strict=True) if resolved not in result
    )
    hint = _unknown_only_hint(req, unknown, result) if unknown else ""
    result = {k: v for k, v in result.items() if k in keep}
    if unknown:
        result["unknown_only_keys"] = unknown
        _stamp_collection(result, "unknown_only_keys", total=len(unknown))
        result["unknown_only_keys_hint"] = hint
    return result


#: Suffixes of a collection's accounting siblings, which ``only`` keeps with it.
_SIBLING_SUFFIXES = ("_total", "_emitted", "_reduced_reason", "_scope", "_hidden", "_counts")


def _targeted_keys(result: dict[str, Any]) -> list[str]:
    """The keys a targeted call can keep with ``only``. Unlike the dashboard,
    whose blocks are built on demand, a targeted result is whole before the
    projection; ``trends`` is built only when wanted, so it is always named."""
    skip = _ALWAYS_KEPT | {"_meta", "scope", "counts"}
    keys = (k for k in (*result, "trends") if k not in skip and not k.endswith(_SIBLING_SUFFIXES))
    return list(dict.fromkeys(keys))


def _unknown_only_hint(req: HealthRequest, unknown: list[str], result: dict[str, Any]) -> str:
    """The generic hint, led by the include each include-gated miss needs. A
    targeted call names its own keys (#4089): the dashboard keys the generic
    hint lists are never in a targeted response."""
    needs = [
        f'only=["{raw}"] needs include=["{include}"].'
        for raw, resolved in zip(req.only, req.only_list, strict=True)
        if raw in unknown
        and (include := _INCLUDE_OF_KEY.get(resolved))
        and include not in req.include_set
    ]
    generic = _UNKNOWN_ONLY_HINT
    if result.get("mode") == "targets":
        generic = (
            f"`only` names response keys; this call has {', '.join(_targeted_keys(result))}. "
            "A dimension such as performance is an `include` value."
        )
    return " ".join(dict.fromkeys([*needs, generic]))
