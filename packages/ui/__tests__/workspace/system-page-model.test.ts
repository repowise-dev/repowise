import { describe, expect, it } from "vitest";
import type { SystemEdge, SystemGraph, SystemNode } from "@repowise-dev/types/workspace";
import { WHOLE_SYSTEM, parseSystemPage, writeSystemPage } from "../../src/workspace/system-map/page-state";
import { SYSTEM_PAGE_COPY } from "../../src/workspace/system-map/page-copy";
import { connectionCounts, connectionsOf } from "../../src/workspace/system-map/connections";
import { linkWords, neighbourWords, providesWords } from "../../src/workspace/system-map/link-words";
import { buildSearchIndex, routeHits, searchMap } from "../../src/workspace/system-map/search-index";
import { answersFor, buildSystemView, neighbours, unlinkedParts } from "../../src/workspace/system-map/system-view";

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

  it("answers from both ends, with imports and shared history on their own", () => {
    const { calledBy, data, others } = answersFor(view, "bill::api");
    expect(calledBy.map((r) => r.partner)).toEqual(["shop::api"]);
    expect(data.map((r) => r.partner)).toEqual(["shop::jobs"]);
    expect(others.map((r) => [r.partner, r.link.role])).toEqual([["lib", "packages"]]);
  });

  it("tells what only packages or shared history link from what nothing was found for", () => {
    const { packagesOnly, namesOrHistory, notFound } = unlinkedParts(view);
    expect(packagesOnly.map((p) => p.id)).toEqual(["lib"]);
    expect(namesOrHistory.map((p) => p.id)).toEqual(["alone"]);
    expect(notFound).toEqual([]);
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

  it("counts distinct routes, and the links when the stored list was cut", () => {
    const some = { ...edge("a", "b", "http", 9), contract_refs: ["r1", "r2", "r1"] };
    const cut = { ...edge("a", "b", "http", 90), contract_refs: Array.from({ length: 50 }, (_, i) => `r${i}`) };
    // Repeats fill the stored list too, so few distinct routes can still be a part of them.
    const repeats = { ...cut, contract_refs: Array.from({ length: 50 }, (_, i) => `r${i % 8}`) };
    const words = (e: SystemEdge) => linkWords(buildSystemView(graph([node("a"), node("b")], [e])).links[0]!, SYSTEM_PAGE_COPY);
    expect(words(some)).toBe("2 routes");
    const grpc = { ...edge("a", "b", "grpc"), contract_refs: null, ref_count: 1 };
    expect(words(grpc)).toBe("1 gRPC method");
    expect(words({ ...grpc, whole_services: true })).toBe("1 gRPC service");
    expect(words(cut)).toBe("90 links");
    expect(words(repeats)).toBe("90 links");
  });
});

describe("the number on a line", () => {
  const counts = (...edges: SystemEdge[]) => connectionsOf([...buildSystemView(graph([node("a"), node("b")], edges)).links]).map(connectionCounts);

  it("counts the routes its caption names, not each call of one route", () => {
    const twice = { ...edge("a", "b", "http", 8), contract_refs: ["r1", "r2", "r3", "r4", "r5", "r6", "r7", "r1"] };
    expect(linkWords(buildSystemView(graph([node("a"), node("b")], [twice])).links[0]!, SYSTEM_PAGE_COPY)).toBe("7 routes");
    expect(counts(twice)).toEqual([{ there: 7, back: 0 }]);
  });

  it("counts the links where the caption does, as the list of routes was cut", () => {
    const cut = { ...edge("a", "b", "http", 90), contract_refs: Array.from({ length: 50 }, (_, i) => `r${i}`) };
    expect(counts(cut)).toEqual([{ there: 90, back: 0 }]);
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
