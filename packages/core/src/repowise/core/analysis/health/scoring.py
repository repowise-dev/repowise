"""Per-file score aggregation + repo-level KPIs.

Each file starts at 10.0. Biomarker findings deduct; each finding's severity
deduction is scaled by its biomarker's weight, then bounded per category: the
defect score's code categories follow the saturating curve in ``shape_curve``
scaled by :data:`CATEGORY_CAPS`, history keeps a hard cap (:func:`history_cap`),
and the other dimensions cap each category. The final score is clamped to
[1.0, 10.0].
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from ..held_origins import counts_as_hotspot
from .grading import analysed_share
from .models import HealthFileMetricData, HealthFindingData, Severity
from .rows import field, scored_rows, split_unscored
from .shape_curve import continuous_base, group_by_function, saturated

if TYPE_CHECKING:
    # Annotation-only, and deliberately not imported at runtime: the biomarker
    # package reaches ingestion and the tree-sitter grammars, which the scoring
    # tables, the ranking key and the read-model folds have no use for. Keeping
    # it behind the type gate is what makes those importable on their own.
    from .biomarkers.base import BiomarkerResult

# The band every dimension's score is clamped into. Named because the floor is
# lossy — a file 12.9 points deep and one 9.1 points deep both print 1.0 — and
# the snapshot writer needs the same number to decide whose depth is worth
# recording. Values unchanged; this only stops them being written out per site.
SCORE_FLOOR: float = 1.0
SCORE_MAX: float = 10.0
# The per-file columns that carry a score or a share of one. All ``None`` on a
# file health never walked (:func:`file_score_fields`).
SCORE_FIELDS: tuple[str, ...] = (
    "score",
    "defect_score",
    "maintainability_score",
    "performance_score",
    "structure_deduction",
    "history_deduction",
)

# Per-category cap: a hard maximum for history and the non-defect dimensions,
# the curve's scale (``shape_curve.ceiling``) for every other defect category.
CATEGORY_CAPS: dict[str, float] = {
    "organizational": 3.5,
    "structural_complexity": 2.5,
    "test_coverage": 2.0,
    # Continuous coverage-gradient deduction (scales with the uncovered
    # fraction). Kept in its OWN capped category, separate from the binary
    # ``test_coverage`` gates, so the additive, monotonic coverage signal is
    # bounded on its own terms and never squeezed by - or squeezes - the
    # has-tests / hotspot gates. Calibrated offline: a per-file deduction of
    # 4.0 x uncovered_fraction (on a hard 2.0 cap) recovered
    # +0.043 corpus AUC [95% CI +0.023, +0.061] on the covered subset,
    # Popt-neutral, and is exactly zero where coverage was never ingested.
    "test_coverage_gradient": 2.0,
    "size_and_complexity": 1.5,
    "duplication": 1.0,
    # Test-quality smells are mild, advisory signals - a small cap keeps a
    # noisy test file from dominating its own health score.
    "test_quality": 0.5,
    # Error-handling anti-patterns (swallowed catch / bare except / unsafe
    # unwrap / discarded Go error) are an advisory maintainability signal,
    # not a calibrated defect predictor (AUC-neutral on the 21-repo T0
    # benchmark; size-orthogonal, least redundant signal tested). Own
    # capped category so the bounded deduction can never squeeze - or be
    # squeezed by - the predictive categories.
    "error_handling": 0.5,
}

# The one defect category derived from git rather than from the code itself.
# Splitting on it is what lets a surface say which half of the score moved: a
# refactor changes the structure half, and nothing a reader types today changes
# the history half.
HISTORY_CATEGORY = "organizational"

# History markers read how a file has been changed, not what it is, so on their
# own they measure activity: a simple file that changes often is busy, not
# broken. History therefore amplifies code risk rather than standing alone: its
# cap is 1.0 plus one point per point of structure deduction (every other defect
# category, after its curve), up to the category's 3.5. A file with no code-shape
# finding keeps at least 9.0. Against a flat 3.5 cap this costs about 0.009
# defect AUC; it is kept so a refactor can lift a file that history holds down.
HISTORY_CAP_BASE: float = 1.0
HISTORY_CAP_PER_STRUCTURE: float = 1.0
# History markers restate one another (a busy file trips churn, entropy and
# scatter together), so after the largest each one adds only this share.
HISTORY_STACK_SHARE: float = 0.25


def history_cap(structure: float) -> float:
    """The most git history may deduct from a file whose other defect
    categories deduct *structure* points."""
    return min(
        CATEGORY_CAPS[HISTORY_CATEGORY],
        HISTORY_CAP_BASE + HISTORY_CAP_PER_STRUCTURE * max(structure, 0.0),
    )


def destacked(values: Sequence[float]) -> list[float]:
    """*values* with the largest kept whole and every other one scaled by :data:`HISTORY_STACK_SHARE`."""
    if not values:
        return []
    top = max(range(len(values)), key=values.__getitem__)
    return [v if i == top else v * HISTORY_STACK_SHARE for i, v in enumerate(values)]


# Per-biomarker deduction by severity, before weights and category bounds.
_SEVERITY_DEDUCTION: dict[Severity, float] = {
    Severity.LOW: 0.3,
    Severity.MEDIUM: 0.7,
    Severity.HIGH: 1.2,
    Severity.CRITICAL: 2.0,
}

# Per-biomarker weight multiplier. Applied to the severity deduction BEFORE
# category capping, so stronger empirical predictors deduct more without
# re-tuning the severity table. Unknown biomarkers fall back to 1.0.
#
# CALIBRATED OFFLINE (2026-05-29) against a 13-repo, 5-language defect corpus
# (Python/TS/JS/Rust/Go; 830 files, 216 bug-fix-bearing). Methodology: each
# file scored at the pre-window commit T0 (no HEAD->window leakage), then an
# L2-regularized logistic regression of "received a bug-fix in (T0,T1]" on the
# per-biomarker hits PLUS an explicit NLOC control column - so each weight
# reflects the biomarker's defect lift *beyond file size*. Cross-project
# (leave-one-repo-out) pooled OOF AUC ~ 0.70. Method and later re-fits:
# docs/architecture/code-health.md. Only these learned constants ship.
#
# Mapping policy ("balanced"): positive, well-measured predictors are scaled
# into [1.0, 1.8] ∝ coefficient; biomarkers that fired widely but were weak/
# non-predictive at T0 are floored to 0.5 (kept as mild maintainability/parity
# signals, not disabled); biomarkers the benchmark could NOT measure (no
# coverage ingested -> untested_hotspot/coverage_gap; test-only assertion smells;
# too-rare churn_risk/hidden_coupling; the gate-bound code_age_volatility) keep
# their prior weight. Top calibrated predictors: co_change_scatter (1.8),
# change_entropy (1.51), ownership_risk (1.38), nested_complexity (1.34).
#
# Governance biomarkers (contradictory_decision, stale_governance,
# ungoverned_hotspot) are written by the additive governance pass after the
# per-file score pass, so their weights are documentation-only.
_BIOMARKER_WEIGHT_MULTIPLIER: dict[str, float] = {
    # --- calibrated predictors (positive lift beyond size) ---
    "co_change_scatter": 1.8,
    "change_entropy": 1.51,
    "ownership_risk": 1.38,
    "nested_complexity": 1.34,
    "complex_conditional": 1.33,
    "large_method": 1.25,
    "complex_method": 1.21,
    "function_hotspot": 1.16,
    "god_class": 1.13,
    # Prior-defect history (recent bug-fix count). Neutral weight: its 21-repo
    # coefficient is positive (+0.13 keyword labels, CI spans zero; +0.23 SZZ
    # labels) but it correlates with change_entropy and churn, so it is kept at
    # 1.0 as an interpretable finding rather than boosted.
    "prior_defect": 1.0,
    # --- kept at prior: benchmark could not fairly measure these ---
    "untested_hotspot": 1.3,  # benchmark ingests no coverage (has_test_file fallback only)
    "churn_risk": 1.2,  # fired in too few repos to calibrate
    "code_age_volatility": 1.1,  # gate unmet at T0 across the corpus
    # --- floored: fired widely but weak / non-predictive at T0 ---
    "developer_congestion": 0.5,  # was 1.5 - the HEAD-leakage hero; weak under T0
    "primitive_obsession": 0.5,
    "dry_violation": 0.5,
    "knowledge_loss": 0.4,  # confirmed weak-negative since Phase 1
    # Error-handling anti-patterns: maintainability flag, NOT a fitted
    # predictor - deliberately excluded from the calibration roster (same
    # treatment as governance biomarkers). Floored weight + LOW severity
    # (0.3 x 0.5 = 0.15/finding) + the 0.5 category scale keep the impact
    # under about 1.5 points per file regardless of hit count.
    "error_handling": 0.5,
    # (coverage_gap, large_assertion_block, duplicated_assertion_block
    #  default to 1.0 - kept at prior)
    # Governance - additive pass, weights are informational
    "contradictory_decision": 1.0,
    "stale_governance": 0.9,
    "ungoverned_hotspot": 0.7,
}

# Map biomarker name -> category. Kept here (single source of truth)
# rather than on each biomarker class because some biomarkers naturally
# span categories and we may want to retune without re-deploying.
_BIOMARKER_CATEGORY: dict[str, str] = {
    "brain_method": "structural_complexity",
    "low_cohesion": "structural_complexity",
    "god_class": "structural_complexity",
    "nested_complexity": "structural_complexity",
    "repeated_nesting": "structural_complexity",
    "complex_conditional": "structural_complexity",
    "complex_method": "size_and_complexity",
    "large_method": "size_and_complexity",
    "primitive_obsession": "size_and_complexity",
    "dry_violation": "duplication",
    "untested_hotspot": "test_coverage",
    "coverage_gap": "test_coverage",
    # Advisory (deducts nothing); filed with the coverage markers it explains.
    "untested_complexity": "test_coverage",
    "coverage_gradient": "test_coverage_gradient",
    "developer_congestion": "organizational",
    "knowledge_loss": "organizational",
    # Advisory (deducts nothing); kept here so history-grouped surfaces file it.
    "hidden_coupling": "organizational",
    "function_hotspot": "organizational",
    "code_age_volatility": "organizational",
    "ownership_risk": "organizational",
    "churn_risk": "organizational",
    "change_entropy": "organizational",
    "co_change_scatter": "organizational",
    "prior_defect": "organizational",
    "large_assertion_block": "test_quality",
    "duplicated_assertion_block": "test_quality",
    # Never reaches a deduction; mapped so category-grouped surfaces do not
    # file it under the ``size_and_complexity`` default.
    "assertion_free_test": "test_quality",
    "mock_saturated_test": "test_quality",
    "error_handling": "error_handling",
    # Governance biomarkers - written by the additive governance pass
    "ungoverned_hotspot": "organizational",
    "stale_governance": "organizational",
    "contradictory_decision": "organizational",
    # Advisory Apex markers; one family so grouped surfaces file them together.
    "apex_soql_injection": "apex",
    "apex_missing_sharing": "apex",
    "apex_hardcoded_id": "apex",
    "apex_see_all_data": "apex",
    # Advisory COBOL marker.
    "cobol_unstructured_flow": "cobol",
}


# ---------------------------------------------------------------------------
# Per-dimension scoring (defect / maintainability / performance)
# ---------------------------------------------------------------------------
#
# The surfaced health score is the DEFECT score. ``maintainability`` and
# ``performance`` are independent, independently-capped signals derived from the
# same biomarker stream, and they never feed back into ``defect``; the frozen
# reference in ``tests/unit/health/test_scoring_dimensions`` locks that.

DIMENSIONS: tuple[str, ...] = ("defect", "maintainability", "performance")

# The one dimension that does not score. Deliberately NOT in ``DIMENSIONS``,
# which is exactly the set ``score_file`` returns a number for: keeping it out
# means there is no weight, category or cap table it can acquire. A marker homes
# here when no defect corpus labels what it measures, or when a held-out test
# found no defect signal in it. It still carries a severity, a reason and a home
# for display.
ADVISORY_DIMENSION: str = "advisory"

# Every dimension label a finding may carry, scored or not. Surfaces that filter
# or display by dimension read this; scoring reads ``DIMENSIONS``.
ALL_DIMENSIONS: tuple[str, ...] = (*DIMENSIONS, ADVISORY_DIMENSION)

# Findings here carry a zero ``health_impact``, so they must stay out of
# anything ranked or totalled by impact. ``performance`` deducts on its own
# pillar only; ``advisory`` does not deduct at all.
ZERO_IMPACT_DIMENSIONS: frozenset[str] = frozenset({"performance", ADVISORY_DIMENSION})

# Which dimensions each biomarker's deduction feeds. Biomarkers not listed here
# contribute to ``defect`` only - the historical behaviour, since every
# biomarker has always counted toward the single score. The maintainability
# smells the defect calibration floored to 0.5 (because they don't predict bugs)
# get their full weight back in ``maintainability``; the structural smells are
# genuine defect predictors AND core maintainability signals, so they count
# toward both.
_BIOMARKER_DIMENSIONS: dict[str, set[str]] = {
    # Floored-in-defect maintainability smells -> full weight in maintainability.
    "primitive_obsession": {"defect", "maintainability"},
    "dry_violation": {"defect", "maintainability"},
    "error_handling": {"defect", "maintainability"},
    # Structural smells: calibrated defect predictors that are ALSO core
    # maintainability signals - they contribute to both dimensions.
    "god_class": {"defect", "maintainability"},
    "large_method": {"defect", "maintainability"},
    "nested_complexity": {"defect", "maintainability"},
    # The rest of the pure code-shape markers. Maintainability is the pillar a
    # refactor is supposed to move, so every marker a reader can fix by
    # rewriting the code belongs in it - a method too complex to follow is a
    # maintainability problem whether or not it is also a defect predictor.
    "complex_method": {"defect", "maintainability"},
    "complex_conditional": {"defect", "maintainability"},
    # Performance-risk detectors contribute to ``performance`` ONLY. They are
    # NOT defect predictors and must never move the surfaced (defect) score -
    # that exclusion is what keeps the defect golden guarantee intact.
    "io_in_loop": {"performance"},
    "string_concat_in_loop": {"performance"},
    "blocking_sync_in_async": {"performance"},
    # Phase 6 dialect markers (Java/Go/Rust) - performance-only.
    "regex_compile_in_loop": {"performance"},
    "defer_in_loop": {"performance"},
    # Phase 7a loop markers - performance-only, same as the originals.
    "resource_construction_in_loop": {"performance"},
    "lock_in_loop": {"performance"},
    "serial_await_in_loop": {"performance"},
    "unbounded_read_reduced_in_memory": {"performance"},
    "lazy_load_in_loop": {"performance"},
    "membership_test_against_list_in_loop": {"performance"},
    # Phase 7b centrality-gated moat markers - performance-only.
    "nested_loop_with_io": {"performance"},
    "nested_loop_quadratic": {"performance"},
    "hot_path_sync_io": {"performance"},
    "blocking_io_under_lock": {"performance"},
    # Phase 7d language-specific markers - performance-only.
    "list_insert_zero_in_loop": {"performance"},
    "pd_concat_in_loop": {"performance"},
    "pandas_iterrows_in_loop": {"performance"},
    "json_parse_in_loop": {"performance"},
    "array_spread_in_reduce": {"performance"},
    "goroutine_in_unbounded_loop": {"performance"},
    # SQL markers - uncalibrated by construction (no defect corpus covers
    # procedural SQL), so they are maintainability/performance-only. Every
    # sql_* name MUST be listed here: an unlisted biomarker defaults into
    # ``defect`` and would break the golden guarantee.
    "sql_high_complexity": {"maintainability"},
    "sql_select_star": {"maintainability"},
    "sql_update_delete_without_where": {"maintainability"},
    "sql_cartesian_join": {"performance"},
    # Advisory. Must also appear in ``_ADVISORY_HOME``: the two tables are
    # independent, and a marker in only one of them still deducts from defect.
    "assertion_free_test": {ADVISORY_DIMENSION},
    "mock_saturated_test": {ADVISORY_DIMENSION},
    # Near-chance defect AUC alone, and dropping it was non-inferior on a fresh
    # 12-repo pre-registered test (docs/architecture/code-health.md).
    "hidden_coupling": {ADVISORY_DIMENSION},
    # Fires only beside complex_method and large_method on the same function, so
    # scoring it charged that function twice; dropping it moved no defect AUC.
    "brain_method": {ADVISORY_DIMENSION},
    # A blind precision study judged 7 of 24 findings real: it fires on short
    # functions with a few simple loops. Dropping it with four other weak markers
    # cost 0.004 defect AUC.
    "repeated_nesting": {ADVISORY_DIMENSION},
    # A blind precision study (705 cards, 64 repos) judged 7 of 39 findings
    # worth acting on; defect AUC as a flag 0.527. Listed, never deducted.
    "low_cohesion": {ADVISORY_DIMENSION},
    # Its two inputs already deduct: complexity through complex_method, missing
    # coverage through coverage_gap and coverage_gradient. Uncalibrated; it ranks
    # which complex functions most need tests rather than moving the score.
    "untested_complexity": {ADVISORY_DIMENSION},
    # Uncalibrated Apex markers: findings only until a defect corpus covers them.
    "apex_soql_injection": {ADVISORY_DIMENSION},
    "apex_missing_sharing": {ADVISORY_DIMENSION},
    "apex_hardcoded_id": {ADVISORY_DIMENSION},
    "apex_see_all_data": {ADVISORY_DIMENSION},
    # Uncalibrated COBOL marker: GO TO and ALTER already add cognitive points.
    "cobol_unstructured_flow": {ADVISORY_DIMENSION},
}

# Maintainability per-biomarker weight multipliers. Expert-set by definition -
# the defect calibration does not apply to a non-defect signal. The smells the
# defect score floors to 0.5 deduct at FULL weight (1.0) here; the structural
# duals stay at 1.0 too. Tuned only against the maintainability cap budget
# below, never against the defect corpus. Unknown biomarkers fall back to 1.0.
_MAINTAINABILITY_WEIGHT_MULTIPLIER: dict[str, float] = {
    "primitive_obsession": 1.0,
    "dry_violation": 1.0,
    "error_handling": 1.0,
    "god_class": 1.0,
    "large_method": 1.0,
    "nested_complexity": 1.0,
    "complex_method": 1.0,
    "complex_conditional": 1.0,
    # SQL smells ship advisory (0.7) pending a precision spot-check on a
    # migrations-heavy corpus, mirroring how new perf markers land.
    "sql_high_complexity": 0.7,
    "sql_select_star": 0.7,
    "sql_update_delete_without_where": 0.7,
}

# Maintainability category per biomarker - an OWN table, independent of the
# defect category map, so the two dimensions can be retuned separately.
_MAINTAINABILITY_CATEGORY: dict[str, str] = {
    "god_class": "structural_complexity",
    "nested_complexity": "structural_complexity",
    "large_method": "structural_complexity",
    "complex_conditional": "structural_complexity",
    "complex_method": "size_and_complexity",
    "primitive_obsession": "size_and_complexity",
    "dry_violation": "duplication",
    "error_handling": "error_handling",
    # SQL smells share one capped category so a smell-dense migrations dir
    # can't dominate the maintainability score.
    "sql_high_complexity": "sql",
    "sql_select_star": "sql",
    "sql_update_delete_without_where": "sql",
}

# Maintainability per-category caps. Bounded so no single category dominates the
# maintainability score, mirroring the defect cap discipline but on the
# maintainability dimension's own budget.
_MAINTAINABILITY_CATEGORY_CAPS: dict[str, float] = {
    "structural_complexity": 4.0,
    "size_and_complexity": 2.0,
    "duplication": 2.0,
    "error_handling": 2.0,
    "sql": 2.0,
}

# A finding's single "home" dimension, used for display and per-pillar
# filtering. Biomarkers that exist ONLY as maintainability signals home there;
# the structural duals and every calibrated predictor home to ``defect`` (their
# primary, calibrated role). Multi-dimension membership for scoring lives in
# ``_BIOMARKER_DIMENSIONS`` - this label is just the finding's primary bucket.
_MAINTAINABILITY_HOME: frozenset[str] = frozenset(
    {
        "primitive_obsession",
        "dry_violation",
        "error_handling",
        "sql_high_complexity",
        "sql_select_star",
        "sql_update_delete_without_where",
    }
)


# ---------------------------------------------------------------------------
# Performance dimension (PR3). Originally shipped at a small, ADVISORY weight
# (a single 1.0 category cap), which left the pillar reading near-perfect even
# on repos dense with open perf findings. With the cross-function pass landed
# (PR4) and per-marker precision multipliers in place, the cap is raised to
# 2.0 so open findings visibly move the score - still a deliberately
# conservative ceiling for this first release (a file loses at most two
# points regardless of hit count). Raising it further to a co-equal budget
# waits on corpus precision data for the remaining advisory markers.
# ---------------------------------------------------------------------------

# Per-biomarker weight on the performance dimension; 0.0 lists a finding
# without deducting. Unknown biomarkers fall back to 1.0.
_PERFORMANCE_WEIGHT_MULTIPLIER: dict[str, float] = {
    # Listed, never scored (0.0). A blind study of 705 findings on 64 repositories
    # judged these worth acting on: io_in_loop 1 of 50, lock_in_loop 0 of 26,
    # string_concat_in_loop 1 of 25, membership_test_against_list_in_loop 1 of 11,
    # list_insert_zero_in_loop 0 of 3, nested_loop_with_io 0 of 3. The code is
    # real, but on a cold path (setup, once per connection, the error path) that
    # the detectors cannot tell from a hot one. They keep the ``performance``
    # home, not ``advisory``: the performance queue and the call-path closure
    # select findings by that home.
    "io_in_loop": 0.0,
    "lock_in_loop": 0.0,
    "string_concat_in_loop": 0.0,
    "membership_test_against_list_in_loop": 0.0,
    "list_insert_zero_in_loop": 0.0,
    "nested_loop_with_io": 0.0,
    "blocking_sync_in_async": 0.7,
    # Phase 7a markers. Ship at advisory weight pending each one's Phase-0 gate
    # (MARKER_BACKLOG.md); promote to full weight where corpus precision >= 70%.
    # resource_construction is the highest-confidence (classified constructor),
    # serial_await the lowest (cannot prove iteration independence).
    # Phase 6 dialect markers. Both are high-precision syntactic shapes (Go
    # `go vet`/`gocritic` ship defer-in-loop; the regex marker gates on a static
    # literal pattern in Java/Go/Rust). Ship advisory pending this session's
    # test-repo gate; bounded by the perf category cap either way.
    "regex_compile_in_loop": 0.6,
    "defer_in_loop": 0.6,
    "resource_construction_in_loop": 0.7,
    "serial_await_in_loop": 0.4,
    # Phase 7b markers. Ship at advisory weight pending each one's Phase-0 gate
    # (MARKER_BACKLOG.md / PHASE7B_LABELS.md). blocking_io_under_lock is
    # high-confidence by construction (a sink under a held lock); the
    # centrality-gated pair are advisory (the gate is precision, but the
    # algorithmic cost is context-bound).
    "blocking_io_under_lock": 0.6,
    "hot_path_sync_io": 0.5,
    "nested_loop_quadratic": 0.4,
    # Phase 7d language-specific markers. Ship advisory pending each one's gate
    # (MARKER_BACKLOG.md / PHASE7D); pd.concat (O(n^2) by construction) carries
    # slightly more weight than the moderate-precision json_parse /
    # goroutine-spawn ones.
    "pd_concat_in_loop": 0.6,
    # ``iterrows`` is a documented pandas anti-pattern, high-precision by the
    # distinctive method name; advisory pending corpus volume (no pandas in the
    # OSS gate corpus — by-construction, like pd_concat).
    "pandas_iterrows_in_loop": 0.6,
    "array_spread_in_reduce": 0.5,
    "json_parse_in_loop": 0.4,
    "goroutine_in_unbounded_loop": 0.4,
    # SQL comma-join with no predicate: high-precision by AST shape, advisory
    # weight pending a corpus spot-check like every new perf marker.
    "sql_cartesian_join": 0.6,
    # Advisory pending a corpus precision gate, like every new perf marker.
    "unbounded_read_reduced_in_memory": 0.4,
    # Advisory for an ORM without a held-out measurement; see the per-ORM table below.
    "lazy_load_in_loop": 0.4,
}

# Per-finding weight for a marker whose precision differs by ORM, keyed by the
# finding's ``details["orm"]``. One marker, one id: the ORM is a fact on the
# finding, not a second marker. Django measured 29/32 = 90.6% (Wilson LB 75.8%)
# on a fresh held-out sample (2026-09-26), which clears the 90% bar; SQLAlchemy
# (20/24, n < 30) has no tier yet and keeps the marker weight above.
_PERFORMANCE_ORM_WEIGHT: dict[str, dict[str, float]] = {
    "lazy_load_in_loop": {"django": 0.7},
}

# All perf biomarkers share one ``performance`` category, so the single cap
# below bounds the entire dimension's deduction.
_PERFORMANCE_CATEGORY: dict[str, str] = {
    "io_in_loop": "performance",
    "string_concat_in_loop": "performance",
    "blocking_sync_in_async": "performance",
    "regex_compile_in_loop": "performance",
    "defer_in_loop": "performance",
    "resource_construction_in_loop": "performance",
    "lock_in_loop": "performance",
    "serial_await_in_loop": "performance",
    "membership_test_against_list_in_loop": "performance",
    "nested_loop_with_io": "performance",
    "nested_loop_quadratic": "performance",
    "hot_path_sync_io": "performance",
    "blocking_io_under_lock": "performance",
    "list_insert_zero_in_loop": "performance",
    "pd_concat_in_loop": "performance",
    "pandas_iterrows_in_loop": "performance",
    "json_parse_in_loop": "performance",
    "array_spread_in_reduce": "performance",
    "goroutine_in_unbounded_loop": "performance",
    "sql_cartesian_join": "performance",
    "unbounded_read_reduced_in_memory": "performance",
    "lazy_load_in_loop": "performance",
}

# One bounded performance category cap. 2.0 is a deliberately conservative
# first-release ceiling: enough for open findings to register on the pillar,
# small enough that an all-advisory marker set cannot crater a file. Upgrade
# path: raise toward the defect-style multi-point budget once the remaining
# advisory markers clear their corpus precision gates (MARKER_BACKLOG.md).
_PERFORMANCE_CATEGORY_CAPS: dict[str, float] = {
    "performance": 2.0,
}

# Perf biomarkers home to ``performance`` for display / per-pillar filtering.
_PERFORMANCE_HOME: frozenset[str] = frozenset(
    {
        "io_in_loop",
        "string_concat_in_loop",
        "blocking_sync_in_async",
        "regex_compile_in_loop",
        "defer_in_loop",
        "resource_construction_in_loop",
        "lock_in_loop",
        "serial_await_in_loop",
        "membership_test_against_list_in_loop",
        "nested_loop_with_io",
        "nested_loop_quadratic",
        "hot_path_sync_io",
        "blocking_io_under_lock",
        "list_insert_zero_in_loop",
        "pd_concat_in_loop",
        "pandas_iterrows_in_loop",
        "json_parse_in_loop",
        "array_spread_in_reduce",
        "goroutine_in_unbounded_loop",
        "sql_cartesian_join",
        "unbounded_read_reduced_in_memory",
        "lazy_load_in_loop",
    }
)

# The display half of the pairing above; ``test_advisory_dimension.py`` locks
# the two together for every registered biomarker.
_ADVISORY_HOME: frozenset[str] = frozenset(
    {
        "assertion_free_test",
        "mock_saturated_test",
        "hidden_coupling",
        "brain_method",
        "repeated_nesting",
        "low_cohesion",
        "untested_complexity",
        "apex_soql_injection",
        "apex_missing_sharing",
        "apex_hardcoded_id",
        "apex_see_all_data",
        "cobol_unstructured_flow",
    }
)

# Marker -> languages where it is listed but never scored: a cell whose measured
# precision falls short in those languages only. Data only; an entry needs its
# numbers (findings judged, worth acting on) in docs/architecture/code-health.md
# §5.4. Within a listed language the marker behaves exactly like one in
# ``_ADVISORY_HOME``; findings stored that way carry the ``advisory`` dimension,
# which is what row-reading surfaces check (:func:`finding_is_advisory`).
# Keys are file language tags (``.tsx`` is ``typescript``, ``.jsx`` ``javascript``).
# Only markers without defect signal are listed; complex_method,
# nested_complexity and large_method keep their weight in every language.
_ADVISORY_BY_LANGUAGE: dict[str, frozenset[str]] = {
    "complex_conditional": frozenset(
        {
            "c",
            "cpp",
            "csharp",
            "dart",
            "fsharp",
            "go",
            "java",
            "javascript",
            "kotlin",
            "objectivec",
            "php",
            "python",
            "ruby",
            "rust",
            "typescript",
        }
    ),
    "god_class": frozenset({"csharp", "kotlin", "python", "scala", "typescript"}),
    "primitive_obsession": frozenset(
        {
            "c",
            "cpp",
            "csharp",
            "java",
            "javascript",
            "php",
            "python",
            "rust",
            "scala",
            "swift",
            "typescript",
        }
    ),
}


# The inverse: marker -> the only languages where it scores; everywhere else it
# behaves like an ``_ADVISORY_BY_LANGUAGE`` cell. For a marker whose findings
# are mostly not worth acting on (dry_violation 7 of 64, error_handling 6 of 54
# judged) but whose flag still ranks defects in one language: dry_violation in
# TypeScript (flag AUC 0.571, 32% of files), error_handling in Python (0.641,
# 28%). There each keeps its floored weight (code-health.md §5.4).
_SCORED_ONLY_IN: dict[str, frozenset[str]] = {
    "dry_violation": frozenset({"typescript"}),
    "error_handling": frozenset({"python"}),
}

#: File tags whose files are parsed as TypeScript buffers: a Vue or Svelte SFC
#: blanks its template and style so the script blocks sit at byte-identical
#: offsets in a valid TS buffer (``languages/specs/vue.py``, ``specs/svelte.py``).
#: Their per-language cells are therefore the typescript cells; the alias keeps
#: a ``.vue`` / ``.svelte`` file from scoring differently from the ``.ts`` it
#: contains (code-health.md §5.4).
_SCRIPT_LANGUAGE_ALIAS: dict[str, str] = {
    "vue": "typescript",
    "svelte": "typescript",
}


def _advisory_in(name: str, language: str | None) -> bool:
    if language is None:
        return False
    language = _SCRIPT_LANGUAGE_ALIAS.get(language, language)
    if name in _SCORED_ONLY_IN:
        return language not in _SCORED_ONLY_IN[name]
    return language in _ADVISORY_BY_LANGUAGE.get(name, ())


def severity_deduction(sev: Severity) -> float:
    return _SEVERITY_DEDUCTION.get(sev, 0.5)


def biomarker_weight(name: str) -> float:
    """Per-biomarker multiplier; 1.0 for unknown biomarkers."""
    return _BIOMARKER_WEIGHT_MULTIPLIER.get(name, 1.0)


def biomarker_category(name: str) -> str:
    """Default to ``size_and_complexity`` for unknown biomarkers."""
    return _BIOMARKER_CATEGORY.get(name, "size_and_complexity")


def history_biomarkers() -> frozenset[str]:
    """Every biomarker in :data:`HISTORY_CATEGORY`, for a query that filters by name."""
    return frozenset(n for n, c in _BIOMARKER_CATEGORY.items() if c == HISTORY_CATEGORY)


def dimensions_for(name: str, language: str | None = None) -> set[str]:
    """Dimensions a biomarker's deduction contributes to.

    Unlisted biomarkers default to ``{"defect"}`` (the historical single score).
    Performance-only detectors map to ``{"performance"}`` and are deliberately
    excluded from ``defect`` - that exclusion is what keeps the defect golden
    guarantee intact. *language* applies ``_ADVISORY_BY_LANGUAGE`` and
    ``_SCORED_ONLY_IN``.
    """
    if _advisory_in(name, language):
        return {ADVISORY_DIMENSION}
    return _BIOMARKER_DIMENSIONS.get(name, {"defect"})


def biomarker_dimension(name: str, language: str | None = None) -> str:
    """The finding's single 'home' dimension for display / per-pillar filtering."""
    if name in _ADVISORY_HOME or _advisory_in(name, language):
        return ADVISORY_DIMENSION
    if name in _PERFORMANCE_HOME:
        return "performance"
    if name in _MAINTAINABILITY_HOME:
        return "maintainability"
    return "defect"


