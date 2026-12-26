// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const nav = vi.hoisted(() => ({ pathname: "/repos/r1/docs", drift: undefined as number | undefined }));

vi.mock("next/navigation", () => ({
  usePathname: () => nav.pathname,
  useParams: () => ({ id: "r1" }),
}));
vi.mock("swr", () => ({ default: () => ({ data: nav.drift === undefined ? undefined : { summary: { findings_total: nav.drift } } }) }));
vi.mock("@/lib/api/doc-drift", () => ({ getDocDrift: vi.fn() }));

import { DocsHeader } from "./docs-header";

function openMore() {
  fireEvent.click(screen.getByRole("button", { name: "More" }));
}

describe("DocsHeader", () => {
  afterEach(cleanup);
  beforeEach(() => {
    nav.pathname = "/repos/r1/docs";
    nav.drift = undefined;
  });

  it("counts doc drift only when there is some", () => {
    const drift = () =>
      screen.getByRole("navigation", { name: "Docs views" }).querySelectorAll("a")[1]!.textContent;
    nav.drift = 0;
    render(<DocsHeader />);
    expect(drift()).toBe("Doc drift");
    cleanup();
    nav.drift = 3;
    render(<DocsHeader />);
    expect(drift()).toBe("Doc drift3");
  });

  it("switches between Explorer and Doc drift only", () => {
    render(<DocsHeader />);
    const views = screen.getByRole("navigation", { name: "Docs views" });
    expect(Array.from(views.querySelectorAll("a")).map((a) => a.getAttribute("href"))).toEqual([
      "/repos/r1/docs",
      "/repos/r1/docs/drift",
    ]);
  });

  it("links Doc freshness from the More menu", () => {
    render(<DocsHeader />);
    openMore();
    const item = screen.getByRole("menuitem", { name: "Doc freshness" });
    expect(item.getAttribute("href")).toBe("/repos/r1/docs/coverage");
    expect(item.getAttribute("aria-current")).toBeNull();
  });

  it("marks Doc freshness as the current view on its route", () => {
    nav.pathname = "/repos/r1/docs/coverage";
    render(<DocsHeader />);
    const views = screen.getByRole("navigation", { name: "Docs views" });
    expect(views.querySelector('[aria-current="page"]')).toBeNull();
    openMore();
    expect(
      screen.getByRole("menuitem", { name: "Doc freshness" }).getAttribute("aria-current"),
    ).toBe("page");
  });

  it("appends the page's own items after the view link", () => {
    render(
      <DocsHeader
        menuGroups={[{ key: "export", items: [{ key: "zip", label: "Download ZIP archive", href: "/x.zip", download: true }] }]}
      />,
    );
    openMore();
    expect(screen.getAllByRole("menuitem").map((i) => i.textContent)).toEqual([
      "Doc freshness",
      "Download ZIP archive",
    ]);
  });

  it("carries the page's one h1 unless the page below shows its own title", () => {
    render(<DocsHeader />);
    expect(screen.getByRole("region", { name: "Documentation" })).toBeTruthy();
    expect(screen.getAllByRole("heading", { level: 1 }).map((h) => h.textContent)).toEqual(["Documentation"]);
    cleanup();
    render(<DocsHeader pageTitled />);
    // The bar keeps its name as a region, without a second h1.
    expect(screen.getByRole("region", { name: "Documentation" })).toBeTruthy();
    expect(screen.queryAllByRole("heading", { level: 1 })).toHaveLength(0);
  });

  it("puts the leading control in the row before the view switch, with labelled views", () => {
    render(<DocsHeader leading={<button type="button">Pages</button>} />);
    const pages = screen.getByRole("button", { name: "Pages" });
    const views = screen.getByRole("navigation", { name: "Docs views" });
    // In the bar's own flow, so it can never sit on top of the switch.
    expect(pages.parentElement).toBe(views.parentElement);
    expect(pages.compareDocumentPosition(views) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // Labels stay at every width: nothing hides them behind a breakpoint.
    for (const label of Array.from(views.querySelectorAll("a span:not(.font-mono)"))) {
      expect(label.className).not.toMatch(/hidden/);
    }
    expect(Array.from(views.querySelectorAll("a")).map((a) => a.textContent)).toEqual([
      "Explorer",
      "Doc drift",
    ]);
  });
});
