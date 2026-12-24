import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import type { CrossRepoBlastRadius, ServiceLinksBetween, SystemGraph } from "@repowise-dev/types/workspace";
import { SystemPage, WHOLE_SYSTEM, type SystemPageProps, type SystemPageState } from "../../src/workspace/system-map";
import { makeSyntheticSystemGraph } from "./fixtures/synthetic-system-graph";

const node = (id: string) => ({ id, repo: id, service_path: null, name: id, kind: "service", provider_count: 0, consumer_count: 0 });
const edge = (source: string, target: string, kind = "http", match_type = "exact") => ({
  id: `${source}->${target}:${kind}`, source, target, kind, match_type, confidence: 1, weight: 1, contract_refs: [`${kind}::x`], ref_count: 1,
});
const shop = {
  nodes: ["web", "cart", "orders", "alone"].map(node),
  edges: [edge("web", "cart"), edge("web", "orders", "http", "candidate"), edge("orders", "cart", "event")],
} as unknown as SystemGraph;

const impact = (over: Partial<CrossRepoBlastRadius>) => vi.fn(async () => ({ impacted: [], total_impacted: 0, ...over }) as unknown as CrossRepoBlastRadius);
const evidence = vi.fn(
  async () =>
    ({
      total: 1,
      totals: [{ kind: "http", direction: "a_to_b", count: 1 }],
      links: [
        {
          kind: "http",
          direction: "a_to_b",
          evidence: "contract",
          provider_line: 12,
          consumer_line: 40,
          link: { contract_id: "http::GET::/carts/{param}", contract_type: "http", provider_repo: "cart", provider_file: "cart/api.py", consumer_repo: "web", consumer_file: "web/client.js" },
        },
      ],
    }) as unknown as ServiceLinksBetween,
);

function mount(props: Partial<SystemPageProps> = {}, start: Partial<SystemPageState> = {}) {
  const onStateChange = vi.fn();
  function Host() {
    const [state, setState] = useState<SystemPageState>({ ...WHOLE_SYSTEM, ...start });
    return (
      <SystemPage
        graph={shop}
        state={state}
        onStateChange={(next, navigates) => {
          onStateChange(next, navigates);
          setState(next);
        }}
        loadLinksBetween={evidence}
        loadImpact={impact({ undetermined_targets: ["x"] })}
        {...props}
      />
    );
  }
  render(<Host />);
  return onStateChange;
}
const column = (name: string) => within(screen.getByRole("region", { name }));