#: Categories whose markers read the code's shape: what a refactor changes.
CODE_SHAPE_CATEGORIES: frozenset[str] = frozenset(
    {"structural_complexity", "size_and_complexity", "duplication", "error_handling"}
)

#: The most severe a code-shape marker reads where work is ranked or listed.
SHAPE_SEVERITY_CAP = "high"


def is_code_shape(name: str) -> bool:
    """True for a scored marker a refactor fixes: not history, coverage,
    performance or advisory."""
    return biomarker_dimension(name) in ("defect", "maintainability") and (
        biomarker_category(name) in CODE_SHAPE_CATEGORIES
    )


def ranked_severity(name: str, severity: str | None) -> str | None:
    """*severity* as work is ranked and shown: a critical code-shape marker
    reads :data:`SHAPE_SEVERITY_CAP`.

    Detectors tag a long method critical, and an active repository writes many
    a week; ranked as critical they would outrank a defect. The stored severity
    keeps its calibrated deduction (``_SEVERITY_DEDUCTION``).
    """
    if severity == "critical" and is_code_shape(name):
        return SHAPE_SEVERITY_CAP
    return severity


def is_advisory(name: str) -> bool:
    """True when *name* is a non-scoring marker (see ``ADVISORY_DIMENSION``)."""
    return name in _ADVISORY_HOME


