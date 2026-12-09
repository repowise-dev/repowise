/**
 * REST client for the change-risk endpoints.
 * Backend: packages/server/src/repowise/server/routers/git.py (risk/range) and
 * routers/code_health/coverage_routes.py (health/coverage/patch)
 */

import { apiGet } from "./client";
import type { PatchCoverageResponse } from "@repowise-dev/types/generated/http";
import type { RiskAuthority } from "@repowise-dev/types/risk-semantics";
import type { RiskDriverResponse } from "./types/git";

export interface RiskRangeParams {
  /**
   * Base revision of the comparison (branch name, sha, or ref). Omit it to
   * score `head` as one commit, which also covers a root commit.
   */
  base?: string;
  /** Head revision; the server defaults to HEAD when omitted. */
  head?: string;
  /**
   * How many recent commits to build the percentile baseline from. 0 skips
   * every percentile (risk_percentile, review_priority and
   * fix_history.percentile all come back null).
   */
  baseline?: number;
}

export interface FixHistoryFile {
  path: string;
  churn: number;
  /** Prior bug fixes on this file, recency-weighted (a year ago counts a half). */
  fix_pressure: number;
}

/**
 * Bug-fix history of the files a change touches — the part of the answer that
 * does not grow with the diff, and the part `score` cannot see.
 */
export interface FixHistory {
  /** False when the history walk could not run — not the same as "no fixes". */
  available: boolean;
  /** Churn-weighted mean fix pressure across the changed files. */
  density: number;
  /** Rank against the fix density of this repo's own recent commits; null if too few to rank. */
  percentile: number | null;
  files: FixHistoryFile[];
}

export interface RiskRangeResponse {
  /** Null when `head` was scored as a single commit. */
  base: string | null;
  head: string;
  /** Separate historical evidence about where the change lands. */
  fix_history: FixHistory;
  /** Percentile/classification authority plus explicit absolute fallback. */
  risk_authority: RiskAuthority;
  score: number;
  /** What `score` measures: diff size and spread, not where the change lands. */
  score_measures: string;
  /** The unit `score` is calibrated on: a single commit, not a whole range. */
  score_unit: string;
  risk_percentile: number | null;
  review_priority: string | null;
  classification: string | null;
  /** Absolute band, present only when there was no baseline to rank against. */
  fallback_band: string | null;
  is_fix: boolean;
  features: Record<string, number | null>;
  drivers: RiskDriverResponse[];
  /** Recent commits the percentiles were ranked against. */
  baseline_sample_size?: number;
  /** Paths left out of the score: `.riskignore`, then the request's `exclude`. */
  exclude_patterns?: string[];
  /** The ref the fix history and baseline were read at, before the change. */
  history_ref?: string | null;
  /** The commit the baseline sample ran back from; null when none was walked. */
  baseline_as_of?: string | null;
}

/** Assesses a live diff; lead with its repo-relative percentile/classification. */
export async function getRiskRange(
  repoId: string,
  params: RiskRangeParams,
): Promise<RiskRangeResponse> {
  return apiGet<RiskRangeResponse>(`/api/repos/${repoId}/risk/range`, {
    base: params.base,
    head: params.head,
    baseline: params.baseline,
  });
}

/**
 * Patch coverage of `base...head`: the share of the change's executable lines
 * the stored test coverage ran. Null when no coverage report was ingested.
 */
export async function getPatchCoverage(
  repoId: string,
  params: { base: string; head?: string },
): Promise<PatchCoverageResponse | null> {
  return apiGet<PatchCoverageResponse | null>(
    `/api/repos/${repoId}/health/coverage/patch`,
    { base: params.base, head: params.head },
  );
}
