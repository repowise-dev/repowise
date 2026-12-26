import { describe, expect, it } from "vitest";
import type { SystemEdge, SystemGraph, SystemNode } from "@repowise-dev/types/workspace";
import { OUTSIDE, connectionsOf, countView, filterOptions, isDrawable, startingFilter, type MapFilter } from "../../src/workspace/system-map/connections";
import { boxDetail, drawSystem, type Drawing } from "../../src/workspace/system-map/draw-map";
import { drawRows } from "../../src/workspace/system-map/draw-rows";
import { dataWords } from "../../src/workspace/system-map/link-words";
import { SYSTEM_PAGE_COPY as copy } from "../../src/workspace/system-map/page-copy";
import { clearLeft, pointOn, type LaidLine } from "../../src/workspace/system-map/system-layout";
import { buildSystemView, type LinkRole, type SystemPart, type SystemView } from "../../src/workspace/system-map/system-view";
import { estimateText, fitText } from "../../src/workspace/system-map/text-fit";
import { traceFrom } from "../../src/workspace/system-map/trace";
import { makeSyntheticSystemGraph } from "./fixtures/synthetic-system-graph";

const node = (id: string, over: Partial<Omit<SystemNode, "kind">> & { kind?: string } = {}): SystemNode => {
  const [repo, path] = id.split("::");
  return { id, repo, service_path: path ?? null, name: path?.split("/").at(-1) ?? repo, kind: "service", provider_count: 0, consumer_count: 0, ...over } as SystemNode;
};
const edge = (source: string, target: string, kind = "http", over: Partial<SystemEdge> = {}): SystemEdge =>
  ({ id: `${source}->${target}:${kind}`, source, target, kind, weight: 1, match_type: "exact", confidence: 1, contract_refs: [], ...over }) as unknown as SystemEdge;
const viewOf = (nodes: SystemNode[], edges: SystemEdge[]): SystemView => buildSystemView({ nodes, edges } as unknown as SystemGraph);
const withRoles = (view: SystemView, ...roles: LinkRole[]): MapFilter => ({ hidden: new Set(), roles: new Set([...startingFilter(view).roles, ...roles]) });
const draw = (view: SystemView, room = 1000, filter = startingFilter(view)) => drawSystem(view, { filter, room, measure: estimateText, copy });
const titles = (d: Drawing) => d.bands.map((b) => [b.title, b.parts.map((p) => p.part.id).sort()]);

/** Lines that run through a box that is not one of their ends. */
function throughBoxes({ layout, lines }: Drawing): string[] {
  return layout.lines.flatMap(({ id, curves }) => {
    const { from, to } = lines.get(id)!;
    const points = curves.flatMap((c) => Array.from({ length: 41 }, (_, i) => pointOn(c, i / 40)));
    return [...layout.boxes].flatMap(([box, b]) =>
      box !== from && box !== to && points.some(([x, y]) => x > b.x && x < b.x + b.width && y > b.y && y < b.y + b.height) ? [`${id} through ${box}`] : [],
    );
  });
}

const LONG = "acme-warehouse-reports";

