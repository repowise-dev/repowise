import type { WorkspaceRepoEntry } from "@repowise-dev/api-client/types";
import type { ExtractionDiagnostics } from "@repowise-dev/types/workspace";
import { GOOD_MIN, formatScore } from "@repowise-dev/types/health";

export interface HealthRow {
  alias: string;
  /** 0-10. */
  score: number;
  /** The score a week ago, 0-10; null when none can be compared with this one. */
  before: number | null;
}

/** The repositories with a health score, lowest first. The wire carries 0-100. */
export function healthRows(repos: readonly WorkspaceRepoEntry[]): HealthRow[] {
  return repos
    .flatMap((r) =>
      r.health_score == null
        ? []
        : [{ alias: r.alias, score: r.health_score / 10, before: r.health_week_ago == null ? null : r.health_week_ago / 10 }],
    )
    .sort((a, b) => a.score - b.score || a.alias.localeCompare(b.alias));
}

/** Whether a score reads the same as it did, to the figure shown. */
export function unchanged(row: HealthRow): boolean {
  return row.before !== null && formatScore(row.before) === formatScore(row.score);
}

export type Lead =
  | { key: "leadGood" | "leadGoodSame" | "leadGoodScored"; count: number }
  | { key: "leadLow" | "leadLowScored"; low: number; count: number }
  | { key: "leadUnscored" };

/** The report's first sentence. "The same" needs every repository's score then and now. */
export function reportLead(rows: readonly HealthRow[], repoCount: number): Lead {
  const count = rows.length;
  if (count === 0) return { key: "leadUnscored" };
  const low = rows.filter((r) => r.score < GOOD_MIN).length;
  if (low > 0) return { key: count < repoCount ? "leadLowScored" : "leadLow", low, count };
  if (count < repoCount) return { key: "leadGoodScored", count };
  return { key: rows.every(unchanged) ? "leadGoodSame" : "leadGood", count };
}

export function averageHealth(rows: readonly HealthRow[]): number | null {
  return rows.length ? rows.reduce((n, r) => n + r.score, 0) / rows.length : null;
}

/** What the index found but could not follow, so connections may be missing. */
export interface UnreadConnections {
  /** HTTP calls whose address could not be read. */
  addresses: number;
  /** Uses of a message queue whose topic or queue name could not be read. */
  topics: number;
  /** Routes whose full path could not be read. */
  routes: number;
  /** Files that call out or use a message queue in a way not understood, per repository, most first. */
  files: { alias: string; count: number }[];
}

// The system map counts the same five in `unreadByRepo` (#8249). Use it here too once that is in.
export function unreadConnections(d: ExtractionDiagnostics): UnreadConnections {
  const files = new Map<string, number>();
  for (const per of [d.unrecognised_call_files, d.unrecognised_message_files]) {
    for (const [alias, n] of Object.entries(per ?? {})) if (n > 0) files.set(alias, (files.get(alias) ?? 0) + n);
  }
  return {
    addresses: d.http_consumers_unresolved ?? 0,
    topics: d.topic_names_unresolved ?? 0,
    routes: Object.values(d.http_routes_unresolved ?? {}).reduce((n, count) => n + count, 0),
    files: [...files].map(([alias, count]) => ({ alias, count })).sort((a, b) => b.count - a.count),
  };
}
