import { describe, it, expect } from "vitest";
import { computeElkFilePositions, computeElkModulePositions } from "../../src/graph/elk-layout.js";

// jsdom has no Worker, so these run through `runElkLayout`'s main-thread
// fallback: the path any environment without workers takes.
const node = (id: string) => ({
  node_id: id,
  node_type: "file",
  language: "python",
  symbol_count: 1,
  pagerank: 0,
  betweenness: 0,
  community_id: 0,
  is_test: false,
  is_entry_point: false,
  has_doc: false,
});

describe("elk-layout", () => {
  it("places every file and groups them by directory", async () => {
    const nodes = [node("src/a.py"), node("src/b.py"), node("lib/c.py")];
    const edges = [
      { source: "src/a.py", target: "src/b.py", imported_names: ["x"] },
      { source: "src/b.py", target: "lib/c.py", imported_names: ["y"] },
    ];
    const { positions, groups } = await computeElkFilePositions(nodes as never, edges as never);
    expect([...positions.keys()].sort()).toEqual(["lib/c.py", "src/a.py", "src/b.py"]);
    expect([...groups.keys()].sort()).toEqual(["dir:lib", "dir:src"]);
  });

  it("places every module, connected or not", async () => {
    const modules = ["api", "core", "docs"].map((id) => ({
      module_id: id,
      file_count: 1,
      symbol_count: 1,
      avg_pagerank: 0,
      doc_coverage_pct: 0,
    }));
    const positions = await computeElkModulePositions(modules, [
      { source: "api", target: "core", edge_count: 2 },
    ]);
    expect([...positions.keys()].sort()).toEqual(["api", "core", "docs"]);
  });
});
