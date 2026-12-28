import { describe, it, expect, vi, beforeEach } from "vitest";
import { renderHook, waitFor } from "@testing-library/react";

// Regression guard for `Sigma: edge "<id>" can't be repaint`.
//
// Sigma 3.0 answers a graphology batch update whose hints name no layout
// field with a partial repaint that skips indexation. A full refresh
// scheduled for the next frame (setSetting, refresh({ schedule: true }), a
// window resize) empties the edge index until that frame runs, and a node
// added since the last frame is not indexed yet, so a batch update in between
// throws from a React effect and takes the view down. The fake mirrors
// Sigma 3.0.3's graph listeners and index lifetimes.

let lastSigmaInstance: FakeSigma | null = null;

type Hints = { hints?: { attributes?: string[] } };
const NODE_LAYOUT_FIELDS = ["x", "y", "zIndex", "type"];
const EDGE_LAYOUT_FIELDS = ["zIndex", "type"];

class FakeSigma {
  graph: {
    on: (event: string, fn: (e: Hints & { key?: string }) => void) => void;
    edges: () => string[];
    nodes: () => string[];
  };
  /** Edge program index emptied by a full refresh, rebuilt on the next frame. */
  edgeIndexStale = false;
  /** Nodes added since the last frame: not in the program index yet. */
  unindexedNodes = new Set<string>();

  constructor(graph: FakeSigma["graph"]) {
    this.graph = graph;
    lastSigmaInstance = this;
    graph.on("nodeAdded", ({ key }) => {
      if (key !== undefined) this.unindexedNodes.add(key);
    });
    graph.on("eachEdgeAttributesUpdated", ({ hints }) => {
      const fields = hints?.attributes;
      const reindex = !!fields && fields.some((f) => EDGE_LAYOUT_FIELDS.includes(f));
      const [edge] = graph.edges();
      if (!reindex && this.edgeIndexStale && edge !== undefined) {
        throw new Error(`Sigma: edge "${edge}" can't be repaint`);
      }
    });
    graph.on("eachNodeAttributesUpdated", ({ hints }) => {
      const fields = hints?.attributes;
      const reindex = !fields || fields.some((f) => NODE_LAYOUT_FIELDS.includes(f));
      const [node] = [...this.unindexedNodes];
      if (!reindex && node !== undefined) {
        throw new Error(`Sigma: node "${node}" can't be repaint`);
      }
    });
  }
  /** The frame a scheduled refresh waits for: process() re-indexes it all. */
  runFrame() {
    this.edgeIndexStale = false;
    this.unindexedNodes.clear();
  }
  getCamera() {
    return {
      animate: vi.fn(),
      animatedReset: vi.fn(),
      animatedZoom: vi.fn(),
      animatedUnzoom: vi.fn(),
      setState: vi.fn(),
      on: vi.fn(),
    };
  }
  createCanvas() {
    return document.createElement("canvas");
  }
  killLayer() {}
  getDimensions() {
    return { width: 800, height: 600 };
  }
  once() {}
  getNodeDisplayData() {
    return undefined;
  }
  getGraph() {
    return this.graph;
  }
  setGraph() {}
  // Sigma 3.0: every setSetting schedules a full refresh.
  setSetting() {
    this.edgeIndexStale = true;
  }
  scheduleRefresh() {
    this.edgeIndexStale = true;
  }
  refresh(opts?: { partialGraph?: unknown; schedule?: boolean }) {
    if (opts?.partialGraph) return;
    if (opts?.schedule) this.edgeIndexStale = true;
    else this.runFrame();
  }
  on() {}
  off() {}
  kill() {}
}

vi.mock("sigma", () => ({ default: FakeSigma }));
vi.mock("@sigma/edge-curve", () => ({
  default: class {},
  EdgeCurvedArrowProgram: class {},
}));
vi.mock("sigma/rendering", () => ({
  EdgeLineProgram: class {},
  EdgeArrowProgram: class {},
  drawDiscNodeLabel: () => {},
}));