def finding_is_advisory(finding: Any) -> bool:
    """True for a stored finding that scores nothing: an advisory marker, or one
    stored as advisory for its file's language (``_ADVISORY_BY_LANGUAGE``)."""
    return (
        is_advisory(field(finding, "biomarker_type", "") or "")
        or field(finding, "dimension", None) == ADVISORY_DIMENSION
    )


def maintainability_weight(name: str) -> float:
    """Maintainability multiplier; 1.0 for unknown biomarkers."""
    return _MAINTAINABILITY_WEIGHT_MULTIPLIER.get(name, 1.0)


def maintainability_category(name: str) -> str:
    """Default to ``size_and_complexity`` for unknown biomarkers."""
    return _MAINTAINABILITY_CATEGORY.get(name, "size_and_complexity")


def performance_weight(name: str, orm: str | None = None) -> float:
    """Performance multiplier; 1.0 for unknown biomarkers.

    *orm* is the finding's ``details["orm"]``: a marker measured per ORM carries
    that ORM's weight, and falls back to the marker's own for any other.
    """
    by_orm = _PERFORMANCE_ORM_WEIGHT.get(name, {})
    if orm in by_orm:
        return by_orm[orm]
    return _PERFORMANCE_WEIGHT_MULTIPLIER.get(name, 1.0)


