import { describe, expect, it } from "vitest";

import { OVERVIEW_MODEL_COPY } from "./overview-model";

describe("overview copy", () => {
  it("says one entry point, not one entry points", () => {
    expect(OVERVIEW_MODEL_COPY.architectureModules(3, 1)).toBe("modules, 1 entry point");
    expect(OVERVIEW_MODEL_COPY.architectureModules(1, 4)).toBe("module, 4 entry points");
    expect(OVERVIEW_MODEL_COPY.exploreArchitecture(1)).toBe("Dependency graph, layers, and 1 entry point");
  });
});