import Graph from "graphology";
import { useSigmaRenderer } from "../../src/graph/sigma/use-sigma";
import type { UseSigmaOptions } from "../../src/graph/sigma/use-sigma";
import type { SigmaNodeAttributes, SigmaEdgeAttributes } from "../../src/graph/sigma/types";

function fileNode(x: number): SigmaNodeAttributes {
  return {
    x,
    y: 0,
    size: 4,
    color: "#fff",
    label: `f${x}`,
    nodeType: "file",
    fullPath: `f${x}.ts`,
    language: "typescript",
    communityId: 1,
    pagerank: 0,
    betweenness: 0,
    isTest: false,
    isEntryPoint: false,
    hasDoc: false,
    symbolCount: 0,
  } as SigmaNodeAttributes;
}

function makeGraph() {
  const g = new Graph<SigmaNodeAttributes, SigmaEdgeAttributes>();
  g.addNode("a", fileNode(0));
  g.addNode("b", fileNode(10));
  g.addEdgeWithKey("a->b", "a", "b", {
    size: 1,
    color: "#000",
    edgeKind: "internal",
  } as SigmaEdgeAttributes);
  return g;
}

// Stable across renders: a new container would remount Sigma, and new sets
// would rerun the selection effect, whose synchronous refresh flushes the
// pending one and hides the race.
const container = document.createElement("div");
const noNodes = new Set<string>();
const noSignals = new Set();

function baseOptions(graph: Graph<SigmaNodeAttributes, SigmaEdgeAttributes>) {
  return {
    container,
    graph,
    selectedNodeId: null,
    highlightedPath: noNodes,
    highlightedEdges: noNodes,
    searchDimmedNodes: null,
    communityDimmedNodes: null,
    colorMode: "community",
    activeSignals: noSignals,
    graphTheme: "dark",
  } as unknown as UseSigmaOptions;
}

async function mountWithPendingFullRefresh() {
  const graph = makeGraph();
  const hook = renderHook((props: UseSigmaOptions) => useSigmaRenderer(props), {
    initialProps: baseOptions(graph),
  });
  await waitFor(() => expect(lastSigmaInstance).not.toBeNull());
  // The label-settings effect runs once Sigma is ready and calls setSetting,
  // which schedules a full refresh for the next frame.
  await waitFor(() => expect(lastSigmaInstance!.edgeIndexStale).toBe(true));
  return { graph, hook, sigma: lastSigmaInstance! };
}

describe("useSigmaRenderer batch updates while a refresh is pending", () => {
  beforeEach(() => {
    lastSigmaInstance = null;
  });

  it("hides edges by type while a full refresh is pending", async () => {
    const { graph, hook } = await mountWithPendingFullRefresh();
    const opts = { ...baseOptions(graph), visibleEdgeTypes: new Set(["external"]) };
    expect(() => hook.rerender(opts)).not.toThrow();
    expect(graph.getEdgeAttribute("a->b", "hidden")).toBe(true);
  });

  it("recolors edges on a theme flip while a full refresh is pending", async () => {
    const { graph, hook } = await mountWithPendingFullRefresh();
    graph.setEdgeAttribute("a->b", "color", "#123456");
    const opts = { ...baseOptions(graph), graphTheme: "light" } as UseSigmaOptions;
    expect(() => hook.rerender(opts)).not.toThrow();
    expect(graph.getEdgeAttribute("a->b", "color")).not.toBe("#123456");
  });

  it("recolors nodes when a node was added since the last frame", async () => {
    const { graph, hook, sigma } = await mountWithPendingFullRefresh();
    sigma.runFrame();
    graph.addNode("c", { ...fileNode(20), language: "python" });
    const before = graph.getNodeAttribute("c", "color");
    const opts = { ...baseOptions(graph), colorMode: "language" } as UseSigmaOptions;
    expect(() => hook.rerender(opts)).not.toThrow();
    expect(graph.getNodeAttribute("c", "color")).not.toBe(before);
  });
});
