import { describe, expect, it } from "vitest";
import type { ConformanceReport, SystemEdge, SystemGraph, SystemNode } from "@repowise-dev/types";
import { buildDsm } from "../../src/workspace/dsm/dsm";

function node(id: string, repo: string, over: Partial<SystemNode> = {}): SystemNode {
  return {
    id,
    repo,
    service_path: id.includes("::") ? id.split("::")[1]! : null,
    name: id.split("/").pop() ?? id,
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

function graph(nodes: SystemNode[], edges: SystemEdge[]): SystemGraph {
  return { version: 1, generated_at: "2026-06-19T00:00:00Z", nodes, edges, diagnostics: {} as never };
}

function conformanceReport(over: Partial<ConformanceReport> = {}): ConformanceReport {
  const violations = over.violations ?? [];
  const cycles = over.cycles ?? [];
  return {
    version: 1,
    generated_at: "t",
    rules_evaluated: 1,
    violations,
    cycles,
    violation_count: violations.length,
    cycle_count: cycles.length,
    total_cycles: cycles.length,
    violating_repos: [],
    ...over,
  };
}

describe("buildDsm", () => {
  const g = graph(
    [node("api", "api"), node("db", "db"), node("web", "web")],
    [edge("web", "api"), edge("api", "db", { kind: "grpc" })],
  );

  it("places a present, kind-tagged cell for each dependency", () => {
    const dsm = buildDsm(g);
    // axis sorted by repo: api, db, web
    expect(dsm.axis).toEqual(["api", "db", "web"]);
    const cell = (from: string, to: string) =>
      dsm.cells[dsm.axis.indexOf(from)]![dsm.axis.indexOf(to)]!;
    expect(cell("web", "api").present).toBe(true);
    expect(cell("api", "db").present).toBe(true);
    expect(cell("api", "db").kind).toBe("grpc");
    // No reverse dependency.
    expect(cell("db", "api").present).toBe(false);
  });

  it("flags violation and cycle cells from the report", () => {
    const dsm = buildDsm(
      g,
      conformanceReport({
        violations: [
          {
            rule_source: "web",
            rule_target: "api",
            rule_description: "",
            source: "web",
            source_name: "web",
            target: "api",
            target_name: "api",
            edge_id: "web->api",
            edge_kind: "http",
            severity: "violation",
          },
        ],
        cycles: [{ nodes: ["api", "db"], edge_ids: ["api->db"], length: 2 }],
      }),
    );
    const cell = (from: string, to: string) =>
      dsm.cells[dsm.axis.indexOf(from)]![dsm.axis.indexOf(to)]!;
    expect(cell("web", "api").violation).toBe(true);
    expect(cell("api", "db").cycle).toBe(true);
  });

  it("returns an empty matrix for an empty graph", () => {
    expect(buildDsm(null)).toEqual({ axis: [], labels: [], cells: [] });
  });
});
