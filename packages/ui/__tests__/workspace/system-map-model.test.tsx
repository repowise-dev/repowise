import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import type { GraphEvidence, SystemEdge, SystemGraph, SystemNode } from "@repowise-dev/types/workspace";
import { edgeFamilyOf, linkWeight } from "../../src/workspace/system-map/edge-families";
import { edgeKindStyle } from "../../src/workspace/system-map/edge-kinds";
import { nodeKindLabel } from "../../src/workspace/system-map/node-kinds";
import { SystemMapEvidenceNotice } from "../../src/workspace/system-map/system-map-evidence-notice";
import { serviceDiagnostics, serviceResolver } from "../../src/workspace/system-map/system-map-model";

function node(id: string, repo: string, service_path: string | null = null): SystemNode {
  return {
    id,
    repo,
    service_path,
    name: service_path ? service_path.split("/").pop()! : repo,
    kind: "service",
    provider_count: 0,
    consumer_count: 0,
    contract_types: [],
    is_orphan_provider: false,
    is_orphan_consumer: false,
    is_isolated: false,
  };
}

function edge(source: string, target: string, over: Partial<SystemEdge> = {}): SystemEdge {
  return {
    id: `${source}->${target}:http`,
    source,
    target,
    kind: "http",
    match_type: "exact",
    confidence: 0.85,
    weight: 1,
    structural: true,
    contract_refs: [],
    ...over,
  };
}

const graph: SystemGraph = {
  version: 1,
  generated_at: "t",
  nodes: [node("api", "api"), node("mono", "mono"), node("mono::packages/web", "mono", "packages/web")],
  edges: [edge("mono::packages/web", "api")],
  diagnostics: {
    total_providers: 0,
    total_consumers: 0,
    total_links: 0,
    weak_link_count: 0,
    repo_breakdown: [],
    unmatched_consumers: [
      { repo: "mono", file_path: "packages/web/a.ts", contract_id: "http::GET::/x", contract_type: "http", reason: "no_provider" },
      { repo: "mono", file_path: "scripts/b.ts", contract_id: "http::GET::/y", contract_type: "http", reason: "external_host" },
    ],
    unmatched_by_reason: {},
    orphan_providers: [{ repo: "api", file_path: "routes.py", contract_id: "http::GET::/z", contract_type: "http" }],
    providers_by_layer: {},
    consumers_by_layer: {},
    http_consumers_unresolved: 0,
    http_consumer_coverage: null,
  },
};

describe("system map model", () => {
  it("puts a file in its deepest service, else the repo root", () => {
    const resolve = serviceResolver(graph);
    expect(resolve("mono", "packages/web/src/x.ts")).toBe("mono::packages/web");
    expect(resolve("mono", "packages/website/x.ts")).toBe("mono");
  });

  it("attributes unmatched consumers to the owning service", () => {
    expect(serviceDiagnostics(graph.diagnostics, "mono::packages/web", serviceResolver(graph))).toEqual({
      unmatched: 1,
      unmatchedByReason: { no_provider: 1 },
    });
  });
});

describe("kind registries", () => {
  it("puts every kind in a family, and an unknown one under History, as core does", () => {
    const family = (kind: string) => edgeFamilyOf({ kind });
    expect(["http", "grpc", "socket", "event"].map(family)).toEqual(["runtime", "runtime", "runtime", "runtime"]);
    expect(["db", "package", "co_change", "graphql"].map(family)).toEqual(["data", "build", "history", "history"]);
    expect(edgeFamilyOf({ kind: "graphql", family: "runtime" })).toBe("runtime");
    expect(linkWeight({ weight: 0 })).toBe(1);
  });

  it("names a kind it knows and falls back for one it does not", () => {
    expect([edgeKindStyle("grpc").label, edgeKindStyle("quantum").label]).toEqual(["gRPC", "Link"]);
    expect([nodeKindLabel("frontend"), nodeKindLabel("quantum")]).toEqual(["Frontend", "Service"]);
  });
});

describe("SystemMapEvidenceNotice", () => {
  const evidence = (state: GraphEvidence["state"], summary: string): GraphEvidence => ({
    state,
    determined: state !== "insufficient",
    summary,
    reasons: [],
    services: 3,
    runtime_edges: 0,
    build_edges: 2,
    providers: 4,
    consumers: 1,
  });

  it("renders nothing when the evidence is measured or absent", () => {
    const { container, rerender } = render(<SystemMapEvidenceNotice evidence={evidence("measured", "")} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<SystemMapEvidenceNotice evidence={null} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("names the state and the reason as one sentence", () => {
    const { rerender } = render(
      <SystemMapEvidenceNotice evidence={evidence("partial", "every detected dependency is a build reference")} />,
    );
    expect(screen.getByRole("status")).toHaveTextContent("Partial evidence");
    expect(screen.getByText("Every detected dependency is a build reference.")).toBeInTheDocument();
    rerender(
      <SystemMapEvidenceNotice
        evidence={evidence("insufficient", "no service carries a contract")}
        insufficientLabel="Unknown here"
      />,
    );
    expect(screen.getByRole("status")).toHaveTextContent("Unknown here");
  });
});
