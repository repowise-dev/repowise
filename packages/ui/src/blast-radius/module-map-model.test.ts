import { describe, expect, it } from "vitest";
import type { BlastRadiusResponse, TransitiveEntry } from "@repowise-dev/types/blast-radius";
import { readReach } from "./blast-map-model";
import { buildModuleMap, COLUMN_FOLD, distanceWords, litBy, treeOf, viewOf, waysInto } from "./module-map-model";
import { DOTS_MAX, dotsOf, layoutMap, nodeWidthFor, thickness } from "./module-map-layout";

const CORE = "packages/s/src/core/x.py";
const at = (path: string, depth: number, via: string): TransitiveEntry => ({ path: `packages/s/src/${path}`, depth, via });
const s = (path: string) => `packages/s/src/${path}`;

function mapOf(rows: TransitiveEntry[], changed = [CORE], signals: BlastRadiusResponse["affected_signals"] = []) {
  const result = { transitive_affected: rows, affected_signals: signals, test_gaps: [], direct_risks: [] } as unknown as BlastRadiusResponse;
  return buildModuleMap(readReach(result, changed));
}

describe("buildModuleMap", () => {
  it("puts each module where the change first reaches it, and joins the ones a file is reached through", () => {
    const map = mapOf(
      [at("a/1.py", 1, CORE), at("a/2.py", 3, s("b/1.py")), at("b/1.py", 2, s("a/1.py")), { path: "tests/test_x.py", depth: 1, via: CORE }],
      [CORE],
      [{ path: s("b/1.py"), is_hotspot: false, health_score: 2, module: null }],
    );
    expect(map.modules.map((m) => [m.id, m.distance, m.reached.length, m.poor])).toEqual([
      ["packages/s/core", 0, 0, 0],
      ["packages/s/a", 1, 2, 0],
      ["packages/s/b", 2, 1, 1],
    ]);
    // Flow counts every file whose way back runs over the link, not only the ones at its end.
    expect(map.links.map((l) => [l.key, l.files, l.flow])).toEqual([
      ["packages/s/core>packages/s/a", 1, 3],
      ["packages/s/b>packages/s/a", 1, 1],
      ["packages/s/a>packages/s/b", 1, 2],
    ]);
  });

  it("sets apart changed modules that add no file to the map, and changed tests", () => {
    const map = mapOf([at("a/1.py", 1, CORE)], [CORE, "docs/guide/a.md", "tests/unit/test_x.py"]);
    expect(map.idle.map((m) => m.id)).toEqual(["docs/guide"]);
    expect(map.modules.map((m) => m.id)).toEqual(["packages/s/core", "packages/s/a"]);
  });

  it("names the one file most of the reach passes through, only when it carries enough of it", () => {
    const many = Array.from({ length: 12 }, (_, i) => at(`b/${i}.py`, 2, s("a/hub.py")));
    expect(mapOf([at("a/hub.py", 1, CORE), ...many]).gate).toEqual({ path: s("a/hub.py"), files: 13 });
    expect(mapOf([at("a/hub.py", 1, CORE), ...many.slice(0, 3)]).gate).toBeNull();
    expect(mapOf(Array.from({ length: 30 }, (_, i) => at(`a/${i}.py`, 1, CORE))).gate).toBeNull();
  });

  it("ends on a cycle in the data", () => {
    const map = mapOf([at("a/1.py", 2, s("b/1.py")), at("b/1.py", 2, s("a/1.py"))]);
    expect(map.links).toHaveLength(2);
  });

  it("says how a module is reached, busiest way first, and from inside itself", () => {
    const map = mapOf([at("a/1.py", 1, CORE), at("a/2.py", 2, s("a/1.py")), at("a/3.py", 2, s("a/1.py"))]);
    expect(waysInto(map, map.modules.find((m) => m.id === "packages/s/a")!)).toEqual({ ways: [{ id: "packages/s/core", files: 1 }], inside: 2, tests: 0 });
  });

  it("does not call a file reached by way of a test reached from inside its module", () => {
    const map = mapOf([{ path: "tests/helpers.py", depth: 1, via: CORE }, at("a/1.py", 2, "tests/helpers.py")]);
    expect(waysInto(map, map.modules.find((m) => m.label === "s/a")!)).toEqual({ ways: [], inside: 0, tests: 1 });
  });
});