describe("text on the map", () => {
  it("keeps an ordinary long name whole, on more lines when it needs them", () => {
    const view = viewOf([node(`mono::plugins/${LONG}`, { kind: "plugin" }), node("mono::core")], [edge(`mono::plugins/${LONG}`, "mono::core", "package")]);
    for (const room of [326, 1000]) {
      const drawing = draw(view, room);
      const parts = drawing.bands.flatMap((b) => b.parts);
      expect(parts.find((p) => p.part.name === LONG)!.name.join("")).toBe(LONG);
      for (const p of parts) {
        const { width } = drawing.layout.boxes.get(p.part.id)!;
        for (const line of p.name) expect(estimateText(line, { size: 15, weight: 600 })).toBeLessThan(width - 40);
      }
    }
  });

  it("breaks after a hyphen, and shortens only what no number of lines would hold", () => {
    const width = (t: string) => t.length * 10;
    expect(fitText("acme-warehouse-reports", 160, 2, width)).toEqual({ lines: ["acme-warehouse-", "reports"], cut: false });
    expect(fitText("ab", 160, 1, width)).toEqual({ lines: ["ab"], cut: false });
    const long = fitText("x".repeat(90), 160, 2, width);
    expect(long.cut).toBe(true);
    expect(long.lines.every((l) => width(l) <= 160)).toBe(true);
  });

  it("leaves the command of a program to the panel", () => {
    const [part] = viewOf([node("mono::apps/api", { provides: { http: 3 } })], []).parts;
    const run = { what: "java -Xmx200m -jar /app/api-1.0.jar" } as NonNullable<SystemPart["run"]>;
    expect(boxDetail({ ...part!, run }, copy)).toBe("Service, 3 routes");
    expect(boxDetail({ ...part!, kind: "store", run: { ...run, what: "PostgreSQL" } }, copy)).toBe("Data store, PostgreSQL");
  });

  it("stays in the room it has when many lines pass a row", () => {
    const names = Array.from({ length: 36 }, (_, i) => `shop::part-${i}`);
    const edges = names.flatMap((a, i) => [1, 7, 17].flatMap((step) => (names[i + step] ? [edge(a, names[i + step]!)] : [])));
    for (const room of [730, 1078]) {
      const drawing = draw(viewOf(names.map((n) => node(n)), edges), room);
      expect(drawing.layout.width).toBeLessThanOrEqual(room);
      expect(throughBoxes(drawing)).toEqual([]);
    }
  });

  it("moves a title beside the lines that pass it, and leaves it when no place is free", () => {
    const down = (x: number): LaidLine => ({ id: String(x), startArrow: false, endArrow: true, forward: true, curves: [[[x, 0], [x, 30], [x, 60], [x, 90]]] });
    const title = { x: 0, y: 40, width: 60, height: 20 };
    const over = (x: number, line: number) => line > x - 4 && line < x + title.width + 4;
    expect(clearLeft([down(200)], title, 400)).toBe(0);
    const at = clearLeft([down(10), down(80)], title, 400);
    expect(at).toBeGreaterThan(0);
    expect([10, 80].some((x) => over(at, x))).toBe(false);
    expect(clearLeft(Array.from({ length: 40 }, (_, i) => down(i * 10)), title, 400)).toBe(0);
  });

  it("starts with the kind, and leaves the folder to the panel", () => {
    const { parts } = viewOf([node(`mono::plugins/${LONG}`, { kind: "plugin" }), node("mono::core"), node("mono::apps/x", { name: "web" })], []);
    const said = Object.fromEntries(parts.map((p) => [p.id, boxDetail(p, copy)]));
    expect(said).toEqual({ [`mono::plugins/${LONG}`]: "Plugin", "mono::core": "Service", "mono::apps/x": "Service" });
    // Two of one name at the root of their repositories are told apart by the repository.
    const twins = viewOf([node("one", { name: "api" }), node("two", { name: "api" })], []);
    expect(twins.parts.map((p) => boxDetail(p, copy))).toEqual(["Service, one", "Service, two"]);
  });
});

describe("lines of the map", () => {
  it("run around the boxes they pass, and stay in the room given", () => {
    const pairs = [["cli", "api"], ["api", "core"], ["cli", "core"], ["web", "api"], ["web", "core"], ["bot", "api"], ["core", "store"], ["bot", "store"], ["web", "auth"], ["auth", "core"]];
    const view = viewOf([...new Set(pairs.flat())].map((id) => node(id)), pairs.map(([a, b]) => edge(a!, b!)));
    for (const room of [326, 700, 1100]) {
      const drawing = draw(view, room);
      expect(throughBoxes(drawing)).toEqual([]);
      expect(drawing.layout.width).toBeLessThanOrEqual(room);
    }
  });

  it("keep clear of the boxes in a large system", () => {
    const view = buildSystemView(makeSyntheticSystemGraph({ services: 60, edges: 110, groups: 6 }));
    expect(throughBoxes(draw(view, 1000))).toEqual([]);
  });

  it("are one per pair and kind, with both ends marked when links run both ways", () => {
    const { links } = viewOf([node("a"), node("b")], [edge("a", "b"), edge("b", "a"), edge("a", "b", "db")]);
    expect(connectionsOf(links).map((l) => [l.role, l.arrows, l.links.length])).toEqual([["calls", "both", 2], ["data", "to", 1]]);
  });

  it("put a caller above what it calls", () => {
    const { layout } = draw(viewOf(["web", "api", "db"].map((id) => node(id)), [edge("web", "api"), edge("api", "db")]));
    const y = (id: string) => layout.boxes.get(id)!.y;
    expect([y("web") < y("api"), y("api") < y("db")]).toEqual([true, true]);
  });
});