def performance_category(name: str) -> str:
    """Default to ``performance`` for unknown biomarkers (single capped category)."""
    return _PERFORMANCE_CATEGORY.get(name, "performance")


# Per category: ``(index into the scored results, weighted deduction)``.
_Entries = dict[str, list[tuple[int, float]]]
# A category's total from its raw sum and its cap.
_Settle = Callable[[float, float], float]


def _weighted(
    results_list: list[BiomarkerResult],
    weight_fn: Callable[[BiomarkerResult], float],
    shaped: bool,
) -> list[float]:
    """Each finding's ``base x weight``; *shaped* applies the code-shape rules (``shape_curve``)."""
    out: list[float] = []
    for r in results_list:
        # A continuous ``deduction`` override (coverage scaled by the uncovered
        # fraction) takes the place of the severity table, so its impact stays linear.
        base = r.deduction if r.deduction is not None else severity_deduction(r.severity)
        if shaped and r.deduction is None:
            critical = r.severity == Severity.CRITICAL
            base = continuous_base(r.biomarker_type, base, critical, r.details)
        out.append(base * weight_fn(r))
    if shaped:
        group_by_function([(r.biomarker_type, r.function_name) for r in results_list], out)
    return out


def _by_category(
    results_list: list[BiomarkerResult], weighted: list[float], category_fn: Callable[[str], str]
) -> _Entries:
    raw: _Entries = {}
    for idx, (r, d) in enumerate(zip(results_list, weighted, strict=True)):
        raw.setdefault(category_fn(r.biomarker_type), []).append((idx, d))
    return raw