const wide = (modules: number) =>
  mapOf([
    ...Array.from({ length: modules }, (_, i) => at(`m${String(i).padStart(2, "0")}/1.py`, 1, CORE)),
    at("m00/2.py", 1, CORE),
    at(`last/1.py`, 2, s(`m${String(modules - 1).padStart(2, "0")}/1.py`)),
  ]);

describe("viewOf", () => {
  it("folds only a column longer than the limit, and keeps its links on the fold", () => {
    expect(viewOf(wide(COLUMN_FOLD), new Set()).nodes.some((n) => n.folded)).toBe(false);
    const view = viewOf(wide(12), new Set());
    const column = view.nodes.filter((n) => n.distance === 1);
    expect(column).toHaveLength(COLUMN_FOLD);
    // The biggest module leads; the smallest are the ones folded.
    expect(column[0]!.id).toBe("packages/s/m00");
    expect(column.at(-1)).toMatchObject({ id: "more:1", label: "4 more modules", folded: 4 });
    expect(column.at(-1)!.reached).toHaveLength(4);
    expect(view.links.find((l) => l.to === "packages/s/last")!.from).toBe("more:1");
  });

  it("counts a file once on a line that stands for two", () => {
    // m10 and m11 fold together, and the last file's way back leaves that fold twice.
    const map = mapOf([
      ...Array.from({ length: 9 }, (_, i) => ["1", "2"].map((n) => at(`m0${i}/${n}.py`, 1, CORE))).flat(),
      at("m10/1.py", 1, CORE),
      at("m11/1.py", 1, CORE),
      at("far/1.py", 2, s("m10/1.py")),
      at("m11/2.py", 3, s("far/1.py")),
      at("far/2.py", 4, s("m11/2.py")),
    ]);
    const link = viewOf(map, new Set()).links.find((l) => l.from === "more:1" && l.to === "packages/s/far")!;
    expect([link.files, link.flow]).toEqual([2, 3]);
  });

  it("shows every module of a column the reader opened", () => {
    expect(viewOf(wide(12), new Set([1])).nodes.filter((n) => n.distance === 1)).toHaveLength(12);
  });

  it("draws one line per module, the busiest, once there are many", () => {
    const crossed = mapOf([
      ...Array.from({ length: 7 }, (_, i) => at(`a${i}/1.py`, 1, CORE)),
      ...Array.from({ length: 7 }, (_, i) => at(`b/${i}.py`, 2, s(`a${i}/1.py`))),
      at("b/more.py", 2, s("a3/1.py")),
    ]);
    const view = viewOf(crossed, new Set());
    expect(view.busiestOnly).toBe(true);
    expect(view.drawn.filter((l) => l.to === "packages/s/b").map((l) => l.from)).toEqual(["packages/s/a3"]);
    expect(view.links.filter((l) => l.to === "packages/s/b")).toHaveLength(7);
    // Pointing at it still lights all of them, and the way back to the change.
    expect(litBy(view, "packages/s/b").links).toHaveLength(8);
    expect(litBy(view, "packages/s/b").nodes.has("packages/s/core")).toBe(true);
  });
});

describe("treeOf", () => {
  it("nests each module once, under the busiest way into it", () => {
    const [root, ...rest] = treeOf(viewOf(mapOf([at("a/1.py", 1, CORE), at("b/1.py", 2, s("a/1.py"))]), new Set()));
    expect(rest).toEqual([]);
    expect(root!.node.id).toBe("packages/s/core");
    expect(root!.children[0]!.node.id).toBe("packages/s/a");
    expect(root!.children[0]!.children[0]!.node.id).toBe("packages/s/b");
  });
});

