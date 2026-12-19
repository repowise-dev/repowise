import { describe, expect, it } from "vitest";
import { basePathPrefix } from "./page-href";

describe("basePathPrefix", () => {
  it("returns the subpath the browser URL carries and usePathname leaves out", () => {
    expect(
      basePathPrefix("/repos/r1/files/src/a.ts", "/preview/repos/r1/files/src/a.ts"),
    ).toBe("/preview");
  });

  it("returns empty when the dashboard is served at the root", () => {
    expect(basePathPrefix("/repos/r1/files", "/repos/r1/files")).toBe("");
  });

  it("returns empty when the pathnames do not line up", () => {
    expect(basePathPrefix("/repos/r1/files", "/preview/repos/r1/docs")).toBe("");
    expect(basePathPrefix(null, "/preview/repos/r1/files")).toBe("");
  });
});
