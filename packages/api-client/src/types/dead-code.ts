// ---------------------------------------------------------------------------
// Dead Code
// ---------------------------------------------------------------------------

import type { DeadCodeStatus } from "@repowise-dev/types/dead-code";

export interface DeadCodeFindingResponse {
  id: string;
  kind: string;
  file_path: string;
  symbol_name: string | null;
  symbol_kind: string | null;
  confidence: number;
  reason: string;
  lines: number | null;
  start_line: number | null;
  end_line: number | null;
  /** Effective deletion-readiness — re-derived from confidence + risk factors. */
  safe_to_delete: boolean;
  /** Why it is for review and not safe to delete; null when it is safe. Absent from older hosts. */
  review_reason?: string | null;
  /** Runtime-load risk factors that make this a review candidate, not a delete. */
  risk_factors: string[];
  /** Human-readable signals behind the finding (no-importers, age, risk). */
  evidence: string[];
  primary_owner: string | null;
  status: DeadCodeStatus;
  note: string | null;
  /** When the file was last touched — the staleness signal, not `age_days`. */
  last_commit_at: string | null;
  /** Commits to the file in the last 90 days; 0 is what earns a high confidence. */
  commit_count_90d: number;
}

export interface DeadCodePatchRequest {
  status: DeadCodeStatus;
  note?: string;
}

export interface DeadCodeSummaryResponse {
  total_findings: number;
  /** Stored findings the default list leaves out. Absent from older hosts. */
  need_a_look?: number;
  confidence_summary: Record<string, number>;
  deletable_lines: number;
  /** Findings safe to delete, the ones `deletable_lines` sums. */
  safe_to_delete_count?: number | null;
  total_lines: number;
  by_kind: Record<string, number>;
  /** ISO 8601 UTC; `null`/absent = never ran or unknown (not an all-clear). */
  analyzed_at?: string | null;
  /** Production languages the passes judge, most files first. Absent from older hosts. */
  judged_languages?: string[];
  /** Production files in languages no dead-code pass judges, by language. */
  not_judged?: Record<string, number>;
  /** Which kinds were judged and what no pass judges, in words. */
  coverage?: string | null;
}
