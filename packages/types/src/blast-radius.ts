/**
 * Blast-radius types — mirror the OSS engine's `BlastRadius*` schemas
 * (`packages/server/src/repowise/server/schemas.py`) and the hosted
 * backend's `app/models/schemas.py` `BlastRadius*` Pydantic models.
 *
 * Both backends produce the same shape; this is the canonical TS contract.
 */

import type {
  RiskCompatibilityField,
  RiskScalarSemantics,
} from "./risk-semantics.js";
import type { ChangeReview, ReachSummary } from "./generated/http.js";

export type { ChangeReview, ChangeRiskBlock, ChangeTestsBlock, ReachSummary } from "./generated/http.js";

export interface DirectRiskEntry {
  path: string;
  /** Raw unbounded structural heuristic; compare only within this change set. */
  structural_score: number;
  /** @deprecated Exact alias of structural_score for older clients. */
  risk_score: number;
  /** Raw decayed churn sum, unbounded; use churn_percentile for 0–1 normalised rank. */
  temporal_hotspot: number;
  /** Repo-relative rank of temporal_hotspot, 0–1. Comparable as a rank, not as activity. */
  churn_percentile: number;
  /** The index's hotspot verdict: top-quartile churn AND its absolute activity floors. */
  is_hotspot: boolean;
  /** Raw graph centrality (pagerank); typically well below 1. */
  centrality: number;
}

export interface TransitiveEntry {
  path: string;
  depth: number;
  /** The file one hop nearer the change that this one imports. Only on a change analysis. */
  via?: string | null;
}

export interface CochangeWarning {
  changed: string;
  missing_partner: string;
  /** Co-change frequency count from git history. */
  score: number;
}

export interface ReviewerEntry {
  email: string;
  /** The same person's further addresses, counted in this row. Absent on older servers. */
  other_emails?: string[];
  /** Display name from git history; only on a change analysis. */
  name?: string | null;
  files: number;
  /** 0–1 fraction. UI multiplies by 100 for display. */
  ownership_pct: number;
}

export type TestRecommendationBasis = "measured" | "inferred";

export interface TestImpactEvidence {
  basis: TestRecommendationBasis;
  source_file: string;
  via: "coverage-map" | "call-graph" | "import-graph";
  /** `file` on measured evidence: a test ran the changed file, not necessarily its changed lines. */
  match?: "file" | null;
  source_format: string | null;
}

export interface TestRecommendation {
  test_id: string;
  test_file: string | null;
  repository_id: string;
  repository: string;
  /** Strongest evidence on this de-duplicated recommendation. */
  basis: TestRecommendationBasis;
  /** Every retained evidence category; measured and inferred may both occur. */
  bases: TestRecommendationBasis[];
  source_files: string[];
  /** Every changed file this test reaches, where a change reply's `source_files` names the first few. */
  source_files_total?: number | null;
  evidence: TestImpactEvidence[];
  /** A measured row whose test file is gone or changed since the coverage run. */
  stale?: boolean;
  stale_reason?: "test_file_missing" | "test_file_changed" | null;
}

