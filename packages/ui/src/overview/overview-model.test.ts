import type { OverviewStarts, OverviewSummaryResponse } from "@repowise-dev/types/overview";
import { describe, expect, it } from "vitest";

import { buildExploreCards, OVERVIEW_MODEL_COPY } from "./overview-model";

const starts = (kind: string, count: number, ...names: string[]) =>
  ({ kind, names, count }) as OverviewStarts;

describe("overview copy", () => {
  it("counts modules, and no entry points beside them", () => {
    expect(OVERVIEW_MODEL_COPY.architectureModules(3)).toBe("modules");
    expect(OVERVIEW_MODEL_COPY.architectureModules(1)).toBe("module");
  });

  it("names the programs, and counts any other kind", () => {
    const say = OVERVIEW_MODEL_COPY.howItWorksStarts;
    expect(say(starts("program", 1, "api"))).toBe("Starts from api");
    expect(say(starts("program", 3, "api", "web", "jobs"))).toBe("Starts from api, web, and jobs");
    expect(say(starts("program", 5, "api", "web", "jobs"))).toBe("Starts from api, web, and 3 more");
    // Two programs with one name.
    expect(say(starts("program", 2, "api"))).toBe("Starts from api and 1 more");
    expect(say(starts("route", 42, "GET /a", "GET /b", "GET /c"))).toBe("Starts from 42 routes");
    expect(say(starts("command", 1, "app init"))).toBe("Starts from 1 command");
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
    const [first] = cards({ page_id: "p", starts: starts("webhook", 4, "x") });
    expect(first?.caption).toBe("What happens when it runs, step by step");
  });

  it("is not there without the page, nor on an older server", () => {
    expect(cards(null).map((c) => c.key)).not.toContain("how-it-works");
    expect(cards(undefined).map((c) => c.key)).not.toContain("how-it-works");
  });
});
