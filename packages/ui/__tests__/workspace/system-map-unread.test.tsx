import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { ExtractionDiagnostics, RunView, SystemGraph } from "@repowise-dev/types/workspace";
import { SystemPage, WHOLE_SYSTEM } from "../../src/workspace/system-map";
import { filterOptions } from "../../src/workspace/system-map/connections";
import { SYSTEM_PAGE_COPY as copy } from "../../src/workspace/system-map/page-copy";
import { buildView } from "../../src/workspace/system-map/run-view";
import { unreadByRepo } from "../../src/workspace/system-map/unread";
import { RUN_GRAPH, RUN_VIEW } from "./fixtures/run-view";

const service = (id: string) => ({ id, repo: id, service_path: null, name: id, kind: "service", provider_count: 0, consumer_count: 0 });
const graph = {
  nodes: ["web", "api"].map(service),
  edges: [{ id: "e", source: "web", target: "api", kind: "http", match_type: "exact", weight: 1, contract_refs: ["r"], ref_count: 1 }],
} as unknown as SystemGraph;
const diagnostics = {
  repo_breakdown: [{ repo: "web", http_consumers_unresolved: 2, topic_names_unresolved: 0 }],
  unrecognised_message_files: { web: 3, api: 0 },
  unrecognised_call_files: null,
} as unknown as ExtractionDiagnostics;
const show = (part: string | null, d: ExtractionDiagnostics | null) =>
  render(<SystemPage graph={graph} diagnostics={d} state={{ ...WHOLE_SYSTEM, part }} onStateChange={() => {}} />);

describe("what was not read", () => {
  it("is counted by repository, and a missing count is not zero files", () => {
    expect([...unreadByRepo(diagnostics)]).toEqual([["web", [{ what: "messages", count: 3 }, { what: "addresses", count: 2 }]]]);
    expect(unreadByRepo(null).size).toBe(0);
  });

  it("is one line in the panel that opens the list, only for a part of that repository", () => {
    const { unmount } = show("web", diagnostics);
    const line = screen.getByText("Some files in web could not be read");
    expect(line.closest("details")).not.toHaveAttribute("open");
    expect(within(line.closest("details")!).getAllByRole("listitem", { hidden: true }).map((li) => li.textContent)).toEqual([
      "3 files with messages in a form that could not be read.",
      "2 calls to an address that could not be read.",
    ]);
    unmount();
    show("api", diagnostics);
    expect(screen.queryByText(/could not be read/)).toBeNull();
  });

  it("keeps the map from saying that a part beside it has no caller", () => {
    const { unmount } = show(null, diagnostics);
    expect(screen.getByRole("group", { name: "Where the calls found start" })).toBeInTheDocument();
    unmount();
    show(null, null);
    expect(screen.getByRole("group", { name: "No caller found" })).toBeInTheDocument();
  });

  it("is said of every followed request, also when it found some steps", () => {
    show("web", null);
    fireEvent.click(screen.getByRole("button", { name: "Follow a request" }));
    expect(within(screen.getByRole("region", { name: "A request from web" })).getByText(/^Steps may be missing/)).toBeInTheDocument();
    expect(screen.getByText(/^Reaches 1 part\. Steps may be missing/)).toBeInTheDocument();
  });
});

describe("a run view beside the graph", () => {
  const edge = (source: string, target: string, kind: string) => ({ id: `${source}-${target}`, source, target, kind, match_type: "exact", weight: 2, contract_refs: null, ref_count: 0 });
  const services = { ...RUN_GRAPH, edges: [edge("shop::src/web", "shop::src/orders", "package"), edge("shop::src/web", "shop::libs/ui", "package")] } as unknown as SystemGraph;

  it("takes package links from the graph, between the programs that run its services", () => {
    const view = buildView(services, RUN_VIEW);
    expect(view.others.map((l) => [l.user, l.provider, l.role])).toEqual([["web", "orders", "packages"]]);
    expect(filterOptions(view, copy).roles.map((r) => r.role)).toContain("packages");
  });

  it("offers no filter for a kind of link it does not have", () => {
    expect(filterOptions(buildView(RUN_GRAPH, RUN_VIEW), copy).roles.map((r) => r.role)).toEqual(["calls", "messages", "data"]);
  });

  it("shows the kind the server found, and keeps the role a unit has when running", () => {
    const kinds: Record<string, string> = { cache: "cache", web: "frontend", audit: "queue" };
    const nodes = RUN_VIEW.nodes.map((n) => (kinds[n.id] ? { ...n, part_kind: kinds[n.id] } : n));
    const run = { ...RUN_VIEW, nodes } as RunView;
    const view = buildView(RUN_GRAPH, run);
    expect(["cache", "web", "audit", "orders"].map((id) => copy.kind(view.byId.get(id)!.kind))).toEqual(["Cache", "Web app", "Queue or topic", "Service"]);
    render(<SystemPage graph={RUN_GRAPH} runView={run} state={{ ...WHOLE_SYSTEM, part: "audit" }} onStateChange={() => {}} />);
    expect(screen.getByText("No reader found.")).toBeInTheDocument();
  });
});
