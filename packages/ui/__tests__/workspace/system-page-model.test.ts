import { describe, expect, it } from "vitest";
import type { SystemEdge, SystemGraph, SystemNode } from "@repowise-dev/types/workspace";
import { WHOLE_SYSTEM, parseSystemPage, writeSystemPage } from "../../src/workspace/system-map/page-state";
import { SYSTEM_PAGE_COPY } from "../../src/workspace/system-map/page-copy";
import { linkWords, neighbourWords, providesWords } from "../../src/workspace/system-map/link-words";
import { BOX_HEIGHT, BOX_WIDTH, layoutSystem, type LayoutLine } from "../../src/workspace/system-map/system-layout";
import { buildSearchIndex, routeHits, searchMap } from "../../src/workspace/system-map/search-index";
import { answersFor, buildSystemView, neighbours, unlinkedParts } from "../../src/workspace/system-map/system-view";
import { makeSyntheticSystemGraph } from "./fixtures/synthetic-system-graph";

const node = (id: string, group?: string): SystemNode => {
  const [repo, path] = id.split("::");
  return { id, repo, service_path: path ?? null, name: path?.split("/").at(-1) ?? repo, kind: "service", provider_count: 0, consumer_count: 0, ...(group ? { group } : {}) } as SystemNode;
};
const edge = (source: string, target: string, kind = "http", weight = 1): SystemEdge =>
  ({ id: `${source}->${target}:${kind}`, source, target, kind, weight, match_type: "exact", confidence: 1, contract_refs: [] }) as unknown as SystemEdge;
const graph = (nodes: SystemNode[], edges: SystemEdge[], groups?: { id: string; label: string }[]) => ({ nodes, edges, ...(groups ? { groups } : {}) }) as unknown as SystemGraph;

describe("system view", () => {
  const view = buildSystemView(
    graph(
      [node("shop::api", "g1"), node("shop::jobs", "g1"), node("bill::api"), node("lib"), node("alone")],
      [
        edge("shop::api", "bill::api", "http", 3),
        edge("shop::api", "bill::api", "grpc"),
        edge("shop::jobs", "bill::api", "event"),
        edge("bill::api", "lib", "package"),
        edge("shop::jobs", "alone", "co_change"),
      ],
      [{ id: "g1", label: "Shop" }],
    ),
  );

  it("names the repository where a bare name would not say which part it is", () => {
    expect(view.parts.map((p) => p.label)).toEqual(["alone", "bill / api", "jobs", "lib", "shop / api"]);
  });

  it("gives every part and system a label of its own, and shows the stored name", () => {
    const at = (id: string, group: string) => node(id, group);
    const { parts, systems } = buildSystemView(
      graph(
        [at("a::api", "linked:1"), at("b::api", "linked:1"), at("c::api", "linked:2"), at("c::x/api", "linked:2"), at("d::cart/src", "g3"), at("d::web", "g3")],
        [edge("a::api", "b::api")],
        [{ id: "linked:1", label: "api" }, { id: "linked:2", label: "api" }, { id: "g3", label: "Shop" }],
      ),
    );
    expect(parts.map((p) => p.label)).toEqual(["a / api", "b / api", "c / api", "c / x/api", "src", "web"]);
    expect(parts.find((p) => p.id === "d::cart/src")!.name).toBe("src");
    // The linked systems go by their most used part.
    expect(systems.map((x) => x.label)).toEqual(["Shop", "b / api", "c / api"]);
  });

  it("folds the call kinds of a pair and leaves packages and co-changes out of the links", () => {
    expect(view.links.map((l) => [l.id, l.facts.length])).toEqual([
      ["shop::api->bill::api:calls", 2],
      ["shop::jobs->bill::api:messages", 1],
    ]);
  });

  it("answers from both ends, with imports in words", () => {
    const { calledBy, data, importsFrom } = answersFor(view, "bill::api");
    expect(calledBy.map((r) => r.partner)).toEqual(["shop::api"]);
    expect(data.map((r) => r.partner)).toEqual(["shop::jobs"]);
    expect(importsFrom).toEqual(["lib"]);
  });

  it("tells a part only packages link from one nothing was found for", () => {
    const { packagesOnly, notFound } = unlinkedParts(view);
    expect(packagesOnly.map((p) => p.id)).toEqual(["lib"]);
    expect(notFound.map((p) => p.id)).toEqual(["alone"]);
  });

  it("folds neighbours by system, and opens the part when only one is involved", () => {
    const usedBy = neighbours(view, new Set(["bill::api"]), "usedBy");
    expect(usedBy).toMatchObject({ rows: [{ open: { system: "g1" }, label: "Shop", parts: 2 }], parts: 2 });
    expect(neighbourWords(usedBy.rows[0]!, SYSTEM_PAGE_COPY)).toBe("2 connections");
    const uses = neighbours(view, new Set(["shop::api", "shop::jobs"]), "uses");
    expect(uses.rows).toMatchObject([{ open: { part: "bill::api" }, label: "bill / api", parts: 1 }]);
    // One connection says what it carries instead of counting itself.
    const one = neighbours(view, new Set(["shop::jobs"]), "uses");
    expect(neighbourWords(one.rows[0]!, SYSTEM_PAGE_COPY)).toBe("1 topic");
  });

  it("says what a part provides by kind, and nothing when the graph does not", () => {
    const { parts } = buildSystemView(graph([{ ...node("a"), provides: { data: 1, http: 27 } }, { ...node("b"), provider_count: 18 }], []));
    expect(parts.map((p) => providesWords(p, SYSTEM_PAGE_COPY))).toEqual(["27 routes, 1 table", ""]);
  });

  it("counts distinct routes, and says when the stored list was cut", () => {
    const some = { ...edge("a", "b", "http", 9), contract_refs: ["r1", "r2", "r1"] };
    const cut = { ...edge("a", "b", "http", 90), contract_refs: Array.from({ length: 50 }, (_, i) => `r${i}`) };
    // Repeats fill the stored list too, so few distinct routes can still be a part of them.
    const repeats = { ...cut, contract_refs: Array.from({ length: 50 }, (_, i) => `r${i % 8}`) };
    const words = (e: SystemEdge) => linkWords(buildSystemView(graph([node("a"), node("b")], [e])).links[0]!, SYSTEM_PAGE_COPY);
    expect(words(some)).toBe("2 routes");
    const grpc = { ...edge("a", "b", "grpc"), contract_refs: null, ref_count: 1 };
    expect(words(grpc)).toBe("1 gRPC method");
    expect(words({ ...grpc, whole_services: true })).toBe("1 gRPC service");
    expect(words(cut)).toBe("50 routes or more");
    expect(words(repeats)).toBe("8 routes or more");
  });
});

