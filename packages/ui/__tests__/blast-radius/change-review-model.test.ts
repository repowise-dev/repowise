import { describe, it, expect } from "vitest";
import { notMeasured, riskLede } from "../../src/blast-radius/change-review-model.js";
import { makeReview } from "./review-fixture.js";


describe("riskLede", () => {
  it("leads with the rank and names what raised it", () => {
    const lede = riskLede(makeReview().risk);
    expect(lede.short).toBe("larger than 82% of recent commits");
    expect(lede.sentence).toBe("Larger than 82% of this repo's recent commits, by size and spread.");
    // Only drivers that raised the score, strongest first.
    expect(lede.drivers).toBe("Mostly 400 lines added and 6 files touched.");
    expect(lede.detail).toMatch(/^Change size 6\.3 of 10 on a fixed scale/);
  });

  it("says not ranked, never the raw score, when there are too few commits to rank against", () => {
    const lede = riskLede(
      makeReview({ risk: { risk_percentile: null, review_priority: null, fallback_band: "high", baseline_sample_size: 3, drivers: [] } }).risk,
    );
    expect(lede.short).toBe("not ranked");
    expect(lede.sentence).toBe("Not ranked: 3 scored commits in this repo, too few to rank against.");
    expect(lede.sentence).not.toMatch(/of 10/);
    // The score stays reachable, beside its scale.
    expect(lede.detail).toMatch(/^Change size 6\.3 of 10/);
    expect(lede.drivers).toBeNull();
  });
});

describe("notMeasured", () => {
  const said = (...args: Parameters<typeof notMeasured>) => notMeasured(...args).map((l) => `${l.name}: ${l.why}`);

  it("lists nothing when every lane measured and the health check ran", () => {
    expect(said({ review: makeReview(), health: "done", notIndexed: 0 })).toEqual([]);
  });

  it("says why a change has no review, and never reads it as clean", () => {
    expect(said({ review: null, reviewUnavailable: "The change could not be scored: bad object.", health: "not_run", notIndexed: 0 })).toEqual([
      "Change size and test selection: The change could not be scored: bad object",
      "Code health: not run on this change yet",
    ]);
  });

  it("claims nothing about a review still being read", () => {
    expect(said({ review: null, reviewPending: true, health: "done", notIndexed: 0 })).toEqual([]);
  });

  it("names a failed health check and a hand-picked file set", () => {
    expect(said({ review: makeReview(), health: "error", notIndexed: 0 })[0]).toMatch(/health check failed/);
    expect(said({ review: undefined, health: "not_a_change", notIndexed: 0 })[0]).toMatch(/no diff to score/);
  });

  it("names every partial lane in order", () => {
    const review = makeReview({
      risk: { risk_percentile: null, review_priority: null, baseline_sample_size: 3, fix_history: { available: false, density: 0, percentile: null, files: [] } },
      tests: { status: "degraded", summary: "The index is behind the checkout." },
    });
    expect(said({ review, health: "unsupported", notIndexed: 2 })).toEqual([
      "Change size: not ranked, only 3 scored commits to rank against",
      "Earlier bug fixes in these files: the index holds no fix history",
      "Test selection: partly, the index is behind",
      "Reach, health and owners: 2 changed files newer than the index",
      "Code health: this server has no checkout to read both sides of the change from",
    ]);
  });

  it("never shows a run-all verdict's own code", () => {
    const review = makeReview({
      tests: { status: "run_all", run_all: true, reasons: ["selection_covers_most_of_suite: 2801 of 3488 test files."] },
    });
    expect(said({ review, health: "done", notIndexed: 0 })).toEqual(["Test selection: could not narrow the list"]);
  });
});
