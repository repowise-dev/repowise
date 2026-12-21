import type { WorkspaceRepoEntry } from "@repowise-dev/api-client/types";
import type { RepoRow, RepoRowActivity } from "@repowise-dev/ui/overview";
import type { JobResponse } from "@/lib/api/types";

/**
 * How each workspace member reads on the Overview: its index state, the job
 * running on it or the one that failed, and whether its index matches its
 * checkout. Pure, so the states the page renders (empty, failed, behind,
 * indexing) are tested without a server.
 */

export type MemberStatus = "indexed" | "needs_index" | "missing_dir";

/** Status the server may not have stamped yet, derived the same way everywhere. */
export function statusOf(repo: WorkspaceRepoEntry): MemberStatus {
  return repo.status ?? (repo.repo_id ? "indexed" : "needs_index");
}

/** Job modes that write documentation or run one analysis, not an index. */
const NOT_AN_INDEX = new Set(["generate", "single_page"]);

/**
 * Whether a job (re)builds the index: a first index, a sync (no mode), a full
 * resync, or a CLI run. Doc generation, one page, and a dead-code pass also
 * run as jobs, and a failed one says nothing about the index.
 */
export function isIndexJob(job: JobResponse): boolean {
  const config = (job.config ?? {}) as { mode?: unknown; source?: unknown };
  if (typeof config.mode === "string" && NOT_AN_INDEX.has(config.mode)) return false;
  return config.source !== "dead_code_analyze";
}

/**
 * Each repository's latest index job, keyed by repository id. `jobs` arrives
 * newest first (the API sorts it), so the first index job seen per repository
 * wins.
 */
export function latestJobByRepo(jobs: readonly JobResponse[]): Map<string, JobResponse> {
  const out = new Map<string, JobResponse>();
  for (const job of jobs) {
    if (isIndexJob(job) && !out.has(job.repository_id)) out.set(job.repository_id, job);
  }
  return out;
}

/**
 * What the row says about the repository's index job: running, failed, or
 * nothing. A failure is reported only while it is the latest job, so a later
 * successful run (from here or the CLI, which records one) clears it.
 */
export function activityOf(job: JobResponse | undefined): RepoRowActivity | null {
  if (!job) return null;
  if (job.status === "running" || job.status === "pending") return { kind: "indexing" };
  if (job.status === "failed") return { kind: "failed", reason: job.error_message?.trim() || null };
  return null;
}

/**
 * Worst first: never indexed, then missing on disk, then a failed index, then
 * one behind its checkout, then lowest health. Mirrors the dashboard's
 * ordering so the two lists read the same way.
 */
export function byAttention(
  jobs: ReadonlyMap<string, JobResponse> = new Map(),
): (a: WorkspaceRepoEntry, b: WorkspaceRepoEntry) => number {
  const rank = (r: WorkspaceRepoEntry) => {
    const s = statusOf(r);
    if (s === "needs_index") return 0;
    if (s === "missing_dir") return 1;
    if (activityOf(r.repo_id ? jobs.get(r.repo_id) : undefined)?.kind === "failed") return 2;
    if (r.index_behind === true) return 3;
    return 4;
  };
  return (a, b) => {
    const byRank = rank(a) - rank(b);
    if (byRank !== 0) return byRank;
    // A repo with no score sorts after scored ones rather than as a zero.
    const ha = a.health_score ?? Number.POSITIVE_INFINITY;
    const hb = b.health_score ?? Number.POSITIVE_INFINITY;
    return ha - hb;
  };
}

function localPath(repo: WorkspaceRepoEntry, root?: string | null): string {
  if (repo.path !== ".") return repo.path;
  if (!root) return repo.alias;
  if (/^[A-Za-z]:[\\/]+$/.test(root)) return root;
  return root.split(/[\\/]/).filter(Boolean).pop() ?? root;
}

/**
 * One member as a row. Only an indexed repository links anywhere: a member
 * with no index, or no directory, has no Overview to open, and pointing it at
 * `/workspace` reopened the page it sits on.
 */
export function toRow(
  repo: WorkspaceRepoEntry,
  jobs: ReadonlyMap<string, JobResponse> = new Map(),
  workspaceRoot?: string | null,
): RepoRow {
  const status = statusOf(repo);
  return {
    id: repo.alias,
    name: repo.alias,
    localPath: localPath(repo, workspaceRoot),
    href: status === "indexed" && repo.repo_id ? `/repos/${repo.repo_id}/overview` : null,
    status,
    // The wire carries 0-100; RepoRows reads 0-10.
    // Optional on the type, so a web build ahead of its server shows "—"
    // rather than NaN.
    health: repo.health_score == null ? null : repo.health_score / 10,
    fileCount: repo.file_count,
    hotspotCount: repo.hotspot_count,
    docPageCount: repo.page_count,
    docFreshPageCount: repo.fresh_page_count,
    // The workspace payload has no per-repo dead-export count; zero omits
    // that clause from the row.
    deadExportCount: 0,
    updatedAt: repo.indexed_at,
    // A server that predates the field leaves it unknown, never current.
    indexBehind: repo.index_behind ?? null,
    indexedCommit: repo.indexed_commit ? repo.indexed_commit.slice(0, 7) : null,
    activity: repo.repo_id ? activityOf(jobs.get(repo.repo_id)) : null,
  };
}

/**
 * Which verb a row's action button carries. Indexing has none (its progress
 * shows instead), and a missing directory is removed, not synced.
 */
export function rowAction(
  row: RepoRow,
): "remove" | "progress" | "indexNow" | "retry" | "syncNow" | "sync" {
  if (row.status === "missing_dir") return "remove";
  if (row.activity?.kind === "indexing") return "progress";
  if (row.activity?.kind === "failed") return "retry";
  if (row.status === "needs_index") return "indexNow";
  if (row.indexBehind === true) return "syncNow";
  return "sync";
}
