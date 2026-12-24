import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import type { CrossRepoBlastRadius, ExtractionDiagnostics } from "@repowise-dev/types/workspace";
import { SystemPage, WHOLE_SYSTEM, type SystemPageState } from "../../src/workspace/system-map";
import { buildRunSystemView } from "../../src/workspace/system-map/run-view";
import { linkWords } from "../../src/workspace/system-map/link-words";
import { SYSTEM_PAGE_COPY } from "../../src/workspace/system-map/page-copy";
import { drawSystem } from "../../src/workspace/system-map/system-drawing";
import { buildPartPrompt } from "../../src/workspace/system-map/part-prompt";
import { answersFor } from "../../src/workspace/system-map/system-view";
import type { Impact } from "../../src/workspace/system-map/use-impact";
import { buildSearchIndex } from "../../src/workspace/system-map/search-index";
import { RUN_GRAPH, RUN_VIEW } from "./fixtures/run-view";

const view = buildRunSystemView(RUN_VIEW, RUN_GRAPH);

describe("the prompt of one part", () => {
  const impactOf = (id: string, impact: Impact) => {
    const part = view.byId.get(id)!;
    const text = buildPartPrompt({ part, view, answers: answersFor(view, id), impact });
    return text.split("## What a change can affect\n\n")[1]!.split("\n")[0];
  };

  it("says that a service was not checked, and only of a topic that it is not a service", () => {
    expect(impactOf("orders", "none")).toBe("Not checked.");
    expect(impactOf("audit", "none")).toBe("Worked out for services only.");
  });

  it("does not deny the links it lists when the impact is not known", () => {
    const unknown = { impacted: [], total_impacted: 0, undetermined_targets: ["shop::src/orders"] } as unknown as CrossRepoBlastRadius;
    expect(impactOf("orders", unknown)).toMatch(/^Cannot tell. This check does not follow/);
  });
});

describe("run view model", () => {
  it("draws the way the call or the data goes, and no way where it is not known", () => {
    expect(view.links.map((l) => [l.from, l.to, l.arrows])).toEqual([
      ["paid", "mailer", "to"],
      ["orders", "api.stripe.com", "to"],
      ["orders", "audit", "to"],
      ["orders", "db", "both"],
      ["orders", "paid", "to"],
      ["web", "cache", "none"],
      ["web", "orders", "to"],
    ]);
  });

  it("drops 'direction not known' once another entry gives the direction", () => {
    const both = [...RUN_VIEW.edges, { ...RUN_VIEW.edges.find((e) => e.kind === "uses")!, id: "orders-uses-db", source: "orders", target: "db" }];
    const link = buildRunSystemView({ ...RUN_VIEW, edges: both }, RUN_GRAPH).links.find((l) => l.from === "orders" && l.role === "data")!;
    expect(link.facts.map((f) => f.relation)).toEqual(["writes", "reads"]);
  });

  it("puts a unit that answers calls before a job on the same code, and finds a route in a library one unit ships", () => {
    const job = { ...RUN_VIEW.nodes.find((n) => n.id === "orders")!, id: "migrate", name: "a-migrate", kind: "job" as const };
    const withJob = buildRunSystemView({ ...RUN_VIEW, nodes: [job, ...RUN_VIEW.nodes] }, RUN_GRAPH);
    expect(withJob.byService.get("shop::src/orders")?.map((p) => p.id)).toEqual(["orders", "migrate"]);
    const { resolve } = buildSearchIndex(RUN_GRAPH, withJob);
    expect(resolve("shop", "libs/ui/client.ts")).toBe("web");
    // The run view names its services itself, so a system graph that did not load takes no route away.
    const alone = { nodes: [], groups: [] };
    const search = buildSearchIndex(alone, buildRunSystemView(RUN_VIEW, alone));
    expect(search.resolve("shop", "src/orders/api.py")).toBe("orders");
    expect(search.resolve("shop", "libs/ui/client.ts")).toBe("web");
  });

  it("draws one line for two protocols one way, and two when a message goes back", () => {
    const call = RUN_VIEW.edges.find((e) => e.source === "web" && e.kind === "calls")!;
    const socket = { ...call, id: "socket", protocol: "socket", count: 1 };
    const withSocket = (edge: typeof call) => buildRunSystemView({ ...RUN_VIEW, edges: [...RUN_VIEW.edges, edge] }, RUN_GRAPH);
    const between = (v: typeof view) => v.links.filter((l) => l.role === "calls" && [l.user, l.provider].sort().join() === "orders,web");

    const same = between(withSocket(socket));
    expect(same.map((l) => l.facts.map((f) => f.unit))).toEqual([["http", "socket"]]);
    expect(linkWords(same[0]!, SYSTEM_PAGE_COPY)).toMatch(/route.*, 1 socket channel$/);

    const back = withSocket({ ...socket, source: "orders", target: "web" });
    expect(between(back).map((l) => [l.from, l.to])).toEqual([["orders", "web"], ["web", "orders"]]);
    const { layout } = drawSystem(back, 1200)!;
    const paths = layout.lines.filter((l) => ["orders->web", "web->orders"].includes(l.id)).map((l) => l.path);
    expect(new Set(paths).size).toBe(2);
  });

  it("tells two stores of one name apart by the repository that deploys them", () => {
    const db = RUN_VIEW.nodes.find((n) => n.id === "db")!;
    const two = buildRunSystemView({ ...RUN_VIEW, nodes: [...RUN_VIEW.nodes, { ...db, id: "db-2", repos: ["shop", "infra"] }] }, RUN_GRAPH);
    expect(two.parts.filter((p) => p.kind === "store").map((p) => p.name)).toEqual(["cache", "db (shop)", "db (shop, infra)"]);
  });

  it("finds a unit by the service its code belongs to", () => {
    expect(view.byService.get("shop::src/orders")?.map((p) => p.id)).toEqual(["orders"]);
  });
});