describe("system page", () => {
  it("draws the linked parts, says what has no link, and lists every part", () => {
    mount();
    const map = within(screen.getByRole("group", { name: "Map" }));
    expect(map.getAllByRole("button").map((b) => b.getAttribute("aria-label")!.split(",")[0]).sort()).toEqual(["cart", "orders", "web"]);
    expect(screen.getByText("No connection found yet for alone. This is a gap in what was read, not proof that nothing calls it.")).toBeInTheDocument();
    expect(within(screen.getByRole("table")).getAllByRole("rowheader")).toHaveLength(4);
    expect(screen.getByText("Likely, check the evidence")).toBeInTheDocument();
  });

  it("answers for the selected part and opens a link to its file and line", async () => {
    const changed = mount();
    fireEvent.click(within(screen.getByRole("group", { name: "Map" })).getByRole("button", { name: /^cart,/ }));
    expect(changed).toHaveBeenLastCalledWith({ part: "cart", with: null, system: null }, false);
    fireEvent.click(column("Called by").getByRole("button", { name: /web/ }));
    const route = (await screen.findByText("GET /carts/{param}")).closest("li")!;
    expect(route).toHaveTextContent("called from web/web/client.js:40");
    expect(route).toHaveTextContent("served by cart/cart/api.py:12");
    expect(changed).toHaveBeenLastCalledWith({ part: "cart", with: "web", system: null }, false);
    // The publisher, seen from the reader and from itself.
    expect(column("Data and queues").getByText("sends 1 topic")).toBeInTheDocument();
  });

  it("says it cannot tell when no link was found, and never counts zero", async () => {
    mount({}, { part: "alone" });
    expect(await screen.findByText(/^Cannot tell\. No connection was found/)).toBeInTheDocument();
    expect(screen.getByText("No caller found. Callers outside this workspace are not counted.")).toBeInTheDocument();
    expect(screen.queryByText(/Can affect/)).toBeNull();
  });

  it("lists what a change can affect with its distance", async () => {
    mount(
      { loadImpact: impact({ total_impacted: 2, impacted: [{ id: "web", name: "web", distance: 1 }, { id: "orders", name: "orders", distance: 2 }] as never }) },
      { part: "cart" },
    );
    expect(await screen.findByText("Can affect 2 services.")).toBeInTheDocument();
    expect(column("If it changes").getAllByRole("button").map((b) => b.textContent)).toEqual(["webdirectly", "orders2 steps away"]);
  });

  it("clears with Escape, and leaves Escape alone when nothing is open", () => {
    const changed = mount({}, { part: "cart" });
    fireEvent.keyDown(window, { key: "Escape" });
    expect(changed).toHaveBeenLastCalledWith(WHOLE_SYSTEM, false);
    fireEvent.keyDown(window, { key: "Escape" });
    expect(changed).toHaveBeenCalledTimes(1);
  });

  it("says when a linked part is not here any more, and still shows the page", () => {
    mount({}, { part: "retired" });
    expect(screen.getByText("What this link names is not on this map.")).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Map" })).toBeInTheDocument();
  });

  it("lists systems with their neighbours when there is too much to draw", () => {
    const graph = makeSyntheticSystemGraph({ services: 140, edges: 400, groups: 20 });
    const changed = mount({ graph });
    expect(screen.queryByRole("group", { name: "Map" })).toBeNull();
    const systems = screen.getByRole("region", { name: "Systems, most used first" });
    const first = within(systems).getAllByRole("rowheader")[0]!;
    fireEvent.click(within(first).getByRole("button"));
    expect(changed).toHaveBeenLastCalledWith(expect.objectContaining({ part: null, system: expect.any(String) }), true);
    expect(screen.getByRole("heading", { level: 2, name: first.textContent! })).toHaveFocus();
    expect(screen.getByRole("navigation", { name: "Show all" })).toBeInTheDocument();
  });

  it("leads back from a system to the whole drawing, and keeps the focus on the page", () => {
    const graph = { ...shop, nodes: shop.nodes.map((n) => ({ ...n, group: n.id === "alone" ? null : "g" })), groups: [{ id: "g", label: "Shop", member_count: 3 }] } as unknown as SystemGraph;
    const changed = mount({ graph }, { system: "g" });
    fireEvent.click(screen.getByRole("button", { name: "Show all" }));
    expect(changed).toHaveBeenLastCalledWith(WHOLE_SYSTEM, false);
    expect(screen.getByRole("group", { name: "Map" })).toBeInTheDocument();
    expect(document.activeElement).not.toBe(document.body);
  });

  it("shows the opened partner even past the rows a column lists", () => {
    const callers = Array.from({ length: 12 }, (_, i) => `c${String(i).padStart(2, "0")}`);
    const graph = { nodes: ["api", ...callers].map(node), edges: callers.map((c) => edge(c, "api")) } as unknown as SystemGraph;
    mount({ graph }, { part: "api", with: "c11" });
    expect(column("Called by").getByRole("button", { name: /^c11/ })).toHaveAttribute("aria-expanded", "true");
  });

  it("words a topic's evidence as sent and received, not called and served", async () => {
    const row = { kind: "event", direction: "a_to_b", evidence: "contract", link: { contract_id: "topic::paid", contract_type: "topic", provider_repo: "cart", provider_file: "send.py", consumer_repo: "orders", consumer_file: "read.py" } };
    const load = vi.fn(async () => ({ total: 1, totals: [], links: [row] }) as unknown as ServiceLinksBetween);
    mount({ loadLinksBetween: load }, { part: "cart", with: "orders" });
    expect(await screen.findByText(/received in/)).toHaveTextContent("received in orders/read.py");
    expect(screen.getByText(/sent from/)).toHaveTextContent("sent from cart/send.py");
  });

  it("blames the screen, not the parts, when only a phone cannot hold the drawing", () => {
    const width = vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(358);
    mount();
    expect(screen.getByText(/needs a wider screen/)).toBeTruthy();
    expect(screen.queryByText(/Too many services/)).toBeNull();
    width.mockRestore();
  });

  it("names the repositories nothing was found in", () => {
    const reason = { code: "repos_without_contracts", state: "partial", message: "server words", subjects: ["docs"] };
    mount({ evidence: { state: "partial", summary: "server words", reasons: [reason] } as unknown as SystemPageProps["evidence"] });
    expect(screen.getByText("Nothing that calls or is called was found in docs.")).toBeTruthy();
  });

  it("says once that a part is linked only by a package", () => {
    const reason = { code: "services_without_runtime_edge", state: "partial", message: "server words", subjects: ["lib"] };
    mount({
      graph: {
        ...shop,
        nodes: [...shop.nodes, { ...shop.nodes[0], id: "lib", name: "lib", repo: "lib" }],
        edges: [...shop.edges, { ...shop.edges[0], id: "p", source: shop.nodes[0]!.id, target: "lib", kind: "package", match_type: "exact" }],
      } as SystemPageProps["graph"],
      evidence: { state: "partial", summary: "server words", reasons: [reason] } as unknown as SystemPageProps["evidence"],
    });
    expect(screen.getByText(/Linked only as packages: lib/)).toBeTruthy();
    expect(screen.queryByText(/server words/i)).toBeNull();
  });

  it("goes back to the answer when the open part is chosen again, and writes nothing", () => {
    const onStateChange = mount({}, { part: "cart" });
    fireEvent.click(column("All services").getByRole("button", { name: "cart" }));
    expect(onStateChange).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "cart" }));
  });
});
