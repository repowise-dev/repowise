import { describe, expect, it } from "vitest";
import type { EvidenceItem } from "@repowise-dev/types/changes";
import { mapHref, mapTargets, rowCertainty } from "./change-structure";

const components: EvidenceItem = {
  kind: "components_touched",
  label: "Components touched",
  status: "ok",
  basis: "inferred",
  value: ["views", "utils"],
  details: [
    { name: "views", files: ["datasette/views/table.py", "datasette/views/row.py"] },
    { name: "utils", files: ["datasette/utils/asgi.py"] },
    { outside: true, source: "derived", files: ["README.md"] },
  ],
  source: "components",
};

describe("on the map", () => {
  it("links each touched component at its first changed file, never the outside row", () => {
    expect(mapTargets(components)).toEqual([
      { name: "views", path: "datasette/views/table.py" },
      { name: "utils", path: "datasette/utils/asgi.py" },
    ]);
    expect(mapTargets({ ...components, status: "unknown" })).toEqual([]);
    expect(mapTargets(undefined)).toEqual([]);
    // A removed file is not on the map: the next changed file stands in.
    expect(mapTargets(components, new Set(["datasette/views/table.py", "datasette/utils/asgi.py"]))).toEqual([
      { name: "views", path: "datasette/views/row.py" },
    ]);
  });

  it("focuses the knowledge graph on the file's stable id", () => {
    expect(mapHref("r1", "a b/c.py")).toBe("/repos/r1/knowledge-graph?focus=zm%3AF%3Aa%20b%2Fc.py");
  });
});

describe("may break callers", () => {
  it("calls a signature change confirmed only when the server measured it", () => {
    expect(rowCertainty({ change: "signature", certainty: "uncertain" })).toBe("uncertain");
    expect(rowCertainty({ change: "signature", certainty: "measured" })).toBe("measured");
    // Rows stored before certainty existed: removal or a breaking effect is measured.
    expect(rowCertainty({ change: "removed" })).toBe("measured");
    expect(rowCertainty({ change: "signature", effect: "breaking" })).toBe("measured");
    expect(rowCertainty({ change: "signature", effect: "unknown" })).toBe("uncertain");
  });
});
