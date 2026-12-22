import { describe, expect, it } from "vitest";
import type { NextAction } from "@repowise-dev/types/generated/http";
import { pageAsks, productionOffers, productionState } from "./production-state";

const row = (rule: string, over: Partial<NextAction> = {}) =>
  ({
    id: `${rule}:${over.plugin ?? ""}`,
    rule,
    tier: "improve_signal",
    view: "repo.production",
    title: `Step ${rule}`,
    impact: "Full account.",
    payoff: "Short payoff.",
    command: "repowise evidence setup",
    commands: [],
    surface: "performance",
    plugin: null,
    ...over,
  }) as unknown as NextAction;

const sentry = row("plugin_suggested", {
  plugin: "sentry",
  why: [{ label: "found", value: "sentry-sdk in pyproject.toml", basis: "measured" }],
  title: "Connect production errors from Sentry",
  command: "repowise plugins add sentry",
  commands: [
    { purpose: "Install", cli: "repowise plugins add sentry" },
    { purpose: "The first sync", cli: "repowise sources sync --source sentry" },
  ],
});
const postgres = row("plugin_suggested", {
  plugin: "postgres",
  surface: "setup",
  title: "Connect PostgreSQL",
  command: "repowise plugins add postgres",
});
const missing = row("runtime_missing");
const stale = row("runtime_stale");
const otherView = row("coverage_missing", { view: "repo.tests" });

describe("productionState", () => {
  it("waits for the Setup payload and the runs list, and never reads a failed list as empty", () => {
    expect(productionState([missing], false, 0).kind).toBe("pending");
    expect(productionState([missing], true, undefined).kind).toBe("pending");
    expect(productionState([missing], true, null).kind).toBe("band");
  });

  it("is empty with nothing stored and a step open, a band with something stored, full with no step", () => {
    expect(productionState([missing, sentry], true, 0)).toMatchObject({ kind: "empty" });
    expect(productionState([missing], true, 3).kind).toBe("band");
    expect(productionState([stale], true, 3).kind).toBe("band");
    expect(productionState([otherView], true, 3).kind).toBe("full");
    expect(productionState(undefined, true, 0).kind).toBe("full");
  });

  it("falls back to the page's own state when nothing is stored and no step is open", () => {
    expect(productionState([otherView], true, 0).kind).toBe("full");
  });
});

describe("productionOffers", () => {
  it("offers a card per plugin step, with its mark id and first sync, and leaves the evidence step out", () => {
    const offers = productionOffers([missing, sentry, postgres, otherView]);
    expect(offers.map((o) => o.plugin)).toEqual(["sentry", "postgres"]);
    expect(offers[0]!.verify).toBe("repowise sources sync --source sentry");
    expect(offers[1]!.verify).toBeNull();
    expect(offers[0]!.step.title).toBe("Connect production errors from Sentry");
    expect(offers[0]!.found).toBe("sentry-sdk in pyproject.toml");
    expect(offers[1]!.found).toBeNull();
  });

  it("lists only plugins whose data lands on Production: issue history lands on Commits", () => {
    const forge = row("plugin_suggested", {
      plugin: "forge",
      surface: "setup",
      view: "repo.commits",
      command: "repowise sources sync --source forge",
    });
    expect(productionOffers([sentry, postgres, forge]).map((o) => o.plugin)).toEqual([
      "sentry",
      "postgres",
    ]);
    // With only issue history left, the page has no step of its own open.
    expect(productionState([forge], true, 3).kind).toBe("full");
  });

  it("keeps profiles found on disk beside the plugin cards, and never offers a plan as a check", () => {
    const found = row("evidence_found", { title: "Connect the profile at app.prof" });
    const otel = row("plugin_suggested", {
      plugin: "opentelemetry",
      command: "repowise evidence setup",
      commands: [{ purpose: "Collector", cli: "repowise evidence setup --format json" }],
    });
    const offers = productionOffers([found, otel]);
    expect(offers.map((o) => o.step.rule)).toEqual(["evidence_found", "plugin_suggested"]);
    expect(offers[1]!.verify).toBeNull();
  });

  it("offers the generic evidence step when the repository gives no plugin signal", () => {
    const offers = productionOffers([missing]);
    expect(offers).toHaveLength(1);
    expect(offers[0]).toMatchObject({ plugin: null, verify: null });
    expect(offers[0]!.step.rule).toBe("runtime_missing");
  });
});

describe("pageAsks", () => {
  const up = (rule: string) => ({ step: { rule } as never, shown: true });
  const hidden = (rule: string) => ({ step: { rule } as never, shown: false });

  it("drops every own ask while pending or empty, so none flashes or repeats the body", () => {
    const pending = pageAsks({ kind: "pending" }, { step: null, shown: false }, []);
    expect(pending).toEqual({ stepAsks: { connect: true, stale: true }, hideTracker: true });
    const empty = pageAsks({ kind: "empty", offers: [] }, { step: null, shown: false }, []);
    expect(empty.hideTracker).toBe(true);
  });

  it("drops the view's own connect ask while the evidence band is up, and brings it back once hidden", () => {
    expect(pageAsks({ kind: "band" }, up("runtime_missing"), [missing]).stepAsks).toEqual({
      connect: true,
      stale: false,
    });
    expect(pageAsks({ kind: "band" }, hidden("runtime_missing"), [missing]).stepAsks).toEqual({
      connect: false,
      stale: false,
    });
  });

  it("drops the measured-at-another-commit notice while the stale band is up", () => {
    expect(pageAsks({ kind: "band" }, up("runtime_stale"), [stale]).stepAsks).toEqual({
      connect: false,
      stale: true,
    });
  });

  it("hides the errors tracker line only while the band is that tracker's plugin step", () => {
    expect(pageAsks({ kind: "band" }, up("plugin_suggested"), [sentry]).hideTracker).toBe(true);
    expect(pageAsks({ kind: "band" }, hidden("plugin_suggested"), [sentry]).hideTracker).toBe(false);
    expect(pageAsks({ kind: "band" }, up("plugin_suggested"), [postgres, sentry]).hideTracker).toBe(false);
    expect(pageAsks({ kind: "full" }, { step: null, shown: false }, []).stepAsks).toEqual({
      connect: false,
      stale: false,
    });
  });
});