export interface TestImpactResponse {
  recommendations: TestRecommendation[];
  recommendations_total: number;
  recommendations_emitted: number;
  recommendations_truncated: boolean;
  recommendations_omitted: number;
  /** Exact, mutually exclusive totals over the full recommendation population. */
  recommendations_by_primary_basis: Record<TestRecommendationBasis, number>;
  files: Array<{
    source_file: string;
    status: "measured" | "inferred" | "unknown" | "deleted";
    /** The path's transition, when the caller supplied one. */
    change_status?: string | null;
    /** False for a path the change deletes: it has no head side to cover. */
    head_present?: boolean;
    measured_tests: string[];
    measured_tests_total: number;
    inferred_tests: string[];
    inferred_tests_total: number;
  }>;
  files_total: number;
  files_without_measured_tests: string[];
  unknown_files: string[];
  /** Changed paths the change deletes. Not a coverage gap. */
  deleted_files?: string[];
  coverage: {
    status: "available" | "partial" | "unavailable" | "degraded";
    reason: string | null;
    map_present: boolean;
    pair_count: number;
    test_count: number;
    source_file_count: number;
    changed_files_total: number;
    changed_files_with_measured_tests: number;
    changed_files_without_measured_tests: number;
    ingested_at: string | null;
    source_format: string | null;
    freshness: {
      status: "current" | "stale" | "unknown";
      reason: string | null;
      ingested_commit: string | null;
      indexed_commit: string | null;
    };
    /** Stored per-file line coverage, when there is no per-test map. */
    aggregate?: {
      file_count: number;
      ingested_commit: string | null;
      freshness: "current" | "stale" | "unknown";
    } | null;
  };
  inference: {
    status: "available" | "degraded";
    reason: string | null;
    changed_files_total: number;
    changed_files_with_candidates: number;
    candidates_before_dedup: number;
  };
  analysis: {
    status: "available" | "partial" | "degraded";
    stale: boolean;
    partial: boolean;
    degraded: boolean;
    basis_categories: TestRecommendationBasis[];
  };
}

export interface BlastRadiusResponse {
  /** Per affected file; only when the request asked `with_graph`. */
  affected_signals?: AffectedSignal[];
  /** Owners of the changed files themselves; only with `with_graph`. */
  changed_owners?: ChangedOwner[] | null;
  /** Commands that run the recommended tests, one per runner; only with `with_graph`. */
  test_commands?: string[] | null;
  direct_risks: DirectRiskEntry[];
  transitive_affected: TransitiveEntry[];
  cochange_warnings: CochangeWarning[];
  recommended_reviewers: ReviewerEntry[];
  test_gaps: string[];
  /** Canonical typed test-impact population. Optional for older servers. */
  test_impact?: TestImpactResponse;
  /** Deterministic, uncalibrated structural-impact heuristic, 0–10. */
  structural_impact_score: number;
  structural_impact_band: "localized" | "moderate" | "broad";
  structural_impact_scale: RiskScalarSemantics;
  /** @deprecated Exact alias of structural_impact_score; not a probability. */
  overall_risk_score: number;
  overall_risk_score_compatibility: RiskCompatibilityField;
}

export interface BlastRadiusRequest {
  changed_files: string[];
  max_depth?: number;
  /** Also return `via` on transitive rows and `affected_signals`, for drawing. */
  with_graph?: boolean;
}

/** What the index knows about one affected file. `null` means unknown, never healthy. */
export interface AffectedSignal {
  path: string;
  is_hotspot: boolean | null;
  health_score: number | null;
  module: string | null;
  /** A test file: a test to run, never code the change reaches. Absent from older servers. */
  is_test?: boolean;
  /**
   * Whether the index has the file. False for a file new since the last
   * index run (no graph, health or owner yet); absent from older servers.
   */
  indexed?: boolean | null;
}

/** Who owns some of the changed files, by primary authorship. */
export interface ChangedOwner {
  email: string;
  /** The same person's further addresses, counted in this row. Absent on older servers. */
  other_emails?: string[];
  name: string | null;
  /** Changed files this person is the primary owner of. */
  files: number;
}

/** A `change_request` (a merge or pull request) is never listed; a link opens one. */
export type ChangeCandidateKind = "working_tree" | "branch" | "commit" | "change_request";

/** One change a reviewer can pick. `id` is what the analysis call takes back. */
export interface ChangeCandidate {
  id: string;
  kind: ChangeCandidateKind;
  label: string;
  title: string | null;
  author: string | null;
  committed_at: string | null;
  head_sha: string | null;
  /** The branch it is compared against, for a branch. */
  base: string | null;
  /** Commits only on this branch, for a branch. */
  ahead: number | null;
  files_changed: number | null;
  /** The checked-out branch, or uncommitted work in the checkout. */
  is_current: boolean;
  /** For a branch: whether it exists on the remote; local-only is often scratch work. */
  pushed?: boolean | null;
  /** For a change request: its number on the forge. */
  number?: number | null;
  /** For a change request: the commit it is compared against. */
  base_sha?: string | null;
  /** For a change request: what its forge calls one ("merge request", "pull request"). */
  change_term?: string | null;
}

