import { describe, expect, it } from "vitest";
import { pageHeading, pagePath, pageRefFromId } from "../../src/docs/page-name.js";

const page = (page_type: string, target_path: string, title: string) => ({ page_type, target_path, title });

describe("pagePath", () => {
  it("reads the file, and the symbol in it, from a path title", () => {
    expect(pagePath(page("file_page", "src/a.py", "File: src/a.py"))).toEqual({ path: "src/a.py" });
    const spotlight = pagePath(page("symbol_spotlight", "src/a.py::Run", "Symbol: src/a.py::Run"))!;
    expect(spotlight).toEqual({ path: "src/a.py", symbol: "Run" });
    expect(pageHeading(spotlight)).toBe("Run");
    const nested = "src/a.rs::Type::new";
    expect(pagePath(page("symbol_spotlight", nested, `Symbol: ${nested}`))).toEqual({ path: "src/a.rs", symbol: "Type::new" });
  });

  it("leaves a written title and other kinds of page alone", () => {
    expect(pagePath(page("file_page", "src/a.py", "Request Handling"))).toBeNull();
    expect(pagePath(page("module_page", "src", "Module: src"))).toBeNull();
  });

  it("works from a page id, as a backlink carries it", () => {
    expect(pagePath(pageRefFromId("file_page:src/a.py", "File: src/a.py"))).toEqual({ path: "src/a.py" });
  });
});
