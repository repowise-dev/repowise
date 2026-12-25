import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { PackageDeclaration, SystemGraph } from "@repowise-dev/types/workspace";
import { SystemPage, WHOLE_SYSTEM } from "../../src/workspace/system-map";
import { connectionCounts, connectionsOf, filterOptions, startingFilter } from "../../src/workspace/system-map/connections";
import { SYSTEM_PAGE_COPY as copy } from "../../src/workspace/system-map/page-copy";
import { buildView } from "../../src/workspace/system-map/run-view";
import { traceFrom } from "../../src/workspace/system-map/trace";
import { RUN_GRAPH, RUN_VIEW } from "./fixtures/run-view";

const node = (path: string) => ({ id: `mono::${path}`, repo: "mono", service_path: path, name: path.split("/").at(-1), kind: "service", provider_count: 0, consumer_count: 0 });
const declares = (from: string, to: string, onMap = true, repo = "mono"): PackageDeclaration => ({
  repo, source: `${repo}::${from}`, source_service: `${repo}::${from}`, source_package: from.split("/").at(-1)!, source_folder: from,
  target: onMap ? `${repo}::${to}` : null, target_service: `${repo}::${to}`, target_package: to.split("/").at(-1)!, target_folder: to, manifest: `${from}/package.json`,
});
const graph = (declared_packages?: PackageDeclaration[]) =>
  ({
    nodes: ["apps/ws", "apps/api", "packages/shared"].map(node),
    edges: [{ id: "e", source: "mono::apps/ws", target: "mono::apps/api", kind: "http", match_type: "exact", weight: 1, contract_refs: ["r"], ref_count: 1 }],
    ...(declared_packages ? { declared_packages } : {}),
  }) as unknown as SystemGraph;
const rows = [declares("apps/ws", "packages/shared"), declares("apps/ws", "libs/tiny", false)];
const show = (g: SystemGraph, part: string) => render(<SystemPage graph={g} state={{ ...WHOLE_SYSTEM, part }} onStateChange={() => {}} />);

describe("packages a manifest declares", () => {
  it("are package links that start hidden, and that a change does not follow", () => {
    const view = buildView(graph(rows));
    expect(connectionsOf(view.others).map((l) => [l.role, l.from, l.to])).toEqual([["packages", "mono::apps/ws", "mono::packages/shared"]]);
    expect(startingFilter(view).roles.has("packages")).toBe(false);
    expect(filterOptions(view, copy).roles).toContainEqual({ role: "packages", count: 1 });
    expect(traceFrom(view, "mono::packages/shared", "change").steps).toEqual([["mono::packages/shared"]]);
  });

  it("count once when the import was found too", () => {
    const imported = { id: "p", source: "mono::apps/ws", target: "mono::packages/shared", kind: "package", match_type: "exact", weight: 1, contract_refs: [], ref_count: 1 };
    const both = graph(rows);
    const view = buildView({ ...both, edges: [...both.edges, imported] } as unknown as SystemGraph);
    expect(connectionsOf(view.others).map(connectionCounts)).toEqual([{ there: 1, back: 0 }]);
  });

  it("are listed in the panel, those that are no part here by name only, with the manifest the part is built from", () => {
    const { unmount } = show(graph(rows), "mono::apps/ws");
    const list = within(screen.getByRole("region", { name: "Packages it declares" }));
    expect(list.getAllByRole("listitem").map((li) => li.textContent)).toEqual(["sharedpackages/shared", "tinylibs/tiny"]);
    expect(list.getAllByRole("button")).toHaveLength(1);
    expect(screen.getByText(/^Built from/)).toHaveTextContent("apps/ws/package.json");
    unmount();
    show(graph(rows), "mono::packages/shared");
    expect(within(screen.getByRole("region", { name: "Declared by" })).getByRole("button", { name: /^ws/ })).toBeInTheDocument();
    expect(screen.queryByText(/^Built from/)).toBeNull();
  });

  it.each([undefined, []])("are not mentioned when the server sends %j", (list) => {
    show(graph(list), "mono::apps/ws");
    expect(screen.queryByText(/declare/i)).toBeNull();
    expect(screen.queryByText(/^Built from/)).toBeNull();
  });

  it("fold after a few in a long list", () => {
    show(graph(Array.from({ length: 300 }, (_, i) => declares("apps/ws", `libs/l${i}`, false))), "mono::apps/ws");
    const list = within(screen.getByRole("region", { name: "Packages it declares" }));
    expect(list.getAllByRole("listitem")).toHaveLength(10);
    fireEvent.click(list.getByRole("button", { name: "Show 290 more" }));
    expect(list.getAllByRole("listitem")).toHaveLength(300);
  });

  it("find their parts by service in a run view", () => {
    const view = buildView({ ...RUN_GRAPH, declared_packages: [declares("src/web", "src/orders", false, "shop"), declares("src/web", "libs/ui", false, "shop")] } as SystemGraph, RUN_VIEW);
    expect(view.others.map((l) => [l.user, l.provider])).toEqual([["web", "orders"]]);
    expect(view.declared.get("web")!.declares.map((d) => [d.name, d.part])).toEqual([["orders", "orders"], ["ui", null]]);
  });
});
