import type { Severity } from "../../health/tokens";

/** One finding on the file: the one that opened the card. */
export interface FileCardFinding {
  label: string;
  severity: Severity;
  /** The line as shown, `~12` when it could not be confirmed. */
  line?: number | string | null;
  /** A quiet qualifier beside the line, such as "unconfirmed". */
  note?: string | null;
  snippet?: string | null;
}

/**
 * Universal file overview shape — render whatever sections have data.
 * Hosts pass undefined to hide a section. Designed to be assembled from
 * data already on the page (no extra fetches required) but also fine to
 * source from dedicated endpoints.
 */
export interface FileCardData {
  file_path: string;
  language?: string;
  summary?: string;

  /** Shown first, above everything else about the file. */
  finding?: FileCardFinding;

  /** Git / churn / ownership signals. */
  git?: {
    churn_percentile?: number;
    commit_count_90d?: number;
    lines_added_90d?: number;
    lines_deleted_90d?: number;
    bus_factor?: number;
    primary_owner?: string | null;
    is_hotspot?: boolean;
    temporal_hotspot_score?: number | null;
    /** Counted bug fixes in the trailing defect window. */
    prior_defect_count?: number;
    /** A recency claim, so consumers only show it with `last_fix_at` beside it. */
    bug_magnet?: boolean;
    last_fix_at?: string | null;
  };

  /** Documentation status. When `has_doc` is false the card says so. */
  docs?: {
    has_doc: boolean;
    doc_url?: string;
    freshness_pct?: number; // 0–100
    last_updated?: string;
  };

  /** Symbols summary. */
  symbols?: {
    total: number;
    top?: Array<{ id: string; name: string; kind?: string; importance?: number }>;
  };

  /** Dead-code findings affecting this file. */
  deadCode?: {
    findings_count: number;
    reclaimable_lines?: number;
  };

  /** Decisions affecting this file (from affected_modules_json). */
  decisions?: {
    count: number;
    titles?: string[];
  };

  /** Security findings on this file. */
  security?: {
    findings_count: number;
    critical_count?: number;
  };
}

/** Structural subset of a hotspot row needed to build a FileCardData. */
export interface HotspotLike {
  file_path: string;
  churn_percentile?: number;
  commit_count_90d?: number;
  lines_added_90d?: number;
  lines_deleted_90d?: number;
  bus_factor?: number;
  primary_owner?: string | null;
  is_hotspot?: boolean;
  temporal_hotspot_score?: number | null;
  prior_defect_count?: number;
  bug_magnet?: boolean;
  last_fix_at?: string | null;
}

/**
 * Map a hotspot row to the universal file-card shape (git section only).
 * Undefined fields are dropped so the result satisfies
 * `exactOptionalPropertyTypes`.
 */
export function hotspotToFileCard(h: HotspotLike): FileCardData {
  const git: NonNullable<FileCardData["git"]> = {};
  if (h.churn_percentile !== undefined) git.churn_percentile = h.churn_percentile;
  if (h.commit_count_90d !== undefined) git.commit_count_90d = h.commit_count_90d;
  if (h.lines_added_90d !== undefined) git.lines_added_90d = h.lines_added_90d;
  if (h.lines_deleted_90d !== undefined) git.lines_deleted_90d = h.lines_deleted_90d;
  if (h.bus_factor !== undefined) git.bus_factor = h.bus_factor;
  if (h.primary_owner !== undefined) git.primary_owner = h.primary_owner;
  if (h.is_hotspot !== undefined) git.is_hotspot = h.is_hotspot;
  if (h.temporal_hotspot_score !== undefined)
    git.temporal_hotspot_score = h.temporal_hotspot_score;
  if (h.prior_defect_count !== undefined) git.prior_defect_count = h.prior_defect_count;
  if (h.bug_magnet !== undefined) git.bug_magnet = h.bug_magnet;
  if (h.last_fix_at !== undefined) git.last_fix_at = h.last_fix_at;
  return { file_path: h.file_path, git };
}

export interface FileCardLinks {
  /** The file's own page: the card is a preview of it. */
  file?: string;
  graph?: string;
  docs?: string;
  blastRadius?: string;
  symbols?: string;
  decisions?: string;
  security?: string;
  deadCode?: string;
}
