import { describe, it, expect, beforeAll } from "vitest";
import { render, screen } from "@testing-library/react";
import { DocsReader, dropRemovedDiagramLinks } from "../../src/docs/docs-reader.js";
import type { DocPage } from "@repowise-dev/types/docs";

/** Citations open the cited lines: at the forge when there is one, else the file view. */

beforeAll(() => {
  Element.prototype.scrollTo = () => {};
});

function page(sources: unknown[]): DocPage {
  return {
    id: "module_page:cli",
    repository_id: "r1",
    page_type: "module_page",
    title: "CLI",
    content: "Body.",
    target_path: "cli",
    source_hash: "h",
    model_name: "m",
    provider_name: "openai",
    input_tokens: 0,
    output_tokens: 0,
    cached_tokens: 0,
    generation_level: 4,
    version: 1,
    confidence: 0.8,
    freshness_status: "fresh",
    metadata: { sources, sources_commit: "0123456789abcdef" },
    created_at: "2026-08-01T00:00:00Z",
    updated_at: "2026-08-01T00:00:00Z",
  } as unknown as DocPage;
}

function renderReader(p: DocPage, pages: DocPage[] = []) {
  return render(
    <DocsReader
      page={p}
      pages={pages}
      repoId="r1"
      persona="contributor"
      sidebarOpen={false}
      buildPageHref={(id) => `?page=${id}`}
      buildFileHref={(f) => `/repos/r1/files/${f}`}
      LinkComponent={({ href, children, ...rest }) => (
        <a href={href} {...rest}>
          {children}
        </a>
      )}
    />,
  );
}

describe("DocsReader citations", () => {
  it("links a span to the forge at the generation commit", () => {
    const url = "https://github.com/o/r/blob/0123456789abcdef/cli/run.py#L10-L40";
    renderReader(page([{ path: "cli/run.py", kind: "cited", start_line: 10, end_line: 40, url }]));
    const link = screen.getByRole("link", { name: "cli/run.py:10-40" });
    expect(link.getAttribute("href")).toBe(url);
    expect(link.getAttribute("title")).toContain("@ 0123456");
  });

  it("falls back to the file view when the repo has no known remote", () => {
    renderReader(page([{ path: "cli/run.py", kind: "cited", start_line: 10, end_line: 40 }]));
    const link = screen.getByRole("link", { name: "cli/run.py:10-40" });
    expect(link.getAttribute("href")).toBe("/repos/r1/files/cli/run.py");
  });
});

describe("DocsReader whole-file citations", () => {
  it("keeps opening the wiki page of a cited file that has one", () => {
    const p = page([
      { path: "cli/run.py", kind: "dependency", url: "https://github.com/o/r/blob/x/cli/run.py" },
    ]);
    renderReader(p, [{ ...p, id: "file_page:cli/run.py", page_type: "file_page", target_path: "cli/run.py" }]);
    expect(screen.getByRole("button", { name: "cli/run.py" })).toBeTruthy();
  });
});

describe("DocsReader source count", () => {
  it("counts files, not the spans cited in them", () => {
    renderReader(
      page([
        { path: "cli/run.py", kind: "step", start_line: 1, end_line: 4 },
        { path: "cli/run.py", kind: "step", start_line: 9, end_line: 12 },
        { path: "cli/args.py", kind: "step", start_line: 3, end_line: 5 },
      ]),
    );
    expect(screen.getByText("Built from 2 source files")).toBeTruthy();
  });
});

describe("DocsReader names of pages", () => {
  const link = (anchor: string, target: string, kind = "page") => ({ anchor, target_page_id: target, kind });
  const base = {
    ...page([]),
    content: "Full walkthrough: **How `app init` works**. Also **How app sync works**, **`run.py`** and `UI`.",
    metadata: {
      wiki_links: [
        link("How app init works", "flow_page:init"),
        link("How app sync works", "flow_page:sync"),
        link("run.py", "file_page:cli/run.py", "file"),
        link("UI", "module_page:ui"),
      ],
      backlinks: [
        { source_page_id: "flow_page:sync", source_title: "Sync", source_page_type: "flow_page", anchor: "CLI" },
      ],
    },
  } as unknown as DocPage;
  const other = (id: string, freshness: string) =>
    ({ ...page([]), id, page_type: "flow_page", target_path: id, freshness_status: freshness }) as DocPage;

  it("links a bold page name, and leaves a removed page as text", () => {
    renderReader(base, [base, other("flow_page:init", "fresh"), other("flow_page:sync", "tombstone")]);
    const hrefs = screen.getAllByRole("link").map((a) => [a.textContent, a.getAttribute("href")]);
    expect(hrefs).toContainEqual(["How app init works", "?page=flow_page:init"]);
    expect(hrefs.some(([, href]) => href?.includes("flow_page:sync"))).toBe(false);
  });

  it("drops a diagram's link to a removed page and keeps the others", () => {
    const keep = '  click S1 "?page=module_page%3Aapi" "Open the API page"\n';
    const drop = '  click S2 "?page=module_page%3Asrc%2Fbilling" "Open the Billing page"\n';
    const chart = "flowchart LR\n  S1 --> S2\n";
    expect(dropRemovedDiagramLinks(chart + keep + drop, new Set(["module_page:src/billing"]))).toBe(chart + keep);
  });

  it("does not mix names with code references", () => {
    const { container } = renderReader(base, [base]);
    // One link inside the other is not valid HTML and opens the outer one.
    expect(container.querySelector("a a")).toBeNull();
    expect(screen.getByText("UI").closest("a")).toBeNull();
  });
});
