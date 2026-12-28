import { describe, expect, it } from "vitest";
import type { SystemEdge, SystemGraph, SystemNode } from "@repowise-dev/types";
import { buildSearchIndex, routeHits, searchMap, type SystemMapRouteLink } from "../../src/workspace/system-map/search-index";
import { buildSystemView } from "../../src/workspace/system-map/system-view";
import { shortcutFor } from "../../src/workspace/system-map/shortcuts";

function node(id: string, over: Partial<SystemNode> = {}): SystemNode {
  return {
    id,
    repo: id.split("::")[0] ?? id,
    service_path: null,
    name: id,
    kind: "service",
    provider_count: 0,
    consumer_count: 0,
    contract_types: [],
    is_orphan_provider: false,
    is_orphan_consumer: false,
    is_isolated: false,
    ...over,
  };
}

function edge(source: string, target: string, over: Partial<SystemEdge> = {}): SystemEdge {
  return {
    id: `${source}->${target}`,
    source,
    target,
    kind: "http",
    match_type: "exact",
    confidence: 1,
    weight: 1,
    structural: true,
    contract_refs: [],
    ...over,
  };
}

const grouped: SystemGraph = {
  version: 1,
  generated_at: "2026-10-24T00:00:00Z",
  nodes: [
    node("webapp", { group: "tag:storefront", provider_count: 1, consumer_count: 4 }),
    node("mobile", { group: "tag:storefront" }),
    node("ordering.api", { group: "tag:ordering", provider_count: 6 }),
    node("ordering.worker", { group: "tag:ordering" }),
    node("shared.lib"),
  ],
  edges: [
    edge("webapp", "ordering.api", { weight: 2 }),
    edge("mobile", "ordering.api", { kind: "event" }),
    edge("ordering.worker", "ordering.api", { kind: "event" }),
    edge("ordering.api", "shared.lib", { id: "pkg", kind: "package", weight: 5 }),
  ],
  groups: [
    { id: "tag:storefront", label: "Storefront", source: "tag", member_count: 2 },
    { id: "tag:ordering", label: "Ordering", source: "tag", member_count: 2 },
  ],
};

describe("search ranking", () => {
  const index = buildSearchIndex(grouped, buildSystemView(grouped));

  it("ranks the closest service name first, services before groups, and needs two characters", () => {
    const hits = searchMap(index, "ordering");
    expect(hits[0]).toMatchObject({ kind: "service", id: "ordering.api" });
    expect(hits.map((h) => h.kind)).toEqual(["service", "service", "group"]);
    expect(hits.at(-1)).toMatchObject({ kind: "group", id: "tag:ordering", label: "Ordering" });
    expect(searchMap(index, "o")).toEqual([]);
    expect(searchMap(index, "  ")).toEqual([]);
  });

  it("finds a group by its label and a service by a typo", () => {
    expect(searchMap(index, "storefront")[0]).toMatchObject({ kind: "group", id: "tag:storefront" });
    expect(searchMap(index, "webap")[0]).toMatchObject({ kind: "service", id: "webapp" });
  });

  it("caps each section", () => {
    const many = { nodes: Array.from({ length: 20 }, (_, i) => node(`svc-${i}`)), groups: [], edges: [] } as unknown as SystemGraph;
    expect(searchMap(buildSearchIndex(many, buildSystemView(many)), "svc", 4)).toHaveLength(4);
  });
});

describe("route hits", () => {
  const link = (contract_id: string, provider_repo: string, consumer_repo: string): SystemMapRouteLink => ({
    contract_id,
    contract_type: "http",
    provider_repo,
    provider_file: "a.cs",
    consumer_repo,
    consumer_file: "b.cs",
  });
  const resolve = buildSearchIndex(grouped, buildSystemView(grouped)).resolve;

  it("groups links per route and provider, names the top caller, and orders by links", () => {
    const hits = routeHits(
      [
        link("GET /orders", "ordering.api", "webapp"),
        link("GET /orders", "ordering.api", "webapp"),
        link("GET /orders", "ordering.api", "mobile"),
        link("GET /status", "ordering.api", "mobile"),
      ],
      resolve,
    );
    expect(hits).toEqual([
      expect.objectContaining({ kind: "route", label: "GET /orders", provider: "ordering.api", consumer: "webapp", otherConsumers: 1 }),
      expect.objectContaining({ label: "GET /status", consumer: "mobile", otherConsumers: 0 }),
    ]);
  });

  it("drops a caller in the provider's own service and a provider not on the map", () => {
    const hits = routeHits([link("GET /self", "ordering.api", "ordering.api"), link("GET /gone", "elsewhere", "webapp")], resolve);
    expect(hits).toEqual([expect.objectContaining({ label: "GET /self", consumer: null })]);
  });
});

describe("shortcut keys", () => {
  it("maps each key, and leaves typing and handled keys alone", () => {
    expect(shortcutFor({ key: "/" })).toBe("search");
    expect(shortcutFor({ key: "k", ctrlKey: true })).toBe("search");
    expect(shortcutFor({ key: "k", metaKey: true })).toBe("search");
    expect(shortcutFor({ key: "Escape" })).toBe("back");
    expect(shortcutFor({ key: "x" })).toBeNull();
    expect(shortcutFor({ key: "/", ctrlKey: true })).toBeNull();
    expect(shortcutFor({ key: "/", altKey: true })).toBeNull();
    expect(shortcutFor({ key: "Escape", defaultPrevented: true })).toBeNull();
    expect(shortcutFor({ key: "/", target: document.createElement("input") })).toBeNull();
    // Ctrl+K reaches the page from any field; nothing reaches it from inside a dialog.
    expect(shortcutFor({ key: "k", ctrlKey: true, target: document.createElement("input") })).toBe("search");
    const dialog = document.createElement("div");
    dialog.setAttribute("role", "dialog");
    const inside = dialog.appendChild(document.createElement("button"));
    expect(shortcutFor({ key: "Escape", target: inside })).toBeNull();
  });
});
