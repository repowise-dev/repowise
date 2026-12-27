import { describe, expect, it } from "vitest";
import { moduleLabels, moduleOf } from "./module-names";

const labelsOf = (...paths: string[]) => [...moduleLabels(paths.map(moduleOf)).values()];

describe("module names", () => {
  it("names a module by its package and the first folder in it", () => {
    const names = {
      "packages/server/src/repowise/server/mcp_server/x.py": "server/mcp_server",
      "packages/server/src/repowise/server/x.py": "server (top)",
      "packages/ui/src/blast-radius/a.ts": "ui/blast-radius",
      "src/web/a.ts": "src/web",
      "docs/guide/a.md": "docs/guide",
      "README.md": "(root)",
    };
    for (const [path, name] of Object.entries(names)) expect(labelsOf(path)).toEqual([name]);
  });

  it("keeps two packages of one name apart, and their labels too", () => {
    expect(moduleOf("apps/web/components/a.tsx")).not.toBe(moduleOf("packages/web/components/a.tsx"));
    expect(labelsOf("apps/web/components/a.tsx", "packages/web/components/a.tsx", "packages/ui/src/map/a.ts")).toEqual([
      "apps/web/components",
      "packages/web/components",
      "ui/map",
    ]);
  });

  it("groups JVM code by package folder, without the folders every package shares", () => {
    const at = (folder: string) => `src/main/java/com/acme/${folder}/X.java`;
    expect(labelsOf(at("orders"), at("billing"), at("billing/tax"))).toEqual(["orders", "billing", "billing/tax"]);
    expect(labelsOf(at("orders"))).toEqual(["orders"]);
    expect(labelsOf("services/shop/src/main/kotlin/com/acme/orders/X.kt", "services/pay/src/main/java/com/acme/orders/X.java")).toEqual([
      "shop/orders",
      "pay/orders",
    ]);
    // A test source root holds the same package: both are then written whole.
    expect(labelsOf(at("orders"), "src/test/java/com/acme/orders/Fixtures.java")).toEqual([
      "src/main/java/com/acme/orders",
      "src/test/java/com/acme/orders",
    ]);
  });
});