def _condition(
    raw: _Entries,
    caps: dict[str, float],
    conditioned_cap: tuple[str, Callable[[float], float]],
    settle: _Settle,
) -> dict[str, float]:
    """De-stack the conditioned category in place and return its live cap."""
    cond_cat, cap_fn = conditioned_cap
    others = sum(
        settle(sum(d for _, d in entries), caps.get(cat, 1.0))
        for cat, entries in raw.items()
        if cat != cond_cat
    )
    if cond_cat in raw:
        idxs, values = zip(*raw[cond_cat], strict=True)
        raw[cond_cat] = list(zip(idxs, destacked(values), strict=True))
    return {cond_cat: cap_fn(others)}


def _settled(
    entries: list[tuple[int, float]], cap: float, settle: _Settle, per_result: list[float]
) -> float:
    """Write each entry's share of the settled category total; return that total."""
    cat_sum = sum(d for _, d in entries)
    total = settle(cat_sum, cap)
    scale = total / cat_sum if cat_sum > 0 else 0.0
    for idx, d in entries:
        per_result[idx] = d * scale
    return total


def _score_dimension(
    results_list: list[BiomarkerResult],
    weight_fn: Callable[[BiomarkerResult], float],
    category_fn: Callable[[str], str],
    caps: dict[str, float],
    conditioned_cap: tuple[str, Callable[[float], float]] | None = None,
    *,
    shaped: bool = False,
) -> tuple[float, list[float]]:
    """Aggregate one dimension's deductions -> ``(score, per_result_deductions)``.

    The single, shared scoring kernel: weight each finding, accumulate per
    category, cap each category, clamp to ``[1.0, 10.0]``. Every dimension runs
    the identical algorithm against its own weight / category / cap tables.

    *conditioned_cap* ``(category, cap_fn)`` de-stacks that one category's
    findings (:func:`destacked`) and replaces its cap with ``cap_fn(sum of every
    other category's total)``; only the defect dimension uses it, for the
    history category. *shaped* (defect only) applies ``shape_curve``: continuous
    critical severity, per-function grouping, and the saturating curve in place
    of every other category's hard cap.
    """
    raw = _by_category(results_list, _weighted(results_list, weight_fn, shaped), category_fn)
    settle: _Settle = saturated if shaped else min
    cap_for = _condition(raw, caps, conditioned_cap, settle) if conditioned_cap else {}
    per_result = [0.0] * len(results_list)
    total = 0.0
    for cat, entries in raw.items():
        if cat in cap_for:
            total += _settled(entries, cap_for[cat], min, per_result)
        else:
            total += _settled(entries, caps.get(cat, 1.0), settle, per_result)
    score = max(SCORE_FLOOR, min(SCORE_MAX, SCORE_MAX - total))
    return score, per_result


