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
  it("draws every part, says what has no link, and lists them all", () => {
    mount();
    const map = within(screen.getByRole("group", { name: "Map" }));
    expect(map.getAllByRole("button").map((b) => b.getAttribute("aria-label")!.split(",")[0]).sort()).toEqual(["alone", "cart", "orders", "web"]);
    expect(map.getByRole("group", { name: "No connection found yet: 1" })).toContainElement(map.getByRole("button", { name: /^alone,/ }));
    expect(screen.getByText("No connection found yet for alone.")).toBeInTheDocument();
    expect(within(screen.getByRole("table")).getAllByRole("rowheader")).toHaveLength(3);
    fireEvent.click(screen.getByRole("button", { name: "Show 1 without a connection" }));
    expect(within(screen.getByRole("table")).getAllByRole("rowheader")).toHaveLength(4);
    // The names wait behind the count.
    expect(screen.getByText("1 part without a connection.")).toBeInTheDocument();
    expect(screen.getByText("No connection found yet for alone.").closest("details")).not.toHaveAttribute("open");
    expect(screen.getByText("Likely, check the evidence")).toBeInTheDocument();
  });

  it("answers for the selected part and opens a link to its file and line", async () => {
    const changed = mount();
    fireEvent.click(within(screen.getByRole("group", { name: "Map" })).getByRole("button", { name: /^cart,/ }));
    expect(changed).toHaveBeenLastCalledWith({ part: "cart", with: null, system: null }, false);
    fireEvent.click(column("Called by").getByRole("button", { name: /web/ }));
    const route = (await screen.findByText("/carts/{…}")).closest("li")!;
    // One row: the calling line, then the serving one.
    expect([...route.querySelectorAll("[title]")].map((e) => e.getAttribute("title"))).toEqual(["called from web/web/client.js:40", "served by cart/cart/api.py:12"]);
    expect(changed).toHaveBeenLastCalledWith({ part: "cart", with: "web", system: null }, false);
    // The publisher, seen from the reader and from itself.
    expect(column("Data and queues").getByText("sends 1 topic")).toBeInTheDocument();
  });

  it("says it cannot tell when no link was found, and never counts zero", async () => {
    mount({}, { part: "alone" });
    fireEvent.click(screen.getByRole("button", { name: "What if this changes?" }));
    expect((await screen.findAllByText(/^Cannot tell\. No connection was found/)).length).toBeGreaterThan(0);
    expect(screen.getByText("No caller found. Callers outside this workspace are not counted.")).toBeInTheDocument();
    expect(screen.queryByText(/Can affect/)).toBeNull();
  });

  it("lists what a change can affect with its distance", async () => {
    mount(
      { loadImpact: impact({ total_impacted: 2, impacted: [{ id: "web", name: "web", distance: 1 }, { id: "orders", name: "orders", distance: 2 }] as never }) },
      { part: "cart" },
    );
    fireEvent.click(screen.getByRole("button", { name: "What if this changes?" }));
    expect(await column("If it changes").findByText(/^Can affect 2 parts\./)).toBeInTheDocument();
    expect(column("If it changes").getAllByRole("button").map((b) => b.textContent)).toEqual(["ordersdirectly", "webdirectly"]);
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

  it("opens a repository's first part when the link names a repository that is no part itself", () => {
    const inShop = (id: string) => ({ ...node(`shop::${id}`), repo: "shop", service_path: id, name: id });
    mount({ graph: { ...shop, nodes: [...shop.nodes, inShop("api"), inShop("jobs")], edges: [...shop.edges, edge("shop::api", "cart")] } as SystemGraph }, { part: "shop" });
    expect(screen.getByRole("heading", { name: "api" })).toBeInTheDocument();
    expect(screen.queryByText("What this link names is not on this map.")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(screen.getByRole("button", { name: /^api,/ })).toHaveFocus();
  });

  it("keeps what was hidden before a trace when a filter changes during it", () => {
    mount({ graph: { ...shop, edges: [...shop.edges, edge("alone", "cart", "package")] } as SystemGraph }, { part: "web" });
    const filter = (name: RegExp) => screen.getByRole("button", { name });
    fireEvent.click(filter(/^Messages/));
    fireEvent.click(filter(/^What if this changes/));
    expect(filter(/^Messages/)).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(filter(/^Packages/));
    expect(filter(/^Packages/)).toHaveAttribute("aria-pressed", "true");
    expect(filter(/^Messages/)).toHaveAttribute("aria-pressed", "false");
  });

  it("draws names in rows when there are too many for boxes, with the systems under them", () => {
    const graph = makeSyntheticSystemGraph({ services: 140, edges: 400, groups: 20 });
    const changed = mount({ graph });
    expect(within(screen.getByRole("group", { name: "Map" })).getAllByRole("button").filter((b) => b.dataset.part).length).toBeGreaterThan(50);
    expect(screen.getByText("A bigger dot is used by more")).toBeInTheDocument();
    // The map stays, so a chosen part is no step in the browser's history.
    fireEvent.click(within(screen.getByRole("group", { name: "Map" })).getAllByRole("button").find((b) => b.dataset.part)!);
    expect(changed).toHaveBeenLastCalledWith(expect.objectContaining({ part: expect.any(String) }), false);
    fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });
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
    expect(await screen.findByTitle("received in orders/read.py")).toBeInTheDocument();
    expect(screen.getByTitle("sent from cart/send.py")).toBeInTheDocument();
  });

  it("draws on a phone too, with the answers under the map", () => {
    const width = vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(358);
    mount({}, { part: "cart" });
    expect(screen.getByRole("group", { name: "Map" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 2, name: "cart" })).toBeInTheDocument();
    width.mockRestore();
  });

  it("walks a change step by step, and Escape ends the walk before it clears the part", () => {
    const changed = mount({ loadImpact: undefined }, { part: "cart" });
    fireEvent.click(screen.getByRole("button", { name: "What if this changes?" }));
    const bar = within(screen.getByRole("region", { name: "If cart changes" }));
    expect(bar.getByText("Step 1 of 1: orders, web")).toBeInTheDocument();
    fireEvent.click(bar.getByRole("button", { name: "Back" }));
    expect(bar.getByText("It starts here.")).toBeInTheDocument();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("region", { name: "If cart changes" })).toBeNull();
    expect(changed).not.toHaveBeenCalled();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(changed).toHaveBeenLastCalledWith(WHOLE_SYSTEM, false);
  });

  it("does not take up a walk again when its part is opened once more", () => {
    mount({}, { part: "web" });
    fireEvent.click(screen.getByRole("button", { name: "Follow a request" }));
    const map = within(screen.getByRole("group", { name: "Map" }));
    expect(map.getByRole("button", { name: /^cart, Service, step 1$/ })).toBeInTheDocument();
    fireEvent.click(map.getByRole("button", { name: /^cart,/ }));
    fireEvent.click(map.getByRole("button", { name: /^web,/ }));
    expect(screen.getByRole("heading", { level: 2, name: "web" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "What a request reaches" })).toBeNull();
  });

  it("chooses nothing with the click that ends a drag", () => {
    const changed = mount();
    const map = screen.getByRole("group", { name: "Map" });
    const box = within(map).getByRole("button", { name: /^cart,/ });
    // jsdom has no PointerEvent with a place on the page.
    const pointer = (type: string, clientX: number) => fireEvent(box, new MouseEvent(type, { bubbles: true, button: 0, buttons: 1, clientX, clientY: 10 }));
    pointer("pointerdown", 10);
    pointer("pointermove", 60);
    fireEvent.click(box, { detail: 1 });
    expect(changed).not.toHaveBeenCalled();
    fireEvent.click(box);
    expect(changed).toHaveBeenCalledTimes(1);
  });

  it("follows a request to what it reaches, and says when it goes nowhere", () => {
    mount({}, { part: "web" });
    fireEvent.click(screen.getByRole("button", { name: "Follow a request" }));
    expect(column("What a request reaches").getByText(/^Reaches 2 parts\./)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(within(screen.getByRole("group", { name: "Map" })).getByRole("button", { name: /^web,/ })).toHaveFocus();
    expect(screen.queryByRole("region", { name: "What a request reaches" })).toBeNull();
  });

  it("filters kinds and links, and never calls a hidden link no connection", () => {
    mount();
    const links = within(screen.getByRole("group", { name: "Links" }));
    fireEvent.click(links.getByRole("button", { name: /^Calls/ }));
    fireEvent.click(links.getByRole("button", { name: /^Messages/ }));
    const map = within(screen.getByRole("group", { name: "Map" }));
    expect(map.getByRole("group", { name: "Only linked by calls, messages: 3" })).toBeInTheDocument();
    expect(map.getByRole("group", { name: "No connection found yet: 1" })).toBeInTheDocument();
    fireEvent.click(within(screen.getByRole("group", { name: "Show" })).getByRole("button", { name: /^Service/ }));
    expect(screen.getByText(/^Every part is hidden/)).toBeInTheDocument();
  });

  it("links a part and its files to the pages of its repository", async () => {
    mount({ repoHref: (r) => `/r/${r}`, partHref: (r) => `/r/${r}/code`, fileHref: (r, f) => (r === "web" ? `/r/${r}/f/${f}` : null) }, { part: "cart", with: "web" });
    expect(screen.getByRole("link", { name: "Open repository" })).toHaveAttribute("href", "/r/cart");
    expect(screen.getByRole("link", { name: "Open in Architecture" })).toHaveAttribute("href", "/r/cart/code");
    expect(await screen.findByRole("link", { name: "called from web/web/client.js:40" })).toHaveAttribute("href", "/r/web/f/web/client.js");
    expect(screen.queryByRole("link", { name: /cart\/api\.py/ })).toBeNull();
  });

  it("names the repositories nothing was found in", () => {
    const reason = { code: "repos_without_contracts", state: "partial", message: "server words", subjects: ["docs"] };
    mount({ evidence: { state: "partial", summary: "server words", reasons: [reason] } as unknown as SystemPageProps["evidence"] });
    expect(screen.getByText("Partial evidence: nothing that calls or is called was found in docs.")).toBeTruthy();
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