const ONE_AFFECTED = { impacted: [{ id: "shop::src/web", name: "web", distance: 1 }], total_impacted: 1 };

function mount(start: Partial<SystemPageState> = {}, impact: object = ONE_AFFECTED) {
  const loadImpact = vi.fn(async () => impact as unknown as CrossRepoBlastRadius);
  function Host() {
    const [state, setState] = useState<SystemPageState>({ ...WHOLE_SYSTEM, ...start });
    return <SystemPage graph={RUN_GRAPH} runView={RUN_VIEW} state={state} onStateChange={setState} loadImpact={loadImpact} />;
  }
  render(<Host />);
  return loadImpact;
}
const column = (name: string) => within(screen.getByRole("region", { name }));

describe("system page over a run view", () => {
  it("says which images were not placed and which unit has no deploy file", () => {
    mount();
    expect(screen.getByText("Not placed, as no code here was matched: sidecar.")).toBeInTheDocument();
    expect(screen.getByText("Service, Can run, no deploy file found")).toBeInTheDocument();
    const map = within(screen.getByRole("group", { name: "Map" }));
    expect(map.queryByRole("button", { name: /sidecar/ })).toBeNull();
    expect(map.getByRole("button", { name: /^db,/ })).toHaveTextContent("Data store, postgres");
  });

  it("names whole gRPC services, not methods, where the server says so", () => {
    const edges = RUN_VIEW.edges.map((e) => (e.source === "web" && e.kind === "calls" ? { ...e, protocol: "grpc", count: 1, whole_services: true } : e));
    render(<SystemPage runView={{ ...RUN_VIEW, edges }} state={{ ...WHOLE_SYSTEM, part: "orders" }} onStateChange={() => {}} />);
    expect(column("Called by").getByRole("button", { name: /web/ })).toHaveTextContent("1 gRPC service");
  });

  it("lists what the services use beside them, and leaves an image that was not placed to the note", () => {
    mount();
    const table = column("Services and what they use");
    expect(table.getByRole("button", { name: "db" })).toBeInTheDocument();
    expect(table.queryByRole("button", { name: "sidecar" })).toBeNull();
  });

  it("shows the folder of a service whose name does not say it, on its box and in the table", () => {
    const nodes = RUN_VIEW.nodes.map((n) => (n.id === "orders" ? { ...n, name: "@shop/orders-api" } : n));
    render(<SystemPage runView={{ ...RUN_VIEW, nodes }} state={WHOLE_SYSTEM} onStateChange={() => {}} />);
    const map = within(screen.getByRole("group", { name: "Map" }));
    expect(map.getByRole("button", { name: /^@shop\/orders-api,/ })).toHaveTextContent("src/orders");
    expect(column("Services and what they use").getByText(/^Service, src\/orders/)).toBeInTheDocument();
  });

  it("says once which calls of a service matched nothing, on the program that answers calls", () => {
    const job = { ...RUN_VIEW.nodes.find((n) => n.id === "orders")!, id: "migrate", name: "a-migrate", kind: "job" as const };
    const diagnostics = { unmatched_consumers: [{ repo: "shop", file_path: "src/orders/api.py", reason: "no_provider" }] } as unknown as ExtractionDiagnostics;
    const show = (part: string) =>
      render(<SystemPage graph={RUN_GRAPH} diagnostics={diagnostics} runView={{ ...RUN_VIEW, nodes: [job, ...RUN_VIEW.nodes] }} state={{ ...WHOLE_SYSTEM, part }} onStateChange={() => {}} />);
    const { unmount } = show("orders");
    expect(screen.getByText(/1 more call matched nothing/)).toBeInTheDocument();
    unmount();
    show("migrate");
    expect(screen.queryByText(/matched nothing/)).toBeNull();
  });

  it("says on its box what a service provides", () => {
    const nodes = RUN_VIEW.nodes.map((n) => (n.id === "orders" ? { ...n, provides: { http: 3 } } : n));
    render(<SystemPage runView={{ ...RUN_VIEW, nodes }} state={WHOLE_SYSTEM} onStateChange={() => {}} />);
    const map = within(screen.getByRole("group", { name: "Map" }));
    expect(map.getByRole("button", { name: /^orders,/ })).toHaveTextContent("3 routes");
    expect(map.getByRole("button", { name: /^web,/ })).toHaveTextContent("Service");
  });

  it("answers for a unit with its stores, topics and outside systems, and asks impact by service", async () => {
    // A link from the graph's page names the service, not the unit.
    const loadImpact = mount({ part: "shop::src/orders" });
    expect(loadImpact).toHaveBeenCalledWith("shop::src/orders");
    expect(await column("If it changes").findByRole("button", { name: /web/ })).toBeInTheDocument();
    expect(column("Calls").getByRole("button", { name: /api\.stripe\.com/ })).toHaveTextContent("from its configuration");
    expect(column("Data and queues").getByRole("button", { name: /db/ })).toHaveTextContent("writes, reads");
    fireEvent.click(column("Called by").getByRole("button", { name: /web/ }));
    expect(column("Called by").getByText("web calls orders").closest("li")).toHaveTextContent("shop/src/web/main.go:12");
  });

  it("says a topic has no reader found, and does not guess its impact", () => {
    const loadImpact = mount({ part: "audit" });
    expect(screen.getByText("No reader found.")).toBeInTheDocument();
    expect(screen.getByText("Worked out for services only.")).toBeInTheDocument();
    expect(loadImpact).not.toHaveBeenCalled();
  });

  it("tells a side of a topic that is not known from one where nobody was found", () => {
    const { unread: _, ...bare } = RUN_VIEW.nodes.find((n) => n.id === "audit")!;
    const nodes = RUN_VIEW.nodes.map((n) => (n.id === "audit" ? bare : n));
    render(<SystemPage runView={{ ...RUN_VIEW, nodes }} state={{ ...WHOLE_SYSTEM, part: "audit" }} onStateChange={() => {}} />);
    expect(screen.getByText("Who reads it is not known.")).toBeInTheDocument();
    expect(screen.queryByText("No reader found.")).toBeNull();
    expect(screen.queryByRole("region", { name: "Called by" })).toBeNull();
  });

  it("explains a view of names alone without saying their users were not found", () => {
    const nodes = RUN_VIEW.nodes.filter((n) => n.kind === "topic" || n.kind === "outside");
    render(<SystemPage runView={{ ...RUN_VIEW, nodes, edges: [] }} state={WHOLE_SYSTEM} onStateChange={() => {}} />);
    expect(screen.getByText(/^This view lists topics and outside systems only/)).toBeInTheDocument();
    expect(screen.queryByText(/No connection found yet/)).toBeNull();
  });

  it("says likely where another unit could be the one that calls", () => {
    const edges = RUN_VIEW.edges.map((e) => (e.source === "web" && e.kind === "calls" ? { ...e, level: "guess" as const } : e));
    render(<SystemPage runView={{ ...RUN_VIEW, edges }} state={{ ...WHOLE_SYSTEM, part: "orders" }} onStateChange={() => {}} />);
    expect(column("Called by").getByRole("button", { name: /web/ })).toHaveTextContent("likely 3 routes");
  });

  it("names the libraries a unit ships and where the unit was read", () => {
    mount({ part: "web" });
    expect(screen.getByText("Ships ui.")).toBeInTheDocument();
    expect(screen.getByText(/^Read from/)).toHaveTextContent("Read from shop/compose.yaml:3: service web builds ./src/web");
    expect(screen.getByText(/Named in a deploy file/)).toBeInTheDocument();
  });

  it("lists an affected library without a way to open it, since nothing runs it on its own", async () => {
    mount({ part: "orders" }, { impacted: [{ id: "shop::libs/ui", name: "ui", distance: 1 }], total_impacted: 1 });
    expect(await column("If it changes").findByText("ui")).toBeInTheDocument();
    expect(column("If it changes").queryByRole("button", { name: /ui/ })).toBeNull();
  });

  it("does not say a part has no connection beside the links it lists", async () => {
    mount({ part: "orders" }, { impacted: [], total_impacted: 0, undetermined_targets: ["shop::src/orders"] });
    expect(await column("If it changes").findByText(/does not follow the kind of link/)).toBeInTheDocument();
  });

  it("names a deploy file at the workspace root without a repository", () => {
    const nodes = RUN_VIEW.nodes.map((n) => (n.id === "web" ? { ...n, evidence: [{ repo: null, file: "compose.yml", line: null, says: "web builds web" }] } : n));
    render(<SystemPage runView={{ ...RUN_VIEW, nodes }} state={{ ...WHOLE_SYSTEM, part: "web" }} onStateChange={() => {}} />);
    expect(screen.getByText(/^Read from/)).toHaveTextContent("Read from compose.yml: web builds web");
  });

  it("explains a line without an arrow head", () => {
    mount();
    expect(screen.getByText(/^No arrow head/)).toBeInTheDocument();
  });

  it("names a library by its folder when no graph is passed", () => {
    render(<SystemPage runView={RUN_VIEW} state={{ ...WHOLE_SYSTEM, part: "web" }} onStateChange={() => {}} />);
    expect(screen.getByText("Ships libs/ui.")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "If it changes" })).toBeNull();
  });
});