def remap_severities(
    results: list[BiomarkerResult],
    overrides: dict[str, Severity] | None,
) -> list[BiomarkerResult]:
    """Return *results* with biomarker severities relabeled per *overrides*.

    A user ``severity_overrides`` map (from ``.repowise/health-rules.json``)
    relabels a biomarker's severity, which changes its deduction via the fixed
    ``_SEVERITY_DEDUCTION`` table — the only sanctioned tuning knob. Numeric
    weight multipliers and category caps are NEVER affected (they are the
    calibrated constants the benchmark rests on). Findings that carry a
    continuous ``deduction`` override (``coverage_gradient``) are left
    untouched: their magnitude does not come from the severity table.
    """
    if not overrides:
        return results
    out: list[BiomarkerResult] = []
    for r in results:
        target = overrides.get(r.biomarker_type)
        if target is not None and r.deduction is None and target != r.severity:
            out.append(replace(r, severity=target))
        else:
            out.append(r)
    return out


def score_file(
    results: Iterable[BiomarkerResult], language: str | None = None
) -> tuple[dict[str, float | None], list[float]]:
    """Aggregate biomarker hits into per-dimension scores in ``[1.0, 10.0]``.

    Returns ``(scores, defect_deductions)`` where:

    - ``scores`` maps each dimension in ``DIMENSIONS`` to its score.
      ``scores["defect"]`` is the surfaced score. ``scores["performance"]``
      is 10.0 for a file with no perf findings; perf detectors deduct under
      one ``performance`` cap (2.0) and never blend into ``defect``.
    - ``defect_deductions`` is each finding's contribution to the DEFECT score
      after grouping and category bounds, parallel to *results*. It populates
      ``HealthFindingData.health_impact``, a defect-pillar quantity.

    *language* is the file's, for ``_ADVISORY_BY_LANGUAGE``.
    """
    results_list = list(results)

    def dims(r: BiomarkerResult) -> set[str]:
        return dimensions_for(r.biomarker_type, language)


    # Only biomarkers whose dimensions include ``defect`` deduct here.
    # ``defect_deductions`` stays parallel to the full ``results_list`` (others
    # get 0.0) so ``attach_impacts`` can zip 1:1.
    defect_idx = [
        i for i, r in enumerate(results_list) if "defect" in dims(r)
    ]
    defect_results = [results_list[i] for i in defect_idx]
    defect_score, defect_sub = _score_dimension(
        defect_results,
        lambda r: biomarker_weight(r.biomarker_type),
        biomarker_category,
        CATEGORY_CAPS,
        conditioned_cap=(HISTORY_CATEGORY, history_cap),
        shaped=True,
    )
    defect_deductions = [0.0] * len(results_list)
    for sub_i, orig_i in enumerate(defect_idx):
        defect_deductions[orig_i] = defect_sub[sub_i]

    maint_results = [r for r in results_list if "maintainability" in dims(r)]
    maint_score, _ = _score_dimension(
        maint_results,
        lambda r: maintainability_weight(r.biomarker_type),
        maintainability_category,
        _MAINTAINABILITY_CATEGORY_CAPS,
    )

    # PERFORMANCE: now that the detectors are registered, every file is measured
    # - a clean file scores 10.0 (no perf findings), not ``None``.
    perf_results = [r for r in results_list if "performance" in dims(r)]
    perf_score, _ = _score_dimension(
        perf_results,
        lambda r: performance_weight(r.biomarker_type, (r.details or {}).get("orm")),
        performance_category,
        _PERFORMANCE_CATEGORY_CAPS,
    )

    scores: dict[str, float | None] = {
        "defect": defect_score,
        "maintainability": maint_score,
        "performance": perf_score,
    }
    return scores, defect_deductions