describe("bands and filters", () => {
  const table = { strategy: "shared_table" } as Partial<SystemEdge>;
  const view = viewOf(
    [node("web"), node("api"), node("lib", { kind: "library" }), node("rep"), node("alone")],
    [edge("web", "api"), edge("api", "lib", "package"), edge("api", "rep", "db", table)],
  );

  it("shows run-time links first, and says what else links the parts left over", () => {
    expect(titles(draw(view))).toEqual([
      ["No caller found", ["web"]],
      ["Services", ["api"]],
      ["Shared code, only linked by packages: 1", ["lib"]],
      ["Only linked by a table name: 1", ["rep"]],
      ["No connection found yet: 1", ["alone"]],
    ]);
  });

  it("does not count one table name in two parts as data between them", () => {
    expect(countView(view)).toEqual({ parts: 5, repos: 5, connections: 1 });
    expect(filterOptions(view, copy).roles).toEqual([{ role: "calls", count: 1 }, { role: "packages", count: 1 }, { role: "tables", count: 1 }]);
    expect(traceFrom(view, "rep", "change").steps).toEqual([["rep"]]);
  });

  it("words a query on a table another part declares as likely", () => {
    const { links } = viewOf([node("a"), node("b")], [edge("a", "b", "db", { contract_refs: ["t1", "t2"] })]);
    expect([dataWords(links[0]!, "a", copy), dataWords(links[0]!, "b", copy)]).toEqual(["likely uses 2 tables it defines", "likely uses 2 tables defined here"]);
  });

  it("does not claim that a part another one calls has no caller", () => {
    const loop = viewOf([node("a"), node("b")], [edge("a", "b"), edge("b", "a")]);
    expect(draw(loop).bands.map((b) => b.title)).toEqual(["Services", null]);
    // With the caller hidden by a filter, the called part does not become a start.
    const pair = viewOf([node("shop::cli", { kind: "cli" }), node("shop::a"), node("shop::b")], [edge("shop::cli", "shop::a"), edge("shop::a", "shop::b")]);
    const filter = { ...startingFilter(pair), hidden: new Set([copy.kind("cli")]) };
    expect(draw(pair, 1000, filter).bands.map((b) => b.title)).toEqual(["Services", null]);
    // A loop starts at the part people come in through, and only that makes it the front.
    const shop = viewOf([node("api"), node("mid"), node("web", { kind: "frontend" })], [edge("api", "mid"), edge("mid", "web"), edge("web", "api")]);
    expect(titles(draw(shop))).toEqual([["Front", ["web"]], ["Services", ["api"]], [null, ["mid"]]]);
  });

  it("starts with packages when nothing else links the parts, and reads well with many", () => {
    const plugins = Array.from({ length: 14 }, (_, i) => node(`mono::plugins/acme-plugin-${i}`, { kind: "plugin" }));
    const mono = viewOf([node("mono::cli"), node("mono::core"), ...plugins], [edge("mono::cli", "mono::core", "package"), ...plugins.map((p) => edge(p.id, "mono::core", "package"))]);
    const drawing = draw(mono, 900);
    expect(drawing.lines.size).toBe(15);
    expect(throughBoxes(drawing)).toEqual([]);
    expect(drawing.layout.width).toBeLessThanOrEqual(900);
  });

  it("draws no parts, and parts with no links", () => {
    expect(draw(viewOf([], [])).bands).toEqual([]);
    expect(titles(draw(viewOf([node("a"), node("b")], [])))).toEqual([["No connection found yet: 2", ["a", "b"]]]);
    expect(isDrawable(buildSystemView(makeSyntheticSystemGraph({ services: 140, edges: 400, groups: 20 })))).toBe(false);
    // Joined by packages alone, which is what the map would start with.
    const packages = Array.from({ length: 90 }, (_, i) => node(`mono::packages/p${i}`));
    expect(isDrawable(viewOf(packages, packages.slice(1).map((p) => edge(p.id, "mono::packages/p0", "package"))))).toBe(false);
  });
});

