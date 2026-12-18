"""Performance-opportunity response models: the wire shape of the three
``/health/performance-opportunities`` routes.

The payloads are built in core (``analysis/health/perf/serving.py``) and the
performance service, and these models are the contract around them. They are
declared in the order the builders emit each key, and the routes serialize
with ``response_model_exclude_unset``, so the JSON is the dict the builders
returned: a key the builder leaves out stays out, and an explicit ``null``
stays ``null``. Every model allows extra keys, so a key a builder gains
before this module names it reaches the wire rather than being dropped.

Blobs read back verbatim from stored JSON (a cause's ``facets``,
``rank_factors`` and plan steps) stay open dicts: their keys are the stored
row's, in the stored order.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from repowise.core.analysis.health.queue.counts import QueueCounts


class _Wire(BaseModel):
    model_config = ConfigDict(extra="allow")


class PerformanceFix(_Wire):
    """The supported intervention, when one is provable."""

    strategy: str
    #: Null on a stored row that has a strategy and no safety.
    safety: str | None
    rationale: str
    #: The concrete construct the edit uses, when the detector named one.
    api: str | None = None


class PerformanceWhyRanked(_Wire):
    """One rank term, the input it read, and the points it contributed."""

    factor: str
    value: Any
    points: int


class PerformanceEvidenceMark(_Wire):
    """What runtime evidence says about one cause (``serving.evidence_mark``)."""

    state: str
    basis: str | None = None
    workload: str | None = None
    workloads: list[str] | None = None


class PerformancePlanEconomics(_Wire):
    """Ranking inputs behind a stored plan, not a cost/benefit ledger."""

    effort_bucket: str | None
    benefit: float | int | None
    cost: float | int | None
    risk: float | int | None


class PerformanceSibling(_Wire):
    """Another cause observed on the same source lines."""

    opportunity_id: str
    biomarker_type: str
    strategy: str | None
    relation: str


class PerformanceValidation(_Wire):
    """How to validate the stored plan (``serving.plan_brief``)."""

    basis: str | None
    via: str | None
    total: int | None
    tests: list[str] | None
    reasons: dict[str, str] | None
    commands: list[str] | None
    prerequisite: str | None


class PerformanceOpportunityEvidence(_Wire):
    """One raw observation behind a cause (``serving.evidence_payload``)."""

    #: Null on a measured hotspot's row, which no static finding backs.
    finding_id: str | None
    file_path: str
    biomarker_type: str
    function_name: str | None
    line_start: int | None
    line_end: int | None
    reason: str | None
    #: The stored call path, as the detector wrote it.
    path: list[str | None]
    #: The stored ``resolution_basis``; ``direct`` when the finding has none.
    provenance: str | None
    #: The measurement note on a preview language cell; absent otherwise.
    preview: str | None = None


class PerformanceModelState(_Wire):
    """Whether a quoted id still names something this index can resolve."""

    state: str
    opportunity_id: str
    requested_model_version: int | None
    performance_model_version: int
    refresh_required: bool


class _OpportunityFields(_Wire):
    """``serving.serialize`` on the detail view with decisions, in its order."""

    opportunity_id: str
    performance_model_version: int
    biomarker_type: str
    biomarker_types: list[str]
    boundary_kind: str | None
    execution_context: str
    terminal_sink: str | None
    intervention_symbol: str | None
    intervention_kind: str | None
    file_path: str
    affected_call_sites_total: int
    affected_files_total: int
    observations_total: int
    #: Evidence confidence: how reliably the call path resolved.
    confidence: str
    actionability_state: str
    rank_score: int
    #: 0-based place in the list that served the row.
    rank_position: int
    why_ranked: list[PerformanceWhyRanked]
    may_lead: bool
    #: Exact stored match. Never inferred from file, marker, or rank.
    plan_id: str | None
    plan_status: str
    plan_reason: str
    lower_priority: str | None
    #: Present, and true, only on a measured hotspot with no next step.
    investigate: bool | None = None
    #: Present only when the repository has runtime evidence to say something.
    runtime_evidence: PerformanceEvidenceMark | None = None
    gain_text: str
    fix: PerformanceFix | None
    #: Present only with a stored plan.
    plan_economics: PerformancePlanEconomics | None = None
    # The detail view's fields: absent from a ``view=summary`` row.
    terminal_sinks: list[str] | None = None
    shared_path_suffix: list[str] | None = None
    resource_fingerprints: list[str] | None = None
    reliable_entry_reachability: bool | None = None
    provenance: str | None = None
    facets: dict[str, Any] | None = None
    actionability_reason: str | None = None
    prerequisites: list[str] | None = None
    rank_factors: dict[str, int] | None = None
    siblings: list[PerformanceSibling] | None = None
    #: Present only with a stored plan.
    validation: PerformanceValidation | None = None
    plan_steps: list[dict[str, Any]] | None = None


class _EvidencePage(_Wire):
    """``refactoring.serving.evidence_block``: one page of the observations."""

    evidence: list[PerformanceOpportunityEvidence]
    evidence_total: int
    evidence_emitted: int
    evidence_truncated: bool
    #: Both present only when the page stopped short of the total.
    evidence_reduced_reason: str | None = None
    evidence_next_cursor: int | None = None


class PerformanceOpportunity(_EvidencePage, _OpportunityFields):
    """One cause on a queue page, with its first evidence rows."""

    #: The measurement note on a preview language cell; absent otherwise.
    preview: str | None = None


class _DetailHead(_Wire):
    found: Literal[True]
    lifecycle_status: str
    analyzed_commit: str | None
    model_state: PerformanceModelState


class PerformanceOpportunityDetail(_EvidencePage, _DetailHead, _OpportunityFields):
    """One cause by id, with a bounded page of its evidence."""

    preview: str | None = None


class PerformanceOpportunityNotFound(_Wire):
    """An id that resolved to no stored cause, with what to do about it."""

    found: Literal[False]
    opportunity_id: str
    model_state: PerformanceModelState
    detail: str


#: ``found`` tells the two apart: each model pins it to one value.
PerformanceOpportunityDetailResponse = PerformanceOpportunityDetail | PerformanceOpportunityNotFound


class PerformanceDefaultQueue(_Wire):
    """The queue a caller gets with no filter, and what it leaves out per reason."""

    total: int
    excluded: dict[str, int]


class PerformanceGatedCount(_Wire):
    """What a language gate (or a file hold) held back."""

    count: int
    reason: str


class PerformanceOpportunitySummary(_Wire):
    """The headline over the selected context (``serving.summary_payload``).

    Only ``status`` is always sent: an index with no materialized analysis
    answers ``status``, ``reason`` and ``detail`` alone.
    """

    status: str
    performance_model_version: int | None = None
    materialized_model_version: int | None = None
    analyzed_commit: str | None = None
    total: int | None = None
    actionability: dict[str, int] | None = None
    context: dict[str, int] | None = None
    boundary: dict[str, int] | None = None
    proof: dict[str, int] | None = None
    with_plan_total: int | None = None
    default_queue: PerformanceDefaultQueue | None = None
    #: Both set when the stored rows trail the current model.
    refresh_required: bool | None = None
    reason: str | None = None
    detail: str | None = None
    #: Causes in every context; absent with no materialized analysis.
    repository_total: int | None = None
    #: Present when the headline was recounted for a context or a gate.
    gated: dict[str, PerformanceGatedCount] | None = None


class PerformanceFacetCount(_Wire):
    """One value of a filter and how many causes carry it."""

    value: str
    total: int


class PerformanceAreaFacetEntry(_Wire):
    """One area of the queried causes, with its actionability split."""

    area: str
    total: int
    actionability: dict[str, int]
    #: Present, and true, on the opened area's (or the root's) own files.
    own: bool | None = None


class PerformanceAreaFacet(_Wire):
    """The queried causes by area (``serving.area_facet``)."""

    depth: int
    items: list[PerformanceAreaFacetEntry]
    more: int
    total: int


class PerformanceOpportunityPage(_Wire):
    """One page of the queue, with the counts its controls are drawn from."""

    items: list[PerformanceOpportunity]
    total: int
    has_more: bool
    next_offset: int | None
    #: Counts per filter value, inside the requested scope and filters.
    facets: dict[str, list[PerformanceFacetCount]]
    summary: PerformanceOpportunitySummary
    #: The causes' count vocabulary over the open inventory in the queried files.
    counts: QueueCounts
    #: What a language gate held back, by language; empty when nothing was.
    gated: dict[str, PerformanceGatedCount]
    #: Causes per dashboard scope (``now``, ``production``, ``all``, and
    #: ``investigate`` when some are) before the narrowing filters.
    scopes: dict[str, int]
    areas: PerformanceAreaFacet
    #: Filter values the server did not recognize; present only when some were.
    ignored_arguments: dict[str, str] | None = None


class PerformanceOpportunityFindingsPage(_Wire):
    """One page of the raw observations behind a cause."""

    items: list[PerformanceOpportunityEvidence]
    total: int
    has_more: bool
    next_offset: int | None


__all__ = [
    "PerformanceAreaFacet",
    "PerformanceAreaFacetEntry",
    "PerformanceDefaultQueue",
    "PerformanceEvidenceMark",
    "PerformanceFacetCount",
    "PerformanceFix",
    "PerformanceGatedCount",
    "PerformanceModelState",
    "PerformanceOpportunity",
    "PerformanceOpportunityDetail",
    "PerformanceOpportunityDetailResponse",
    "PerformanceOpportunityEvidence",
    "PerformanceOpportunityFindingsPage",
    "PerformanceOpportunityNotFound",
    "PerformanceOpportunityPage",
    "PerformanceOpportunitySummary",
    "PerformancePlanEconomics",
    "PerformanceSibling",
    "PerformanceValidation",
    "PerformanceWhyRanked",
]