export interface ChangeCandidatesResponse {
  changes: ChangeCandidate[];
  default_id: string | null;
  /** False where the server has no checkout: only indexed commits are offered. */
  working_tree_supported: boolean;
  /**
   * Whether the health check can judge a listed change. A local server needs
   * its checkout; a host that reads blobs another way says true without one.
   * Missing on an older server: read `working_tree_supported` instead.
   */
  health_check_supported?: boolean;
}

export interface ChangeBlastRadiusRequest {
  change_id: string;
  max_depth?: number;
  /** Also return `via` on each reached file, for drawing the map. */
  with_graph?: boolean;
  /** The page of `transitive_affected`: rows `offset` to `offset + limit` (server default 500, at most 5,000). */
  offset?: number;
  limit?: number;
  /** Score and select tests on a first page (default true); false when the page reads `review` on its own. */
  review?: boolean;
}

/** A change's `review` on its own (`POST /blast-radius/change/review`), as a change reply carries it. */
export interface ChangeReviewResponse {
  /** The change reviewed; a merge or pull request comes back pinned. */
  change_id: string;
  review?: ChangeReview | null;
  review_unavailable?: string | null;
}

export interface ChangeBlastRadiusResponse extends BlastRadiusResponse {
  /**
   * The change analyzed. A merge or pull request asked for by number
   * (`mr:<n>`, `pr:<n>`) comes back pinned to its two commits
   * (`mr:<n>@<base sha>...<head sha>`), so a link built from it never moves.
   */
  change_id: string;
  /** The merge or pull request, as the picker shows one; null for other kinds. */
  change?: ChangeCandidate | null;
  /** The paths analyzed, after the server's cap. */
  changed_files: string[];
  /** Every path the change touches, before the cap. */
  changed_files_total: number;
  /**
   * Every reached file; `transitive_affected` holds one page of them, and
   * `affected_signals` and `test_gaps` cover the changed files and that page.
   * Absent from older servers, which send every row.
   */
  transitive_total?: number;
  /** The `offset` of the next page; null on the last. */
  next_offset?: number | null;
  reach_summary?: ReachSummary | null;
  /** Files that usually change with a changed one and are left out; `cochange_warnings` lists the strongest pairs. */
  missing_partners_total?: number | null;
  /**
   * The change's score and tests, as `repowise risk` and `get_change_risk`
   * give them; null when git could not be read here (`review_unavailable` says why).
   */
  review?: ChangeReview | null;
  review_unavailable?: string | null;
}

/** One row the health gate weighed: a health finding or a diff-risk rule. */
export interface HealthCheckFinding {
  /** `health` or `diff-risk`. */
  source: string;
  /** The biomarker, or the diff-risk rule (added-suppression, weakened-tests, test-only-branch). */
  rule: string;
  /** The gate's level: error fails, warning warns, note informs. */
  level: "error" | "warning" | "note";
  file_path: string;
  line_number: number | null;
  symbol: string | null;
  message: string;
  fingerprint: string;
  /** Health rows: introduced, worsened, resolved, moved... */
  change_kind?: string;
  severity?: string;
  severity_before?: string;
  [key: string]: unknown;
}

export interface ChangeHealthCheckResponse {
  change_id: string;
  revspec: string;
  status: string;
  explanation: string | null;
  scope: Record<string, unknown>;
  skipped: Record<string, string>;
  findings: HealthCheckFinding[];
  gate: {
    passed: boolean;
    verdict: "pass" | "warn" | "fail";
    fail_on: string;
    fail_at: string;
    failing_count: number;
    warning_count: number;
    note_count: number;
    notes: string[];
    [key: string]: unknown;
  };
}
