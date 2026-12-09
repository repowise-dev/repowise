import { describe, expect, it } from "vitest";
import { CODE_HEALTH_TABS, MOVED_TABS, movedTabHref, resolveCodeHealthTab } from "./tabs";

const sp = (q: string) => new URLSearchParams(q);

describe("resolveCodeHealthTab", () => {
  it("opens the three tabs by id and the Map by default", () => {
    for (const id of CODE_HEALTH_TABS) expect(resolveCodeHealthTab(id)).toBe(id);
    expect(resolveCodeHealthTab(null)).toBe("map");
    expect(resolveCodeHealthTab("nonsense")).toBe("map");
  });

  it("keeps the Map's old names working", () => {
    for (const old of ["triage", "heatmap", "hotspots", "modules", "trend"]) {
      expect(resolveCodeHealthTab(old)).toBe("map");
    }
  });
});

describe("movedTabHref", () => {
  it("sends each moved tab to its new home", () => {
    expect(movedTabHref("r1", sp("tab=coverage"))).toBe("/repos/r1/tests");
    expect(movedTabHref("r1", sp("tab=security"))).toBe("/repos/r1/security");
    expect(movedTabHref("r1", sp("tab=doc-drift"))).toBe("/repos/r1/docs/drift");
    expect(movedTabHref("r1", sp("tab=impact"))).toBe("/repos/r1/review");
    expect(movedTabHref("r1", sp("tab=performance"))).toBe("/repos/r1/production");
  });

  it("opens Production with every parameter the Performance tab read", () => {
    expect(movedTabHref("r", sp("tab=performance&opportunity=x&scope=all"))).toBe(
      "/repos/r/production?opportunity=x&scope=all",
    );
    // The overview card's pillar link predates the tab.
    expect(movedTabHref("r", sp("pillar=performance"))).toBe("/repos/r/production");
    expect(movedTabHref("r", sp("tab=&pillar=performance&opportunity=x"))).toBe(
      "/repos/r/production?opportunity=x",
    );
    // A tab that stayed wins over the pillar.
    expect(movedTabHref("r", sp("tab=findings&pillar=performance"))).toBeNull();
    expect(movedTabHref("r", sp("pillar=maintainability"))).toBeNull();
  });

  it("carries the parameters the new home reads", () => {
    expect(movedTabHref("r1", sp("tab=doc-drift&document=docs/a b.md"))).toBe(
      "/repos/r1/docs/drift?document=docs%2Fa%20b.md",
    );
    expect(movedTabHref("r1", sp("tab=impact&file=a.py&file=b/c.py&lens=churn"))).toBe(
      "/repos/r1/review?file=a.py&file=b%2Fc.py",
    );
  });

  it("leaves tabs that stayed alone", () => {
    for (const id of [...CODE_HEALTH_TABS, "triage"]) {
      expect(movedTabHref("r1", sp(`tab=${id}`))).toBeNull();
    }
    expect(movedTabHref("r1", sp(""))).toBeNull();
  });

  it("answers for every moved id", () => {
    for (const id of MOVED_TABS) expect(movedTabHref("r1", sp(`tab=${id}`))).not.toBeNull();
  });
});
