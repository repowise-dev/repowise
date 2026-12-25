import type { OverviewStarts, OverviewSummaryResponse } from "@repowise-dev/types/overview";
import { describe, expect, it } from "vitest";

import { buildExploreCards, OVERVIEW_MODEL_COPY } from "./overview-model";

const starts = (programs: string[], ...kinds: [kind: string, count: number][]) =>
  ({ programs, kinds: kinds.map(([kind, count]) => ({ kind, count })) }) as OverviewStarts;

describe("overview copy", () => {
  it("counts modules, and no entry points beside them", () => {
    expect(OVERVIEW_MODEL_COPY.architectureModules(3)).toBe("modules");
    expect(OVERVIEW_MODEL_COPY.architectureModules(1)).toBe("module");
  });

  it("names a few programs, else counts the largest kinds", () => {
    const say = OVERVIEW_MODEL_COPY.howItWorksStarts;
    expect(say(starts(["api"], ["program", 1], ["route", 42]))).toBe("Starts from api");
    expect(say(starts(["api", "web", "jobs"], ["program", 3]))).toBe("Starts from api, web, and jobs");
    expect(say(starts([], ["program", 14], ["route", 16]))).toBe("Starts from 14 programs and 16 HTTP routes");
    expect(say(starts([], ["command", 1]))).toBe("Starts from 1 command");
  });

  it("claims nothing when the index cannot say", () => {
    expect(OVERVIEW_MODEL_COPY.howItWorksStarts(null)).toBe("What happens when it runs, step by step");
  });
});

describe("the How it works door", () => {
  const cards = (how_it_works: OverviewSummaryResponse["how_it_works"]) =>
    buildExploreCards(
      { stats: { hotspot_count: 0, file_count: 9, module_count: 2 }, how_it_works } as OverviewSummaryResponse,
      { base: "/repos/r1" },
    );

  it("opens the page", () => {
    const [first] = cards({ page_id: "onboarding:onboarding/how_it_works", starts: null });
    expect(first).toMatchObject({
      label: "How it works",
      href: "/repos/r1/docs?page=onboarding%3Aonboarding%2Fhow_it_works",
    });
  });

  it("claims nothing for a kind this build has no words for", () => {
    const [first] = cards({ page_id: "p", starts: starts([], ["webhook", 4]) });
    expect(first?.caption).toBe("What happens when it runs, step by step");
    const [mixed] = cards({ page_id: "p", starts: starts([], ["route", 2], ["webhook", 4]) });
    expect(mixed?.caption).toBe("Starts from 2 HTTP routes");
  });

  it("is not there without the page, nor on an older server", () => {
    expect(cards(null).map((c) => c.key)).not.toContain("how-it-works");
    expect(cards(undefined).map((c) => c.key)).not.toContain("how-it-works");
  });
});
