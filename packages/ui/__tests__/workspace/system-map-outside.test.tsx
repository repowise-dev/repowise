import { useState } from "react";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { RunView, SystemGraph } from "@repowise-dev/types/workspace";
import { SystemPage, WHOLE_SYSTEM, type SystemPageState } from "../../src/workspace/system-map";
import { countView, isDrawable, startingFilter } from "../../src/workspace/system-map/connections";
import { drawSystem } from "../../src/workspace/system-map/draw-map";
import { companyOf } from "../../src/workspace/system-map/outside";
import { SYSTEM_PAGE_COPY as copy } from "../../src/workspace/system-map/page-copy";
import { buildView } from "../../src/workspace/system-map/run-view";
import { answersFor } from "../../src/workspace/system-map/system-view";
import { estimateText } from "../../src/workspace/system-map/text-fit";

const service = (id: string) => ({ id, repo: id, service_path: null, name: id, kind: "service", provider_count: 0, consumer_count: 0 });
const graph = {
  nodes: ["web", "api", "idle"].map(service),
  edges: [{ id: "e", source: "web", target: "api", kind: "http", match_type: "exact", weight: 1, contract_refs: ["r"], ref_count: 1 }],
} as unknown as SystemGraph;

/** A run view in which `api` calls each host, the first ones most. */
function runWith(hosts: string[]): RunView {
  const unit = (id: string) => ({ id: `run:${id}`, kind: "app", name: id, repo: id, repos: [id], service_id: id, path: "", basis: "runnable_code", detail: {}, libraries: [], evidence: [], evidence_total: 0 });
  const outside = (host: string) => ({ ...unit(host), id: `out:${host}`, kind: "outside", repo: null, repos: ["api"], service_id: null, path: null, basis: "config", detail: { host } });
  const evidence = (host: string) => [10, 20].map((line) => ({ repo: "api", file: "src/client.ts", line, says: `calls ${host}/v1/things` }));
  return {
    services_first: { show: false, why: "", running: 0, connections: 0 },
    nodes: [unit("web"), unit("api"), ...hosts.map(outside)],
    edges: hosts.map((host, i) => ({
      ...{ id: `x${i}`, source: "run:api", target: `out:${host}`, kind: "calls", protocol: "http", level: "unmeasured", basis: "contract" },
      ...{ count: hosts.length - i, whole_services: false, repos: ["api"], evidence: evidence(host), evidence_total: 2 },
    })),
    notes: [],
  } as unknown as RunView;
}
const many = (n: number) => Array.from({ length: n }, (_, i) => `api.vendor-${String(i).padStart(3, "0")}.example`);
const draw = (hosts: string[], opened: string[] = [], room = 700) => {
  const view = buildView(graph, null, runWith(hosts));
  return drawSystem(view, { filter: startingFilter(view), room, measure: estimateText, copy, opened: new Set(opened) });
};

describe("the company of an outside host", () => {
  it.each([
    ["api.acme.com", "acme.com"],
    ["auth.acme.com", "acme.com"],
    ["acme.com", "acme.com"],
    ["www.acme.co.uk", "acme.co.uk"],
    // Different services, or different owners, on one domain.
    ["storage.googleapis.com", "storage.googleapis.com"],
    ["oauth2.googleapis.com", "oauth2.googleapis.com"],
    ["s3.amazonaws.com", "s3.amazonaws.com"],
    ["acme.github.io", "acme.github.io"],
    ["api.vercel.app", "api.vercel.app"],
    // Not sure: a customer's name, an address.
    ["acme.helpdesk.example", "acme.helpdesk.example"],
    ["10.0.0.1", "10.0.0.1"],
    ["localhost", "localhost"],
  ])("%s is listed under %s", (host, company) => expect(companyOf(host)).toBe(company));
});