def deduction_split(findings: Iterable[Any]) -> tuple[float, float]:
    """``(structure, history)`` defect deduction over already-scored findings.

    Reads each finding's stored ``health_impact``, so the two halves sum to the
    file's total deduction and ``SCORE_MAX`` minus that sum is its unclamped
    score. Governance findings carry no impact and so fall out on their own.
    """
    structure = history = 0.0
    for f in findings:
        impact = float(field(f, "health_impact", 0.0) or 0.0)
        if biomarker_category(field(f, "biomarker_type", "")) == HISTORY_CATEGORY:
            history += impact
        else:
            structure += impact
    return round(structure, 3), round(history, 3)


def _rounded(value: float | None) -> float | None:
    return round(value, 2) if value is not None else None


def file_score_fields(
    analysed: bool, scores: dict[str, float | None], findings: Iterable[Any]
) -> dict[str, float | None]:
    """The score columns one file stores, from its scored findings.

    A file health never walked (*analysed* false: its language has no dialect,
    see ``has_health_dialect``) gets ``None`` in every one, since a number
    would be a default dressed as a measurement (a mechanical 10.0). Its
    findings still stand: the history markers read git rather than the parse.
    """
    if not analysed:
        return dict.fromkeys(SCORE_FIELDS)
    structure, history = deduction_split(findings)
    return {
        "score": _rounded(scores["defect"]),
        "defect_score": _rounded(scores["defect"]),
        "maintainability_score": _rounded(scores["maintainability"]),
        "performance_score": _rounded(scores["performance"]),
        "structure_deduction": structure,
        "history_deduction": history,
    }


def unclamped_score(structure: float | None, history: float | None) -> float | None:
    """The score a file would carry without the floor, or ``None`` if unrecorded.

    The floor is lossy: a file 12.9 points deep and one 9.1 points deep both
    print 1.0, so neither can show progress until it climbs back over the floor.
    """
    if structure is None and history is None:
        return None
    return round(SCORE_MAX - (structure or 0.0) - (history or 0.0), 2)


def attach_impacts(
    results: list[BiomarkerResult], deductions: list[float], language: str | None = None
) -> list[HealthFindingData]:
    """Lift ``BiomarkerResult`` -> ``HealthFindingData`` with impact attached;
    *language* is the file's, as passed to :func:`score_file`."""
    out: list[HealthFindingData] = []
    for r, d in zip(results, deductions, strict=True):
        out.append(
            HealthFindingData(
                biomarker_type=r.biomarker_type,
                severity=r.severity,
                file_path="",  # filled by engine
                function_name=r.function_name,
                line_start=r.line_start,
                line_end=r.line_end,
                details=r.details,
                health_impact=round(d, 3),
                reason=r.reason,
                dimension=biomarker_dimension(r.biomarker_type, language),
            )
        )
    return out


def _weight(row: Any) -> int:
    """One row's NLOC weight, floored at 1 so no file weighs nothing."""
    return max(int(field(row, "nloc", 0) or 0), 1)


def _row_score(row: Any) -> float:
    return float(field(row, "score", SCORE_MAX))


def nloc_weighted_attr(rows: list[HealthFileMetricData], attr: str) -> float | None:
    """NLOC-weighted average of one metric attribute, skipping ``None`` values.

    Returns ``None`` when no row carries the attribute (e.g. a repo whose
    ``maintainability_score`` predates the split) so the KPI reads "not measured"
    rather than a misleading perfect 10.0.
    """
    scored = [r for r in rows if field(r, attr, None) is not None]
    if not scored:
        return None
    total_w = sum(_weight(r) for r in scored)
    if total_w == 0:
        return sum(float(field(r, attr)) for r in scored) / len(scored)
    return sum(float(field(r, attr)) * _weight(r) for r in scored) / total_w


def headline_split(rows: Sequence[Any]) -> tuple[float | None, float | None]:
    """NLOC-weighted ``(structure, history)`` halves of the headline deduction.

    The stored halves are unclamped, so a file under the floor holds more
    points than its score lost. Each file's halves are scaled to its floored
    deficit (``SCORE_MAX - score``) so the two always add up to ``SCORE_MAX``
    minus the headline. ``(None, None)`` until every scored file carries the
    split: halves over a subset would not add up to the headline.
    """
    split = scored_rows(rows)
    if not split or any(
        field(r, "structure_deduction", None) is None and field(r, "history_deduction", None) is None
        for r in split
    ):
        return None, None
    structure = history = 0.0
    for r in split:
        s = float(field(r, "structure_deduction", 0.0) or 0.0)
        h = float(field(r, "history_deduction", 0.0) or 0.0)
        scale = (SCORE_MAX - _row_score(r)) / (s + h) if s + h > 0 else 0.0
        structure += s * scale * _weight(r)
        history += h * scale * _weight(r)
    total_w = sum(_weight(r) for r in split)
    return structure / total_w, history / total_w


def nloc_weighted_score(rows: list[HealthFileMetricData]) -> float:
    """NLOC-weighted mean of ``score``, weighting each file by ``max(nloc, 1)``.

    Rows with no score (a language health has no dialect for) are left out.
    Returns 10.0 for an empty input. Callers that can distinguish "nothing to
    average" from "averaged to a perfect score" should check emptiness first —
    :func:`hotspot_health` does exactly that.
    """
    rows = scored_rows(rows)
    if not rows:
        return 10.0
    total_w = sum(_weight(r) for r in rows)
    if total_w == 0:
        return sum(_row_score(r) for r in rows) / len(rows)
    return sum(_row_score(r) * _weight(r) for r in rows) / total_w