/** Points along a path of cubic curves. */
function trace(path: string): [number, number][] {
  const n = path.match(/-?[\d.]+/g)!.map(Number);
  const out: [number, number][] = [];
  let [x0, y0] = [n[0]!, n[1]!];
  for (let i = 2; i < n.length; i += 6) {
    const [x1, y1, x2, y2, x3, y3] = n.slice(i, i + 6) as [number, number, number, number, number, number];
    for (let t = 0; t <= 1; t += 0.02) {
      const u = 1 - t;
      const mix = (a: number, b: number, c: number, d: number) => u ** 3 * a + 3 * u * u * t * b + 3 * u * t * t * c + t ** 3 * d;
      out.push([mix(x0, x1, x2, x3), mix(y0, y1, y2, y3)]);
    }
    [x0, y0] = [x3, y3];
  }
  return out;
}

describe("system layout", () => {
  const line = (from: string, to: string): LayoutLine => ({ id: `${from}->${to}`, from, to });
  const shop = [
    ["web", "cart"], ["web", "orders"], ["web", "users"], ["web", "ship"], ["web", "catalog"],
    ["orders", "pay"], ["orders", "ship"], ["ship", "queue"], ["queue", "mail"], ["cart", "users"], ["pay", "web"],
  ].map(([a, b]) => line(a!, b!));
  const ids = [...new Set(shop.flatMap((l) => [l.from, l.to]))];
  const layout = layoutSystem(ids, shop, 1100)!;

  it("puts a caller left of what it calls, and points a loop's closing line back", () => {
    const x = (id: string) => layout.boxes.get(id)!.x;
    for (const l of layout.lines) {
      const { from, to } = shop.find((s) => s.id === l.id)!;
      expect(l.startArrow ? x(to) < x(from) : x(from) < x(to)).toBe(true);
    }
    expect(layout.lines.filter((l) => l.startArrow).map((l) => l.id)).toHaveLength(1);
  });

  it("leaves room for an arrowhead only at the ends that carry one", () => {
    const ends = (arrows: NonNullable<LayoutLine["arrows"]>) => {
      const { boxes, lines } = layoutSystem(["app", "db"], [{ ...line("app", "db"), arrows }], 1100)!;
      const points = lines[0]!.path.match(/-?[\d.]+/g)!.map(Number);
      return [points[0]! - boxes.get("app")!.x - BOX_WIDTH, boxes.get("db")!.x - points.at(-2)!].map((gap) => gap > 0);
    };
    expect(ends("to")).toEqual([false, true]);
    expect(ends("both")).toEqual([true, true]);
    expect(ends("none")).toEqual([false, false]);
  });

  it("keeps boxes apart and lines out of the boxes they pass", () => {
    const boxes = [...layout.boxes];
    for (const [a, p] of boxes) {
      for (const [b, q] of boxes) {
        if (a !== b && p.x === q.x) expect(Math.abs(p.y - q.y)).toBeGreaterThanOrEqual(BOX_HEIGHT);
      }
    }
    for (const l of layout.lines) {
      const { from, to } = shop.find((s) => s.id === l.id)!;
      for (const [id, { x, y }] of boxes) {
        if (id === from || id === to) continue;
        const inside = trace(l.path).filter(([px, py]) => px > x && px < x + BOX_WIDTH && py > y && py < y + BOX_HEIGHT);
        expect(inside, `${l.id} through ${id}`).toEqual([]);
      }
    }
  });

  it("widens the boxes for a long name only as far as the columns leave room", () => {
    const short = [line("app", "db")];
    expect(layoutSystem(["app", "db"], short, 1100, 100)!.boxWidth).toBe(BOX_WIDTH);
    expect(layoutSystem(["app", "db"], short, 1100, 220)!.boxWidth).toBe(220);
    expect(layoutSystem(["app", "db"], short, 1100, 900)!.boxWidth).toBe(240);
    const tight = layoutSystem(["app", "db"], short, 460, 900)!;
    expect(tight.boxWidth).toBeGreaterThan(BOX_WIDTH);
    expect(tight.boxWidth).toBeLessThan(240);
    expect(tight.width).toBeLessThanOrEqual(460);
  });

  it("stays inside the room it was given, and says so when it cannot", () => {
    expect(layout.width).toBeLessThanOrEqual(1100);
    expect(layoutSystem(ids, shop, 380)).toBeNull();
    const big = makeSyntheticSystemGraph({ services: 140, edges: 400, groups: 20 });
    expect(layoutSystem(big.nodes.map((n) => n.id), big.edges.map((e) => line(e.source, e.target)), 1100)).toBeNull();
  });
});