describe("outside systems on the map", () => {
  it("joins the hosts of one company, with their calls and evidence", () => {
    const view = buildView(graph, null, runWith(["api.acme.com", "auth.acme.com", "slack.example"]));
    const { outside, calls } = answersFor(view, "api");
    expect(calls).toEqual([]);
    expect(outside.map((r) => r.partner)).toEqual(["outside:acme.com", "out:slack.example"]);
    expect(outside[0]!.link.facts).toMatchObject([{ count: 5, evidence: { total: 4 } }]);
    expect(view.byId.get("outside:acme.com")!.run!.hosts.map((h) => h.name)).toEqual(["api.acme.com", "auth.acme.com"]);
  });

  it("is the same whether the page shows the graph or what runs", () => {
    const run = runWith(["api.acme.com", "auth.acme.com"]);
    for (const view of [buildView(graph, null, run), buildView(graph, run)]) {
      expect(view.parts.filter((p) => p.kind === "outside").map((p) => p.name)).toEqual(["acme.com"]);
    }
  });

  it("has no row when none was found", () => {
    expect(draw([]).bands.some((b) => b.key === "outside")).toBe(false);
  });

  it.each([1, 22, 140])("folds %i into one short row of names, and opens them all as boxes", (n) => {
    const folded = draw(many(n));
    const band = folded.bands.find((b) => b.key === "outside")!;
    expect(band.parts).toEqual([]);
    expect(band.row!.lines.length).toBeLessThanOrEqual(2);
    const named = band.row!.lines.flat();
    expect(named[0]!.text).toContain("vendor-000");
    expect(band.row!.more).toBe(n > named.length ? `and ${n - named.length} more` : null);
    expect(folded.layout.width).toBeLessThanOrEqual(700);
    // One line waits for the part that calls them.
    expect([...folded.lines.values()].filter((l) => l.quiet).map((l) => [l.from, l.links.length])).toEqual([["api", n]]);
    const open = draw(many(n), ["outside"]);
    expect(open.bands.find((b) => b.key === "outside")!.parts).toHaveLength(n);
    expect(isDrawable(buildView(graph, null, runWith(many(n))))).toBe(true);
  });

  it("does not count them as parts here, nor call a part that uses them unconnected", () => {
    const view = buildView({ ...graph, edges: [] }, null, runWith(["slack.example"]));
    expect(countView(view)).toEqual({ parts: 3, repos: 3, connections: 0 });
    const { bands } = drawSystem(view, { filter: startingFilter(view), room: 700, measure: estimateText, copy });
    expect(bands.find((b) => b.title?.startsWith("No connection"))!.parts.map((p) => p.part.id)).toEqual(["idle", "web"]);
  });
});

function Page({ hosts, start = {} }: { hosts: string[]; start?: Partial<SystemPageState> }) {
  const [state, setState] = useState<SystemPageState>({ ...WHOLE_SYSTEM, ...start });
  const [run] = useState(() => runWith(hosts));
  return <SystemPage graph={graph} outsideFrom={run} state={state} onStateChange={setState} />;
}

describe("the row of outside systems on the page", () => {
  const map = () => within(screen.getByRole("group", { name: "Map" }));

  it("opens and closes with one button, and says what is found, not that it is all", () => {
    render(<Page hosts={[...many(60), "slack.example"]} />);
    const band = within(map().getByRole("group", { name: "Outside this workspace, found in code: 61" }));
    expect(screen.getByText(/can be missing\.$/)).toBeInTheDocument();
    const toggle = band.getByRole("button");
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(band.getByRole("button", { name: /^slack\.example,/ })).toBeInTheDocument();
    fireEvent.click(toggle);
    expect(band.getAllByRole("button")).toHaveLength(1);
  });

  it("offers nothing to open when every name is there", () => {
    render(<Page hosts={["slack.example"]} />);
    const band = within(map().getByRole("group", { name: "Outside this workspace, found in code: 1" }));
    expect(band.getByText("slack.example")).toBeInTheDocument();
    expect(band.queryByRole("button")).toBeNull();
  });

  it("lights the systems of the chosen part, and lists them with every calling line and the real hosts", () => {
    render(<Page hosts={["api.acme.com", "auth.acme.com", "slack.example"]} start={{ part: "api" }} />);
    expect(document.querySelectorAll("[data-outside] [data-lit]")).toHaveLength(2);
    const list = within(screen.getByRole("region", { name: "Outside systems, found in code" }));
    const row = list.getByRole("button", { name: /^acme\.com/ });
    expect(row).toHaveTextContent("api.acme.com, auth.acme.com");
    expect(row).toHaveTextContent("5 calls");
    fireEvent.click(row);
    expect(list.getByText("api.acme.com/v1/things")).toBeInTheDocument();
    expect(list.getAllByTitle(/^called from api\/src\/client\.ts:(10|20)$/)).toHaveLength(4);
  });

  it("opens the row for a chosen outside system, also from a link to one of its hosts", () => {
    render(<Page hosts={["api.acme.com", "auth.acme.com"]} start={{ part: "out:auth.acme.com" }} />);
    expect(map().getByRole("button", { name: /^acme\.com,/ })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("heading", { level: 2, name: "acme.com" })).toBeInTheDocument();
  });

  it("are named by the parts that call them in the table, with no row of their own", () => {
    render(<SystemPage graph={graph} outsideFrom={runWith(["pay.example"])} state={WHOLE_SYSTEM} onStateChange={() => {}} />);
    const table = within(screen.getByRole("table"));
    expect(table.getByText("pay.example")).toBeInTheDocument();
    expect(table.queryByRole("button", { name: "pay.example" })).toBeNull();
  });
});
