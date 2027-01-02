/**
 * Canonical dead-code finding types.
 *
 * Canonical source: engine `DeadCodeFindingResponse` + `DeadCodeSummaryResponse`.
 * Some downstream pipelines emit extra raw-shape fields (`evidence`,
 * `age_days`) — preserved here as optional so consumer adapters don't lose
 * information when normalising. `package` was dropped: it duplicated the
 * first segment of `file_path`.
 */

import type { GatedByLanguage } from "./health.js";

export type DeadCodeStatus = "open" | "acknowledged" | "resolved" | "false_positive";

/**
 * The one set of confidence boundaries, mirroring the engine.
 *
 * `HIGH` is `SAFE_CONFIDENCE_THRESHOLD` in
 * `core/analysis/dead_code/risk_factors.py`: below it nothing is ever
 * safe to delete, and the summary endpoint counts the same way
 * (`persistence/crud/analysis/dead_code.py`). `MEDIUM` is `LIST_FLOOR`, the
 * list endpoint's default `min_confidence`: a stored finding under it is less
 * certain and is only counted (`need_a_look`) until `STORED` is asked for.
 *
 * Three surfaces used to disagree about these numbers, which put one 0.72
 * finding in "high" on the summary card, "Medium" in the breakdown grid, and
 * an unremarkable colour in the table while wearing a green Candidate badge.
 */
export const DEAD_CODE_CONFIDENCE = {
  /** The least for safe to delete; matches SAFE_CONFIDENCE_THRESHOLD. */
  HIGH: 0.7,
  /** Floor of the default list; matches LIST_FLOOR. */
  MEDIUM: 0.5,
  /** The `min_confidence` that lists every stored finding; matches RISK_CAP_CONFIDENCE. */
  STORED: 0.4,
} as const;

/** Which tier a confidence falls in, using the boundaries above. */
export function deadCodeConfidenceTier(confidence: number): "high" | "medium" | "low" {
  if (confidence >= DEAD_CODE_CONFIDENCE.HIGH) return "high";
  if (confidence >= DEAD_CODE_CONFIDENCE.MEDIUM) return "medium";
  return "low";
}

/**
 * Human-readable label per runtime-load risk factor.
 *
 * Mirrors `_FACTOR_BLURB` in `core/analysis/dead_code/risk_factors.py`, which
 * is where the engine's own evidence line gets its wording. The slugs are an
 * API vocabulary, not English: joining them straight into a sentence renders
 * "Runtime-load risk (config, asset)" where the engine says
 * "configuration, runtime-loaded web asset".
 *
 * Keyed on every tag `path_risk_factors` can emit; a contract test
 * (`tests/unit/dead_code/test_confidence_parity.py`) fails when the two key
 * sets drift, so a new engine factor cannot ship without a label here.
 */
export const DEAD_CODE_RISK_FACTOR_LABELS: Record<string, string> = {
  config: "configuration",
  environment: "environment/bootstrap",
  bootstrap: "bootstrap/entry-point",
  database: "database/schema",
  script: "script/task",
  asset: "runtime-loaded web asset",
  aura: "Salesforce Aura bundle",
};

/** Label for one risk factor, falling back to the raw slug for an unknown tag. */
export function deadCodeRiskFactorLabel(factor: string): string {
  return DEAD_CODE_RISK_FACTOR_LABELS[factor] ?? factor;
}

export interface DeadCodeFinding {
  id: string;
  kind: string;
  file_path: string;
  symbol_name: string | null;
  symbol_kind: string | null;
  confidence: number;
  reason: string;
  /** Lines the finding covers; null when they could not be counted. */
  lines: number | null;
  /**
   * Effective deletion-readiness — high confidence AND no runtime-load risk
   * factors. Re-derived server-side, not the raw persisted boolean.
   */
  safe_to_delete: boolean;
  /** Why it is for review and not safe to delete; null when it is safe. Absent from older hosts. */
  review_reason?: string | null;
  /**
   * Runtime-load risk factors (config / bootstrap / database / environment /
   * script / asset). Non-empty means a review candidate, never
   * safe to delete.
   */
  risk_factors?: string[];
  primary_owner: string | null;
  status: DeadCodeStatus;
  note: string | null;
  /**
   * When the file was last touched. This is the staleness signal, and it is
   * not `age_days`: that is measured from the *first* commit, so it answers
   * "how old is this file" rather than "how long has this been dead". The two
   * disagree on 75% of findings, so never label `age_days` as deadness.
   */
  last_commit_at?: string | null;
  /** Commits to the file in the last 90 days; 0 is what earns a high confidence. */
  commit_count_90d?: number;
  /** Raw engine artifact fields — present in some downstream pipelines, optional here. */
  evidence?: string[] | null;
  age_days?: number | null;
  /** The measurement note when the row's language cell is served as a preview;
   *  null or absent for a validated cell. */
  preview?: string | null;
}

export interface DeadCodePatchInput {
  status: DeadCodeStatus;
  note?: string;
}

export interface DeadCodeSummary {
  /** The default list; the counts below cover it too. */
  total_findings: number;
  /** Stored findings the default list leaves out. Absent from older hosts. */
  need_a_look?: number;
  confidence_summary: Record<string, number>;
  deletable_lines: number;
  /** Findings safe to delete, the ones `deletable_lines` sums. Absent from older hosts. */
  safe_to_delete_count?: number | null;
  total_lines: number;
  /** What the list of each kind holds. A dead file's symbols count here, not in `total_findings`. */
  by_kind: Record<string, number>;
  /**
   * ISO 8601 UTC time dead-code analysis last ran. `null` means no run is
   * recorded, which is not an all-clear. Absent means the host does not
   * report it, and a zero then reads as clean.
   */
  analyzed_at?: string | null;
  /** What a language gate held back, by language. Empty or absent when nothing was. */
  gated?: GatedByLanguage;
  /** Open findings outside production code (docs examples, samples), by origin. */
  outside_production?: Record<string, number>;
  /**
   * Production languages the passes judge, most files first. Empty means no
   * production code was judged, so a zero is no all-clear. Absent from older hosts.
   */
  judged_languages?: string[];
  /** Production files in languages no pass judges, by language. */
  not_judged?: Record<string, number>;
}