def hotspot_health(
    metrics: list[HealthFileMetricData],
    hotspot_paths: set[str],
) -> float | None:
    """The repo's hotspot health: NLOC-weighted score over its hotspot files.

    **This is the only implementation of that question.** Four places computed
    it and two more read a persisted copy. Of the four, two averaged the top 25%
    of files *by NLOC*, which ranks size rather than churn and so answers a
    different question: measured against this definition across 42 local
    indexes they differed on all 42, median 2.67 points of 10, worst 6.46, and
    read *higher* on 31 — the wrong definition was also the flattering one. The
    other two agreed here and differed only over what to say when a repo has no
    hotspot files. Anything that wants this number calls here.

    *hotspot_paths* is the set git flagged ``is_hotspot``: top-quartile churn
    **and** the absolute activity floors from issue #361.

    ``None`` means the repo has no scored hotspot files at all, which is a real answer
    and not a failure — a repo with no recent churn has nothing to be a hotspot.
    It is kept distinct from a low score on purpose: averaging an empty set
    yields 10.0, and reporting that would tell a user their hotspots are perfect
    when they have none. :func:`compute_kpis` and the persisted snapshot carry
    the ``None`` through unchanged.

    Only the hotspots the hotspot list shows count (:func:`hotspot_rows`), so
    the figure averages the files a surface's hotspot count names.
    """
    rows = hotspot_rows(scored_rows(metrics), hotspot_paths)
    if not rows:
        return None
    return round(nloc_weighted_score(rows), 2)


def hotspot_rows(metrics: Iterable[Any], hotspot_paths: set[str]) -> list[Any]:
    """The rows of *metrics* that are hotspots in the hotspot list's scope.

    ``count_hotspots`` and ``held_origins.counts_as_hotspot`` leave out tests,
    docs examples, build, data, vendored and generated files by their stored
    ``code_origin``. Every hotspot KPI averages this same set, so "average of
    the 17 files" averages those 17, not every flagged file.
    """
    return [
        m
        for m in metrics
        if field(m, "file_path") in hotspot_paths
        and counts_as_hotspot(True, field(m, "code_origin", None), field(m, "is_test", None))
    ]


def production_average(metrics: Iterable[Any]) -> tuple[float | None, int]:
    """``(score, file count)`` over the scored production files in *metrics*.

    The only implementation of ``production_average``. Production is the file
    set ``worst_performer`` is picked from (``ranking.split_in_scope``), so
    tests, tooling, build scripts, vendored, generated and docs example files
    are all left out. The score is ``None`` when no production file is scored.
    """
    # Imported here: ``ranking`` reads this module's score ceiling.
    from .ranking import split_in_scope

    production, _ = split_in_scope(scored_rows(metrics))
    if not production:
        return None, 0
    return round(nloc_weighted_score(production), 2), len(production)


def _empty_kpis(unanalysed: int) -> dict[str, object]:
    """KPIs with no scored file: the headline is ``None``, never 10.0.

    Data, markup and config files never get a metric row (``scope.scores_language``),
    so a repository of only those arrives here with no rows at all, the same as
    an empty one. Neither has code to score. ``snapshot_fields`` writes no trend
    point for a ``None`` average, so no column needs a stand-in number."""
    return {
        "hotspot_health": None,
        "average_health": None,
        "unanalysed_file_count": unanalysed,
        "analysed_share": analysed_share(0, unanalysed),
        "worst_performer_path": None,
        "worst_performer_score": None,
        "worst_test_path": None,
        "worst_test_score": None,
        "file_count": 0,
        **dict.fromkeys(
            (
                "maintainability_average",
                "maintainability_hotspot",
                "performance_average",
                "performance_hotspot",
                "structure_average",
                "structure_hotspot",
                "history_average",
                "history_hotspot",
                "production_average",
            )
        ),
        "production_file_count": 0,
    }


def compute_kpis(
    metrics: list[HealthFileMetricData],
    hotspot_paths: set[str],
    *,
    unanalysed: int = 0,
    deductions: Mapping[str, float] | None = None,
) -> dict[str, object]:
    """Repo-level KPIs derived from per-file metrics.

    - ``hotspot_health``: NLOC-weighted average over the files in *hotspot_paths*
      the hotspot list shows (:func:`hotspot_rows`), ``None`` when none is scored.
      The ``*_hotspot`` KPIs below average the same files.
    - ``average_health``: NLOC-weighted average over all files.
    - ``worst_performer``: the worst file in Fix first's scope + score, and
      ``worst_test_performer`` the worst test, as ``ranking.worst_in_scope``
      names them; *deductions* (``ranking.deduction_by_path``) breaks score
      ties the way every ranked list does.
    - ``maintainability_average`` / ``maintainability_hotspot``: the same two
      NLOC-weighted averages over the per-file ``maintainability_score``, so the
      maintainability pillar surfaces a repo headline alongside the defect one.
      ``None`` when no file carries a maintainability score.
    - ``performance_average`` / ``performance_hotspot``: the same two
      NLOC-weighted averages over the per-file ``performance_score`` (static
      performance RISK), so the performance pillar surfaces a repo headline too.
      ``None`` when no file carries a performance score.
    - ``structure_average`` / ``history_average`` and their hotspot pair: the
      headline's two halves, in deduction points, so a surface can say which
      one is holding the score down. They sum to ``SCORE_MAX`` minus the
      matching headline (``headline_split``). ``None`` until files carry the split.
    - ``production_average``: ``average_health`` over production code, the
      files ``worst_performer`` is picked from (``ranking.split_in_scope``):
      no tests, tooling, build, vendored, generated or docs example files.
    - ``unanalysed_file_count``: files stored with no score because health has
      no dialect for their language. Every KPI above leaves them out; when no
      file is scored at all, the two headline averages are ``None``.
    - ``analysed_share``: scored files over all code files (``grading.analysed_share``),
      which decides whether the headline carries a band. *unanalysed* counts
      unscored files a caller already took out of *metrics*, so a narrowed
      recompute keeps the share of the population it narrowed.
    """
    metrics, left_out = split_unscored(metrics)
    unanalysed += left_out
    if not metrics:
        return _empty_kpis(unanalysed)

    hotspots = hotspot_rows(metrics, hotspot_paths)

    # Imported here: ``ranking`` reads this module's score ceiling.
    from .ranking import worst_kpis

    production, production_count = production_average(metrics)
    maint_avg = nloc_weighted_attr(metrics, "maintainability_score")
    maint_hotspot = nloc_weighted_attr(hotspots, "maintainability_score")
    perf_avg = nloc_weighted_attr(metrics, "performance_score")
    perf_hotspot = nloc_weighted_attr(hotspots, "performance_score")
    splits: dict[str, float | None] = {}
    for scope, rows in (("average", metrics), ("hotspot", hotspots)):
        splits[f"structure_{scope}"], splits[f"history_{scope}"] = headline_split(rows)
    return {
        "hotspot_health": hotspot_health(metrics, hotspot_paths),
        "average_health": round(nloc_weighted_score(metrics), 2),
        **worst_kpis(metrics, deductions or {}),
        "file_count": len(metrics),
        "maintainability_average": round(maint_avg, 2) if maint_avg is not None else None,
        "maintainability_hotspot": round(maint_hotspot, 2) if maint_hotspot is not None else None,
        "performance_average": round(perf_avg, 2) if perf_avg is not None else None,
        "performance_hotspot": round(perf_hotspot, 2) if perf_hotspot is not None else None,
        **{k: round(v, 2) if v is not None else None for k, v in splits.items()},
        "production_average": production,
        "production_file_count": production_count,
        "unanalysed_file_count": unanalysed,
        "analysed_share": analysed_share(len(metrics), unanalysed),
    }
