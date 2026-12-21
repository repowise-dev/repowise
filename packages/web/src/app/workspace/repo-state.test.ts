import { describe, expect, it } from "vitest";
import type { WorkspaceRepoEntry } from "@repowise-dev/api-client/types";
import type { JobResponse } from "@/lib/api/types";
import {
  activityOf,
  byAttention,
  isIndexJob,
  latestJobByRepo,
  rowAction,
  toRow,
} from "./repo-state";
import { doNextHref } from "./do-next-href";

function entry(alias: string, over: Partial<WorkspaceRepoEntry> = {}): WorkspaceRepoEntry {
  return {
    alias,
    path: alias,
    is_primary: false,
    indexed_at: "2026-12-20T10:00:00Z",
    last_commit_at_index: null,
    repo_id: `id-${alias}`,
    file_count: 10,
    symbol_count: 20,
    page_count: 0,
    fresh_page_count: 0,
    doc_coverage_pct: 0,
    hotspot_count: 0,
    health_score: 80,
    status: "indexed",
    ...over,
  };
}

function job(repo: string, status: JobResponse["status"], over: Partial<JobResponse> = {}): JobResponse {
  return {
    id: `job-${repo}-${status}`,
    repository_id: `id-${repo}`,
    status,
    provider_name: "",
    model_name: "",
    total_pages: 0,
    completed_pages: 0,
    failed_pages: 0,
    current_level: 0,
    error_message: null,
    config: {},
    created_at: "2026-12-21T10:00:00Z",
    updated_at: "2026-12-21T10:00:00Z",
    started_at: null,
    finished_at: null,
    ...over,
  };
}

describe("a workspace row", () => {
  it.each([
    ["/home/user/ws-root", "ws-root"],
    ["/home/user/ws-root/", "ws-root"],
    ["C:\\Users\\dev\\ws-root", "ws-root"],
    ["C:\\Users\\dev\\ws-root\\", "ws-root"],
    ["/", "/"],
    ["C:\\", "C:\\"],
  ])("labels the root repository in %s without changing its path", (root, label) => {
    const repo = entry("primary", { path: "." });
    expect(toRow(repo, undefined, root).localPath).toBe(label);
    expect(repo.path).toBe(".");
  });

  it.each(["", null, undefined])("uses the alias when the workspace root is %j", (root) => {
    const repo = entry("primary", { path: "." });
    expect(toRow(repo, undefined, root).localPath).toBe(repo.alias);
  });

  it.each(["svc", "./svc", "packages/api", "packages\\api"])("preserves the path %s", (path) => {
    const repo = entry("service", { path });
    expect(toRow(repo, undefined, "/home/user/ws-root").localPath).toBe(path);
  });

  it("links only an indexed repository, never back to the workspace", () => {
    expect(toRow(entry("api")).href).toBe("/repos/id-api/overview");
    expect(toRow(entry("new", { status: "needs_index", repo_id: null })).href).toBeNull();
    expect(toRow(entry("gone", { status: "missing_dir" })).href).toBeNull();
  });

  it("keeps behind, current and unknown apart", () => {
    expect(toRow(entry("a", { index_behind: true })).indexBehind).toBe(true);
    expect(toRow(entry("b", { index_behind: false })).indexBehind).toBe(false);
    // A server that predates the field: unknown, not current.
    expect(toRow(entry("c")).indexBehind).toBeNull();
  });

  it("names the indexed commit by its short sha", () => {
    expect(toRow(entry("a", { indexed_commit: "abcdef123456" })).indexedCommit).toBe("abcdef1");
  });

  it("reads the latest job: running is indexing, a failure carries its reason", () => {
    const jobs = latestJobByRepo([
      job("a", "running"),
      job("a", "failed"),
      job("b", "failed", { error_message: " disk full " }),
      job("c", "failed"),
      job("c", "completed"),
    ]);
    expect(toRow(entry("a"), jobs).activity).toEqual({ kind: "indexing" });
    expect(toRow(entry("b"), jobs).activity).toEqual({ kind: "failed", reason: "disk full" });
    // The newest job wins: an older failure under a later run is not reported.
    expect(latestJobByRepo([job("c", "completed"), job("c", "failed")]).get("id-c")?.status).toBe(
      "completed",
    );
    expect(activityOf(job("d", "completed"))).toBeNull();
    expect(activityOf(undefined)).toBeNull();
  });

  it("reads only index jobs: a failed doc or dead-code run says nothing about the index", () => {
    const docs = job("a", "failed", { config: { mode: "generate" } });
    const page = job("a", "running", { config: { mode: "single_page" } });
    const deadCode = job("a", "failed", {
      config: { mode: "index_only", source: "dead_code_analyze" },
    });
    expect([docs, page, deadCode].map(isIndexJob)).toEqual([false, false, false]);
    for (const config of [{}, { mode: "sync" }, { mode: "initial_index" }, { mode: "full_resync" }]) {
      expect(isIndexJob(job("a", "failed", { config }))).toBe(true);
    }
    // A later doc-generation failure does not hide the index job before it.
    const jobs = latestJobByRepo([docs, deadCode, job("a", "completed")]);
    expect(toRow(entry("a"), jobs).activity).toBeNull();
  });

  it("carries the verb its state calls for", () => {
    const jobs = latestJobByRepo([job("run", "pending"), job("bad", "failed")]);
    const verb = (e: WorkspaceRepoEntry) => rowAction(toRow(e, jobs));
    expect(verb(entry("gone", { status: "missing_dir" }))).toBe("remove");
    expect(verb(entry("new", { status: "needs_index", repo_id: null }))).toBe("indexNow");
    expect(verb(entry("run"))).toBe("progress");
    expect(verb(entry("bad"))).toBe("retry");
    // A first index that failed is retried, whatever the member's status says.
    expect(rowAction({ ...toRow(entry("new", { status: "needs_index" })), activity: { kind: "failed", reason: null } })).toBe("retry");
    expect(verb(entry("old", { index_behind: true }))).toBe("syncNow");
    expect(verb(entry("ok", { index_behind: false }))).toBe("sync");
  });

  it("orders by what needs doing: unindexed, missing, failed, behind, then health", () => {
    const jobs = latestJobByRepo([job("bad", "failed")]);
    const order = [
      entry("low", { health_score: 40 }),
      entry("behind", { index_behind: true, health_score: 90 }),
      entry("bad", { health_score: 95 }),
      entry("gone", { status: "missing_dir" }),
      entry("new", { status: "needs_index", repo_id: null }),
      entry("high", { health_score: 90 }),
    ]
      .sort(byAttention(jobs))
      .map((r) => r.alias);
    expect(order).toEqual(["new", "gone", "bad", "behind", "low", "high"]);
  });
});

describe("the All N link", () => {
  it("opens the repository's Do next on the same time frame, expanded", () => {
    expect(doNextHref("r1", "quarter")).toBe("/repos/r1/overview?horizon=quarter&actions=all#do-next");
  });
});
