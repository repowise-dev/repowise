import { describe, expect, it } from "vitest";
import type { OverviewSummaryResponse } from "@repowise-dev/types/overview";
import { overviewAskSuggestions } from "./overview-ask";

const t = (key: string, values?: Record<string, string>) =>
  values ? `${key}:${Object.values(values).join(",")}` : key;

function summary(overrides: {
  hotspot?: string;
  worst?: string | null;
  decision?: string;
  snapshots?: number;
}): OverviewSummaryResponse {
  return {
    top_hotspots: overrides.hotspot ? [{ file_path: overrides.hotspot }] : [],
    recent_decisions: overrides.decision ? [{ title: overrides.decision }] : [],
    health: {
      worst_performer_path: overrides.worst ?? null,
      history: Array.from({ length: overrides.snapshots ?? 0 }, () => ({})),
    },
  } as unknown as OverviewSummaryResponse;
}

describe("overviewAskSuggestions", () => {
  it("asks about this repo's hotspot, worst file, decision and trend, capped at four", () => {
    expect(
      overviewAskSuggestions(
        summary({ hotspot: "src/a.py", worst: "lib/b.py", decision: "Use SQLite", snapshots: 2 }),
        t,
        "shop",
      ),
    ).toEqual([
      // A short label naming the file; the question carries the whole path.
      { label: "ask.hotspotOwnersLabel:a.py", prompt: "ask.hotspotOwners:src/a.py" },
      { label: "ask.worstFileLabel:b.py", prompt: "ask.worstFile:lib/b.py" },
      { label: "ask.decisionLabel", prompt: "ask.decision:Use SQLite" },
      { label: "ask.trendLabel", prompt: "ask.trend" },
    ]);
  });

  it("skips a worst file that is also the hotspot and tops up with openers about the repo", () => {
    expect(overviewAskSuggestions(summary({ hotspot: "a.py", worst: "a.py" }), t, "shop").map((s) => s.prompt)).toEqual([
      "ask.hotspotOwners:a.py",
      "ask.tour:shop",
      "ask.risky:shop",
    ]);
  });

  it("asks only about the repo itself when the index has nothing to name", () => {
    expect(overviewAskSuggestions(summary({}), t, "shop")).toEqual([
      { label: "ask.tourLabel", prompt: "ask.tour:shop" },
      { label: "ask.riskyLabel", prompt: "ask.risky:shop" },
      { label: "ask.unusedLabel", prompt: "ask.unused:shop" },
    ]);
  });

  it("sends a long decision title whole", () => {
    const title = "x".repeat(80);
    const [s] = overviewAskSuggestions(summary({ decision: title }), t, "shop");
    expect(s!.prompt).toBe(`ask.decision:${title}`);
  });
});
