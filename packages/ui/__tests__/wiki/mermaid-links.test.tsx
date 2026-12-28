import { beforeAll, describe, expect, it, vi } from "vitest";
import { render, waitFor } from "@testing-library/react";
import { WikiMarkdown } from "../../src/wiki/wiki-markdown.js";

// Drawn by the real mermaid, whose layout reads sizes jsdom does not compute.
beforeAll(() => {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
  // The theme is computed from the live tokens.
  for (const name of ["bg-surface", "bg-elevated", "text-primary", "text-secondary", "text-tertiary", "border-hover"]) {
    document.documentElement.style.setProperty(`--color-${name}`, "#888888");
  }
  Object.assign(SVGElement.prototype, {
    getBBox: () => ({ x: 0, y: 0, width: 80, height: 20 }),
    getComputedTextLength: () => 80,
  });
});

async function drawnLinks(clicks: string[], props: { repositoryFile?: boolean } = {}) {
  const nodes = clicks.map((_, i) => `  n${i}["<b>Box ${i}</b><br/><small>part</small>"]`);
  const lines = clicks.map((target, i) => `  click n${i} "${target}" "Open"`);
  const chart = ["flowchart TB", ...nodes, ...lines].join("\n");
  const { container } = render(<WikiMarkdown content={`\`\`\`mermaid\n${chart}\n\`\`\``} {...props} />);
  await waitFor(() => expect(container.querySelectorAll("svg .node")).toHaveLength(clicks.length), {
    timeout: 20_000,
  });
  return clicks.map((_, i) => {
    const link = [...container.querySelectorAll("svg a")].find((a) => a.querySelector(`[id*="-n${i}-"]`))!;
    expect(link.querySelector("b")?.textContent).toBe(`Box ${i}`);
    return [link.getAttribute("xlink:href") ?? link.getAttribute("href"), link.getAttribute("target")];
  });
}

describe("links in a drawn diagram", () => {
  it.each([{}, { repositoryFile: true }])("keeps web, relative and page links on every page: %o", async (props) => {
    const page = `?page=${encodeURIComponent("module_page:src/c#/c++/r&d/a b")}`;
    expect(await drawnLinks(["https://example.com/a", "//example.com/b", "./guide.md", page], props)).toEqual([
      ["https://example.com/a", "_blank"],
      ["//example.com/b", "_blank"],
      ["./guide.md", null],
      [page, null],
    ]);
  }, 30_000);

  it("drops a link that is not http(s) or relative", async () => {
    expect(await drawnLinks(["data:text/plain,a", "app://open", "https://example.com/"])).toEqual([
      [null, null],
      [null, null],
      ["https://example.com/", "_blank"],
    ]);
  }, 30_000);
});