describe("layoutMap", () => {
  const view = viewOf(
    mapOf([at("a/1.py", 1, CORE), at("b/1.py", 1, CORE), at("c/1.py", 2, s("a/1.py")), at("d/1.py", 2, CORE)]),
    new Set(),
  );
  const sizes = new Map(view.nodes.map((n) => [n.id, { height: 60, rail: 26 }]));

  it("spreads the columns over the width, and never overlaps two modules", () => {
    const map = layoutMap(view, 1000, 200, sizes);
    expect(map.columns).toEqual([0, 400, 800]);
    for (const c of [0, 1, 2]) {
      const tops = view.nodes.filter((n) => n.column === c).map((n) => map.tops.get(n.id)!).sort((a, b) => a - b);
      tops.slice(1).forEach((top, i) => expect(top - tops[i]!).toBeGreaterThanOrEqual(60));
      expect(tops.at(-1)! + 60).toBeLessThanOrEqual(map.height);
    }
    expect([...map.paths.keys()].sort()).toEqual(view.links.map((l) => l.key).sort());
    expect([...map.paths.values()].join()).not.toMatch(/NaN|undefined/);
  });

  it("gives a line that skips a column its own lane, clear of the modules there", () => {
    const map = layoutMap(view, 1000, 200, sizes);
    const lane = Number(/L600 ([\d.]+)/.exec(map.paths.get("packages/s/core>packages/s/d")!)![1]);
    for (const n of view.nodes.filter((x) => x.column === 1)) {
      const top = map.tops.get(n.id)!;
      expect(lane < top || lane > top + 60).toBe(true);
    }
  });

  it("asks for the tree when the columns do not fit", () => {
    expect(nodeWidthFor(390, 2)).toBeNull();
    expect(nodeWidthFor(720, 5)).toBeNull();
    expect(nodeWidthFor(1112, 4)).toBe(215);
  });

  it("thickens a line with the files that go its way, within bounds", () => {
    expect(thickness(1)).toBeGreaterThanOrEqual(1.5);
    expect(thickness(50)).toBeGreaterThan(thickness(10));
    expect(thickness(100_000)).toBe(20);
  });
});

describe("dotsOf", () => {
  const file = (healthScore: number | null) => ({ path: "a", healthScore, isHotspot: null, untested: false, depth: 1, via: null, module: "m" });
  const dots = (d: string) => d.split("M").length - 1;

  it("draws a dot per file, the ones in poor health apart, up to a limit", () => {
    const field = dotsOf({ changed: [file(9)], reached: [file(2), file(null), file(8)] }, 200);
    expect([dots(field.changed), dots(field.reached), dots(field.poor)]).toEqual([1, 2, 1]);
    expect(dots(dotsOf({ changed: [], reached: Array.from({ length: 2000 }, () => file(8)) }, 200).reached)).toBe(DOTS_MAX);
  });
});

it("says a distance in words", () => {
  expect([0, 1, 2].map(distanceWords)).toEqual(["Changed", "1 step away", "2 steps away"]);
});

describe("a file reached through a test", () => {
  const helper = "packages/s/src/a/test_helper.py";
  const rows = [
    { path: helper, depth: 1, via: CORE },
    at("a/app.py", 2, helper),
    at("b/1.py", 3, s("a/app.py")),
  ];

  it("is no way in from inside its module, though the test is in the same one", () => {
    const map = mapOf(rows);
    const a = map.modules.find((m) => m.label === "s/a")!;
    expect(waysInto(map, a)).toEqual({ ways: [], inside: 0, tests: 1 });
    expect([...map.throughTests]).toEqual([s("a/app.py")]);
  });

  it("keeps its flow: the way back goes on past the test to the change", () => {
    const map = mapOf([...rows, ...Array.from({ length: 12 }, (_, i) => ({ path: s(`c/${i}.py`), depth: 3, via: "tests/bridge.py" })), at("a/hub.py", 1, CORE), { path: "tests/bridge.py", depth: 2, via: s("a/hub.py") }]);
    expect(map.gate).toEqual({ path: s("a/hub.py"), files: 13 });
  });
});