describe("a map of names in rows", () => {
  const view = buildSystemView(makeSyntheticSystemGraph({ services: 140, edges: 400, groups: 20 }));
  const rows = (of: SystemView, options: Partial<Parameters<typeof drawRows>[1]> = {}) =>
    drawRows(of, { filter: startingFilter(of), room: 1078, measure: estimateText, copy, ...options });
  const all = new Set(["front", ...rows(view).bands.map((b) => b.key)]);

  it("has every part once its bands are open, with no name over another", () => {
    for (const room of [340, 730, 1078]) {
      const { layout, bands, dots } = rows(view, { room, opened: all });
      const parts = bands.flatMap((b) => b.parts.map((p) => p.part.id));
      expect(new Set(parts).size).toBe(parts.length);
      expect(parts.length).toBe(dots!.size);
      const boxes = [...layout.boxes.values()];
      for (const [i, a] of boxes.entries()) {
        expect(a.x + a.width).toBeLessThanOrEqual(room);
        expect(boxes.slice(i + 1).some((b) => a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height)).toBe(false);
      }
    }
  });

  it("folds a long band behind its button, but keeps what the chosen part touches", () => {
    const room = 340;
    const folded = rows(view, { room });
    const hidden = [...folded.dots!.keys()].filter((id) => !folded.layout.boxes.has(id));
    expect(hidden.length).toBe(folded.bands.reduce((n, b) => n + b.more, 0));
    expect(hidden.length).toBeGreaterThan(0);
    const line = [...folded.lines.values()].find((l) => !l.quiet && hidden.includes(l.to))!;
    const { layout } = rows(view, { room, keep: new Set([line.from]) });
    expect([layout.boxes.has(line.from), layout.boxes.has(line.to)]).toEqual([true, true]);
  });

  it("counts all the outside systems on their button, as the map of boxes does", () => {
    const outside = Array.from({ length: 30 }, (_, i) => node(`outside::${i}`, { kind: "outside" }));
    const services = Array.from({ length: 90 }, (_, i) => node(`s${i}`));
    const of = viewOf([...services, ...outside], [...services.slice(1).map((s) => edge(s.id, "s0")), ...outside.map((o, i) => edge(`s${i}`, o.id))]);
    const band = rows(of).bands.find((b) => b.key === OUTSIDE);
    expect(band?.more).toBe(30);
  });

  it("puts the most used first, with the biggest dot", () => {
    const users = Array.from({ length: 90 }, (_, i) => `s${i}`);
    const { bands, dots } = rows(viewOf(["a", "core", ...users].map((id) => node(id)), [edge("s1", "a"), ...users.map((u) => edge(u, "core"))]));
    const band = bands.find((b) => b.parts.some((p) => p.part.id === "core"))!;
    expect(band.parts[0]!.part.id).toBe("core");
    expect(dots!.get("core")).toBe(Math.max(...dots!.values()));
  });
});

describe("a trace", () => {
  const view = viewOf(["web", "api", "mail", "lib"].map((id) => node(id)), [edge("web", "api"), edge("mail", "api", "event"), edge("api", "lib", "package")]);

  const steps = (part: string, mode: "change" | "request") => traceFrom(view, part, mode).steps.map((s) => s.sort());

  it("carries a change back over calls and on with messages, and a request forward", () => {
    // `mail` depends on `api`, which sends to it.
    expect(steps("api", "change")).toEqual([["api"], ["mail", "web"]]);
    expect(steps("web", "request")).toEqual([["web"], ["api"], ["mail"]]);
    expect(steps("lib", "change")).toEqual([["lib"], ["api"], ["mail", "web"]]);
  });
});
