"""Dataclasses returned by the health analyzer.

These are language-agnostic plain dataclasses, mirrored by SQLAlchemy ORM
counterparts in ``persistence/models.py`` (``HealthFinding``,
``HealthFileMetric``, ``HealthSnapshot``).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, NamedTuple


class Severity(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class Usage(NamedTuple):
    """How much the repository used each file and function when a pass judged them: what
    the most-used gates and the plans read. The next update compares its own with it."""

    #: Files that use each analysed file, and distinct reliable callers of each function.
    dependents: dict[str, int]
    callers: dict[str, int]
    #: What the plans of each file read of the graph (``refactoring.graph_reads``), for the
    #: files where that is something. ``None`` in an index that did not keep it.
    graph_reads: dict[str, str] | None = None
    #: A digest of what those read beside the graph's nodes and edges.
    beside_graph: str | None = None


@dataclass
class HealthFindingData:
    """One biomarker hit. Persisted as a ``HealthFinding`` row."""

    biomarker_type: str
    severity: Severity
    file_path: str
    function_name: str | None
    line_start: int | None
    line_end: int | None
    details: dict[str, Any]
    health_impact: float
    reason: str = ""
    # The finding's "home" health dimension (``defect`` / ``maintainability`` /
    # ``performance``) for per-pillar filtering. Defaults to ``defect`` - the
    # historical, surfaced pillar - so callers that don't set it are unchanged.
    dimension: str = "defect"


def primary_finding(findings: Sequence[Any]) -> Any | None:
    """The one finding that best names why a file lost points, for every surface.

    ``None`` when no finding cost any: a performance, advisory or governance
    finding is never the reason for a score. A work list asks
    :func:`work_lead`.

    The strongest **discrete** finding wins. A continuous biomarker fires on
    every file carrying its input signal, so ``coverage_gradient`` would lead
    nearly everywhere on a repo with coverage data and say nothing about why
    this file rather than any other. It still leads when nothing else cost.
    """
    from .rows import field as row_field

    return work_lead([f for f in findings if float(row_field(f, "health_impact") or 0.0) > 0])


def work_lead(findings: Sequence[Any]) -> Any | None:
    """The finding a work list names a file by. Work that costs no points (a
    query in a loop, a SQL marker) is still work, and comes before git history.
    ``None`` when every finding is advisory."""
    return lead_and_worth(findings)[0]


def lead_and_worth(findings: Sequence[Any]) -> tuple[Any | None, bool]:
    """:func:`work_lead`, and whether its function is worth breaking up
    first by the shared rule (:func:`worth.low_priority`, at the break-up bar).
    A surface that tells someone to simplify the lead asks the second."""
    from .biomarkers.registry import continuous_biomarkers
    from .governance import GOVERNANCE_BIOMARKERS
    from .rows import field as row_field
    from .scoring import HISTORY_CATEGORY, biomarker_category, finding_is_advisory

    # An advisory finding describes; it never accuses.
    candidates = [item for item in findings if not finding_is_advisory(item)]
    if not candidates:
        return None, False
    # A history marker is measured from git, so it names a file's context, not
    # something an edit changes: a code-shape finding leads it. Governance
    # markers share the category but are work: writing or updating a decision
    # clears them, so they stay eligible to lead.
    shaped = [
        item
        for item in candidates
        if biomarker_category(row_field(item, "biomarker_type")) != HISTORY_CATEGORY
        or row_field(item, "biomarker_type") in GOVERNANCE_BIOMARKERS
    ]
    candidates = shaped or candidates
    continuous = continuous_biomarkers()
    discrete = [
        item for item in candidates if row_field(item, "biomarker_type") not in continuous
    ]
    # A function worth breaking up leads its file, the largest one first: worth
    # is complexity removed, and impact cannot say so because a file's
    # deduction is shared out. A CCN 279 brain method scored 0.37 and lost the
    # lead to one 7-operator condition inside it at 0.98.
    pool = discrete or candidates
    break_up = _break_up_ccn(pool)
    # A total order: equal impacts are common (two biomarkers on one file can
    # quantise to the same deduction), and a bare ``max`` let input order pick
    # the lead, so two indexes of one tree disagreed. Severity breaks the tie
    # first; the rest only makes it stable.
    lead = min(
        pool,
        key=lambda item: (
            -break_up.get(id(item), -1),
            -float(row_field(item, "health_impact") or 0.0),
            _severity_rank(row_field(item, "severity")),
            str(row_field(item, "biomarker_type") or ""),
            row_field(item, "line_start") or 0,
            str(row_field(item, "function_name") or ""),
            # Two findings of one ``except`` line differ only here.
            str(row_field(item, "reason") or ""),
        ),
    )
    return lead, id(lead) in break_up


def _break_up_ccn(findings: Sequence[Any]) -> dict[int, int]:
    """The measured CCN of each size finding, by ``id``, whose function is worth
    breaking up first by the shared rule (:func:`worth.low_priority`, at the
    break-up bar). A function a constant-false flag switches off is left out."""
    from .rows import field as row_field
    from .worth import (
        SIZE_MARKERS,
        WORTH_MAGNITUDE,
        by_function,
        dormant,
        low_priority,
        measure,
        worth_size,
    )

    sized = [f for f in findings if row_field(f, "biomarker_type") in SIZE_MARKERS]
    out: dict[int, int] = {}
    for rows in by_function(sized).values():
        shape = measure(rows)
        if dormant(shape) or worth_size(shape) < WORTH_MAGNITUDE:
            continue
        if low_priority(row_field(rows[0], "biomarker_type"), shape) is None:
            out.update(dict.fromkeys((id(f) for f in rows), shape.get("ccn", 0)))
    return out


def _severity_rank(severity: Any) -> int:
    """Position in ``SEVERITY_ORDER`` (critical first); unknown sorts last."""
    from .aggregation import SEVERITY_ORDER

    value = str(severity or "")
    return SEVERITY_ORDER.index(value) if value in SEVERITY_ORDER else len(SEVERITY_ORDER)


def split_by_origin(findings: Iterable[Any]) -> tuple[list[Any], list[Any]]:
    """Partition findings into ``(code_shape, history)``.

    History markers are derived from git rather than from the file, so a reader
    cannot act on one: the fix for "changed with 25 other files" is not an edit.
    Surfaces that instruct rather than describe lead with the first list and
    report the second as context.
    """
    # Deferred: ``scoring`` imports this module for its data classes.
    from .rows import field as row_field
    from .scoring import HISTORY_CATEGORY, biomarker_category

    code_shape: list[Any] = []
    history: list[Any] = []
    for f in findings:
        target = (
            history
            if biomarker_category(row_field(f, "biomarker_type", "")) == HISTORY_CATEGORY
            else code_shape
        )
        target.append(f)
    return code_shape, history


def primary_biomarker_by_file(findings: Iterable[Any]) -> dict[str, str]:
    """The finding each file's work starts from, by path. See :func:`work_lead`.

    A type the finding registry withholds never leads: the refactoring surfaces
    that read this would otherwise name a finding no other surface shows.
    """
    from ..finding_registry import excluded_types

    withheld = excluded_types()
    by_file: dict[str, list[Any]] = {}
    for finding in findings:
        if finding.biomarker_type in withheld:
            continue
        by_file.setdefault(finding.file_path, []).append(finding)
    leads = {path: work_lead(items) for path, items in by_file.items()}
    return {path: lead.biomarker_type for path, lead in leads.items() if lead is not None}


@dataclass
class HealthFileMetricData:
    """Per-file aggregate. Persisted as a ``HealthFileMetric`` row."""

    file_path: str
    # ``score``, ``max_ccn`` and ``max_nesting`` are ``None`` for a file whose
    # language health has no dialect for: nothing walked it, so there is no
    # measurement to store (``has_health_dialect``).
    score: float | None
    max_ccn: int | None
    max_nesting: int | None
    nloc: int
    has_test_file: bool
    module: str | None = None
    duplication_pct: float | None = None
    line_coverage_pct: float | None = None
    branch_coverage_pct: float | None = None
    # Per-dimension scores from the three-signal split. ``score`` above stays the
    # overall surfaced number and equals ``defect_score`` for now (the overall
    # score is not blended until a later, deliberate decision). ``performance_score``
    # is ``None`` until the performance detectors land. All nullable/defaulted so
    # the split is additive.
    defect_score: float | None = None
    maintainability_score: float | None = None
    performance_score: float | None = None
    # The defect deduction split into the half a rewrite can move and the half
    # only time can. They sum to the total deduction, so ``SCORE_MAX`` minus
    # both is the file's unclamped score — the only way a file held at the
    # floor can show progress. NULL on rows written before the split.
    structure_deduction: float | None = None
    history_deduction: float | None = None
    # Whether this file is test material, decided at ingestion by the shared
    # path classifier and carried here so every surface that narrows to
    # production reads a column instead of re-deriving the answer.
    is_test: bool = False
    # Where the file's code comes from: ``production``, ``test``, ``vendored``,
    # ``docs_example``, ``generated``, ``tooling`` or ``build``
    # (:func:`repowise.core.code_origin.code_origin`). ``None`` when unknown.
    code_origin: str | None = None


@dataclass
class HealthReport:
    repo_id: str
    analyzed_at: datetime
    findings: list[HealthFindingData] = field(default_factory=list)
    metrics: list[HealthFileMetricData] = field(default_factory=list)
    # Repo-level KPIs computed by ``scoring.compute_kpis``.
    kpis: dict[str, Any] = field(default_factory=dict)
    # Per-function blame rollup rows (``git_function_blame``), derived from the
    # FULL-tier blame index. Empty on ESSENTIAL tier / when blame is absent.
    function_blame_rows: list[dict] = field(default_factory=list)
    # The files whose rows those are in full, also the ones with none.
    function_blame_files: set[str] = field(default_factory=set)
    # The repo-wide function-mod p80 this run computed over every walked
    # function. Set only when the run actually saw the whole repo, so an
    # incremental run never offers its changed-files subset for storage.
    repo_function_mod_p80: int | None = None
    # The changes of each walked file's functions (``function_churn``), by path; a
    # file without any is absent. None when the run had no blame to count them by.
    function_churn: dict[str, list[Any]] | None = None
    # Deterministic refactoring suggestions (``RefactoringSuggestion``), one
    # per detected opportunity. Produced by the refactoring layer in the same
    # per-file pass that produces findings; empty when the layer is disabled
    # or no opportunity is found. Typed ``Any`` to avoid importing the
    # refactoring package here (it imports this module).
    refactoring_suggestions: list[Any] = field(default_factory=list)
    # Resolved coverage rows ingested for this run (``FileCoverage`` with
    # canonical repo keys), plus the source format. Populated by the pipeline
    # when a coverage report is discovered/passed; the persister writes these
    # to the ``coverage_files`` table. Empty when no coverage was ingested.
    coverage_files: list[Any] = field(default_factory=list)
    coverage_format: str | None = None
    # How the ingested report mapped to the repo tree (``CoverageProvenance``:
    # formats, path counts, partial mapping #1746), for the persister to record.
    coverage_provenance: Any = None
    # Incremental writers replace all dimensions only for ``authoritative_paths``.
    # ``performance_authoritative_paths`` may be wider: the bounded execution
    # closure whose performance rows/plans were recomputed for full parity.
    authoritative_paths: set[str] = field(default_factory=set)
    performance_authoritative_paths: set[str] = field(default_factory=set)
    # Files outside both sets whose test pairing or clones this run's changes
    # moved (``neighbours.NeighbourFile``): only the markers reading those are replaced.
    neighbours: list[Any] = field(default_factory=list)
    # The plans of files outside both sets, made again whole kind by kind
    # (``neighbours.NeighbourPlans``).
    neighbour_plans: list[Any] = field(default_factory=list)
    # What an incremental run diffed, for the writer that carries each
    # function's lineage (``analysis.lineage``): the base commit, renamed
    # files ``{old: new}`` and deleted files.
    base_commit: str | None = None
    renamed_paths: dict[str, str] = field(default_factory=dict)
    deleted_paths: set[str] = field(default_factory=set)
    # Stored functions (``lineage.FunctionBody``) whose rows the prune took before this
    # report's writer could read where a function came from.
    departed_functions: Sequence[Any] = ()
    # Plan policy for the writer that persists these findings. The performance
    # plans in ``refactoring_suggestions`` above are a report-level convenience
    # built from one run's findings; the authoritative ones are generated once,
    # against the merged stored set, and need this configuration to get there.
    # Typed ``Any`` for the same reason as ``refactoring_suggestions``.
    performance_plan_policy: Any | None = None
    # ``execution_roles.ExecutionRoles`` over the whole graph, so the writer can
    # restamp stored performance findings this run did not rescan. Typed ``Any``
    # for the same reason as ``refactoring_suggestions``.
    execution_roles: Any | None = None
    # One dict per walked function symbol, for the ``function_facts`` store
    # (``HealthAnalyzer._function_fact_rows``). None when there was no graph to
    # key rows on: the writers then leave the stored rows alone.
    function_facts: list[dict] | None = None
    # Each function's nearest tests over the whole graph
    # (``function_test_map.function_test_map``), restamped onto every stored
    # row. None without a graph, like ``function_facts``.
    function_tests: dict[str, tuple] | None = None
    # What this pass judged every file by. None when it could not read some file, so the
    # next update does not take the stored rows for its answer.
    usage: Usage | None = None
    # What the loops of the files it judged asked of the models (``perf.model_reads``); a
    # partial pass gives every file's. None drops the stored ones.
    model_reads: dict[str, Any] | None = None
    # Files it could not read, and "clone detection", when another pass may do better: a
    # partial one then owes a re-score of every file.
    incomplete: frozenset[str] = frozenset()

    def follow_change(self, file_diffs: Iterable[Any], base_commit: str | None) -> None:
        """Record what the update diffed, for the writer that carries each function's lineage."""
        self.base_commit = base_commit
        self.renamed_paths = {
            fd.old_path: fd.path for fd in file_diffs if fd.status == "renamed" and fd.old_path
        }
        self.deleted_paths = {fd.path for fd in file_diffs if fd.status == "deleted"}
