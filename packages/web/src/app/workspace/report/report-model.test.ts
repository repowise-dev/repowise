import { describe, expect, it } from "vitest";
import type { WorkspaceRepoEntry } from "@repowise-dev/api-client/types";
import type { ExtractionDiagnostics } from "@repowise-dev/types/workspace";
import { averageHealth, healthRows, reportLead, unreadConnections } from "./report-model";

const repo = (alias: string, health_score: number | null, health_week_ago: number | null = null) =>
  ({ alias, health_score, health_week_ago }) as WorkspaceRepoEntry;
const lead = (...repos: WorkspaceRepoEntry[]) => reportLead(healthRows(repos), repos.length);

describe("the report's first sentence", () => {
  it("says the same as a week ago only when every repository can be compared and reads the same", () => {
    expect(lead(repo("a", 80, 80.2), repo("b", 75, 75))).toEqual({ key: "leadGoodSame", count: 2 });
    expect(lead(repo("a", 80, 80), repo("b", 75))).toEqual({ key: "leadGood", count: 2 });
    expect(lead(repo("a", 80, 71), repo("b", 75, 75))).toEqual({ key: "leadGood", count: 2 });
  });

  it("counts the ones below good, and never speaks for one with no score", () => {
    expect(lead(repo("a", 69), repo("b", 90))).toEqual({ key: "leadLow", low: 1, count: 2 });
    expect(lead(repo("a", 69), repo("b", null))).toEqual({ key: "leadLowScored", low: 1, count: 1 });
    expect(lead(repo("a", 80), repo("b", null))).toEqual({ key: "leadGoodScored", count: 1 });
    expect(lead(repo("a", null))).toEqual({ key: "leadUnscored" });
  });
});

it("counts everything that was found and not read, and takes an absent count as none", () => {
  const read = (d: Partial<ExtractionDiagnostics>) => unreadConnections(d as ExtractionDiagnostics);
  expect(
    read({
      unrecognised_call_files: { web: 1 },
      unrecognised_message_files: { web: 2, api: 5 },
      http_consumers_unresolved: 4,
      topic_names_unresolved: 6,
      http_routes_unresolved: { web: 1, api: 2 },
    }),
  ).toEqual({ files: [{ alias: "api", count: 5 }, { alias: "web", count: 3 }], addresses: 4, topics: 6, routes: 3 });
  expect(read({ unrecognised_call_files: null })).toEqual({ files: [], addresses: 0, topics: 0, routes: 0 });
});

it("lists health lowest first and averages only what is scored", () => {
  const rows = healthRows([repo("a", 90), repo("b", null), repo("c", 70)]);
  expect(rows.map((r) => r.alias)).toEqual(["c", "a"]);
  expect(averageHealth(rows)).toBe(8);
  expect(averageHealth([])).toBeNull();
});
