import { describe, expect, it } from "vitest";
import type { ZoomNode } from "@repowise-dev/ui/zoom";
import { componentsOf, normalizeRoot, sinceLight } from "./since-mode";

function node(id: string, parent: string | null, kind: ZoomNode["kind"], path: string, level: number): ZoomNode {
  return {
    id,
    parent_id: parent,
    level,
    kind,
    name: path || id,
    path,
    children: [],
    importance: 0,
    sibling_rank: 0,
    metrics: {} as ZoomNode["metrics"],
    summary: "",
    language: null,
    page_id: "",
    health_score: null,
    is_entry_point: false,
    is_hotspot: false,
    is_dead: false,
    is_test: false,
    on_flow: false,
  };
}

// system > layer > group > app (folder) > {app/views (folder), app/static (folder), app/main.py}
// system > layer:docs > docs (folder)
// system > layer:core > packages/core/src/pkg (a compressed chain) > packages/core/src/pkg/analysis/x.py
const NODES: ZoomNode[] = [
  node("sys", null, "system", "", 0),
  node("L:app", "sys", "layer", "", 1),
  node("G:app", "L:app", "group", "", 2),
  node("D:app", "G:app", "folder", "app", 3),
  node("D:views", "D:app", "folder", "app/views", 4),
  node("F:views", "D:views", "file", "app/views/page.py", 5),
  node("D:static", "D:app", "folder", "app/static", 4),
  node("F:static", "D:static", "file", "app/static/site.js", 5),
  node("F:main", "D:app", "file", "app/main.py", 4),
  node("L:docs", "sys", "layer", "", 1),
  node("D:docs", "L:docs", "folder", "docs", 2),
  node("L:core", "sys", "layer", "", 1),
  node("D:pkg", "L:core", "folder", "packages/core/src/pkg", 2),
  node("F:x", "D:pkg", "file", "packages/core/src/pkg/analysis/x.py", 3),
];

const ranked = (rows: [string, string | null, boolean][]) =>
  rows.map(([component, root, highlight], i) => ({ component, root, highlight, score: 1 - i / 10 }));

describe("normalizeRoot", () => {
  it("reads a root as a map path", () => {
    expect(normalizeRoot("app/views/")).toBe("app/views");
    expect(normalizeRoot("./app")).toBe("app");
    expect(normalizeRoot(".")).toBe("");
    expect(normalizeRoot(null)).toBeNull();
  });
});

describe("sinceLight", () => {
  it("lights the card at a highlighted root and its own files, not a touched sub-component", () => {
    const light = sinceLight(
      NODES,
      ranked([
        ["app", "app", true],
        ["static", "app/static", true],
        ["views", "app/views", false],
      ]),
    );
    const lit = light.highlightIds!;
    expect(light.cardOf.get("app")).toBe("D:app");
    expect(light.cardOf.get("static")).toBe("D:static");
    for (const id of ["D:app", "F:main", "D:static", "F:static"]) expect(lit.has(id)).toBe(true);
    // A touched component that is not highlighted stays faint inside a lit one.
    expect(lit.has("D:views")).toBe(false);
    expect(lit.has("F:views")).toBe(false);
    expect(light.ownerOf.get("F:static")).toBe("static");
    expect(light.ownerOf.get("F:main")).toBe("app");
  });

  it("keeps a lit card's ancestors at full strength and the rest of the map faint", () => {
    const lit = sinceLight(NODES, ranked([["static", "app/static", true]])).highlightIds!;
    for (const id of ["sys", "L:app", "G:app", "D:app"]) expect(lit.has(id)).toBe(true);
    expect(lit.has("L:docs")).toBe(false);
    expect(lit.has("D:docs")).toBe(false);
    expect(lit.has("F:main")).toBe(false);
  });

  it("lights the deepest folder containing a root the map folds away", () => {
    const light = sinceLight(NODES, ranked([["pkg", "packages/core/src/pkg/analysis/deep", true]]));
    expect(light.cardOf.get("pkg")).toBe("D:pkg");
    expect(light.highlightIds!.has("D:pkg")).toBe(true);
    expect(light.highlightIds!.has("F:x")).toBe(false);
  });

  it("lights the cards inside a root that sits within a compressed folder chain", () => {
    const light = sinceLight(NODES, ranked([["core", "packages/core", true]]));
    expect(light.cardOf.get("core")).toBe("D:pkg");
    expect(light.highlightIds!.has("F:x")).toBe(true);
  });

  it("lights nothing for a repo-wide or rootless component and lists it instead", () => {
    const light = sinceLight(
      NODES,
      ranked([
        ["repo", ".", true],
        ["misc", null, true],
      ]),
    );
    expect(light.highlightIds).toBeNull();
    expect(light.unplaced).toEqual(["repo", "misc"]);
  });

  it("dims nothing when no component is highlighted", () => {
    expect(sinceLight(NODES, ranked([["views", "app/views", false]])).highlightIds).toBeNull();
    expect(sinceLight(NODES, []).highlightIds).toBeNull();
  });

  it("names every component a card stands for, so the sheet matches the panel entry", () => {
    // "legacy" has no card inside its directory, so it lands on "app"'s folder.
    const light = sinceLight(
      NODES,
      ranked([
        ["app", "app", true],
        ["legacy", "app/legacy", true],
      ]),
    );
    expect(light.cardOf.get("legacy")).toBe("D:app");
    expect(componentsOf(light, "D:app")).toEqual(["app", "legacy"]);
    expect(componentsOf(light, "F:main")).toEqual(["app"]);
    expect(componentsOf(null, "D:app")).toEqual([]);
  });

  it("keeps a nested component the window did not touch faint inside a lit parent", () => {
    // "views" is a component of the repo but not in this window's ranking.
    const light = sinceLight(NODES, ranked([["app", "app", true]]), { app: "app", views: "app/views" });
    const lit = light.highlightIds!;
    expect(lit.has("D:app")).toBe(true);
    expect(lit.has("F:main")).toBe(true);
    expect(lit.has("D:views")).toBe(false);
    expect(lit.has("F:views")).toBe(false);
    // Without the repo's roots the parent would claim it.
    expect(sinceLight(NODES, ranked([["app", "app", true]])).highlightIds!.has("D:views")).toBe(true);
  });

  it("lists production code outside every component as not on the map", () => {
    const light = sinceLight(NODES, ranked([["(outside components)", null, true]]), { app: "app" });
    expect(light.highlightIds).toBeNull();
    expect(light.unplaced).toEqual(["(outside components)"]);
  });
});