describe("system page URL", () => {
  const parse = (query: string) => {
    const params = new URLSearchParams(query);
    return parseSystemPage((key) => params.get(key));
  };

  it.each([
    ["node=a::x", { part: "a::x", with: null, system: null }],
    ["node=a&with=b", { part: "a", with: "b", system: null }],
    ["system=g1", { part: null, with: null, system: "g1" }],
    // Links written for the earlier map.
    ["focus=a&kinds=http", { part: "a", with: null, system: null }],
    ["edge=a::x->b::y:http", { part: "a::x", with: "b::y", system: null }],
    ["view=between&a=a&b=b", { part: "a", with: "b", system: null }],
    ["lens=blast&from=a", { part: "a", with: null, system: null }],
    ["group=g2", { part: null, with: null, system: "g2" }],
    ["open=g1,g2,tray", { part: null, with: null, system: "g2" }],
    ["lens=core&band=x", WHOLE_SYSTEM],
    ["edge=broken", WHOLE_SYSTEM],
  ])("%s", (query, state) => expect(parse(query)).toEqual(state));

  it("writes what it reads, drops what it replaces and keeps what is not its own", () => {
    const params = new URLSearchParams("focus=old&lens=blast&from=old&theme=dark");
    writeSystemPage(params, { part: "a", with: "b", system: null });
    expect(params.toString()).toBe("theme=dark&node=a&with=b");
    expect(parse(params.toString())).toEqual({ part: "a", with: "b", system: null });
  });
});

describe("search", () => {
  const nodes = ["carts", "catalogue", "front-end"].map((id) => node(id));
  const index = buildSearchIndex({ nodes }, buildSystemView(graph(nodes, [])));

  it("leaves near spellings out when a name holds the words as typed", () => {
    expect(searchMap(index, "cart").map((h) => h.id)).toEqual(["carts"]);
    expect(searchMap(index, "catalouge").map((h) => h.id)).toEqual(["catalogue"]);
  });

  it("names a route as the evidence does, routes that hold the words first, and the file behind any other", () => {
    const link = (contract_id: string, provider_repo: string) => ({
      contract_id, contract_type: "http", provider_repo, provider_file: "api.go", consumer_repo: "front-end", consumer_file: "api/cart/index.js",
    });
    const hits = routeHits([link("http::GET::/catalogue/{param}", "catalogue"), link("http::DELETE::/carts/{param}", "carts")], index.resolve, "cart");
    expect(hits).toEqual([
      expect.objectContaining({ label: "DELETE /carts/{param}", matchedFile: null }),
      expect.objectContaining({ label: "GET /catalogue/{param}", matchedFile: "api/cart/index.js" }),
    ]);
  });
});
