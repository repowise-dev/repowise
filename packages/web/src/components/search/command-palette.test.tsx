// @vitest-environment jsdom
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import type { RepoResponse, SearchResultResponse } from "@/lib/api/types";

const mocks = vi.hoisted(() => ({
  push: vi.fn(),
  results: [] as SearchResultResponse[],
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: mocks.push }),
  usePathname: () => "/repos/r1/overview",
}));
vi.mock("@/lib/hooks/use-search", () => ({
  useSearch: () => ({ results: mocks.results, isLoading: false }),
}));
vi.mock("@/lib/api/files", () => ({
  getFilesIndex: vi.fn().mockResolvedValue({ files: [] }),
}));

import { CommandPalette } from "./command-palette";

const repo = { id: "r1", name: "shop" } as RepoResponse;

function hit(overrides: Partial<SearchResultResponse>): SearchResultResponse {
  return {
    page_id: "file_page:src/shop.py",
    title: "File: src/shop.py",
    page_type: "file_page",
    target_path: "src/shop.py",
    score: 1,
    snippet: "",
    search_type: "fulltext",
    ...overrides,
  } as SearchResultResponse;
}

const section = hit({
  page_id: "document_section:docs/payments.md#refunds",
  title: "Payments > Refunds",
  page_type: "document_section",
  target_path: "docs/payments.md",
});

beforeAll(() => {
  // cmdk measures and scrolls its list; jsdom has neither.
  globalThis.ResizeObserver ??= class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
  Element.prototype.scrollIntoView ??= () => {};
});

async function openWith(query: string, repos: RepoResponse[] = [repo]) {
  render(<CommandPalette repos={repos} />);
  await act(async () => {
    window.dispatchEvent(new Event("repowise:open-command-palette"));
  });
  fireEvent.change(screen.getByRole("combobox"), { target: { value: query } });
}

describe("command palette search results", () => {
  beforeEach(() => {
    mocks.push.mockClear();
    mocks.results = [section, hit({})];
  });

  it("keeps hits the server matched on body text the title lacks", async () => {
    await openWith("zephyrine");
    expect(screen.getByText("Payments > Refunds")).toBeTruthy();
    expect(screen.getByText("File: src/shop.py")).toBeTruthy();
  });

  it("labels a document section and opens its file page at the heading", async () => {
    await openWith("zephyrine");
    const row = screen.getByText("Payments > Refunds").closest("[cmdk-item]")!;
    expect(row.textContent).toContain("Document section");
    fireEvent.click(row);
    expect(mocks.push).toHaveBeenCalledWith("/repos/r1/files/docs/payments.md#refunds");
  });

  it("does not label other pages as sections", async () => {
    await openWith("zephyrine");
    const row = screen.getByText("File: src/shop.py").closest("[cmdk-item]")!;
    expect(row.textContent).not.toContain("Document section");
  });

  it("opens the same page id in the repository each hit came from", async () => {
    const other = { id: "r2", name: "billing" } as RepoResponse;
    mocks.results = [hit({ repository_id: "r1" }), hit({ repository_id: "r2" })];
    await openWith("zephyrine", [repo, other]);
    const rows = screen
      .getAllByText("File: src/shop.py")
      .map((e) => e.closest("[cmdk-item]")!);
    expect(rows).toHaveLength(2);
    expect(rows[0]!.textContent).not.toContain("billing");
    expect(rows[1]!.textContent).toContain("billing");
    fireEvent.click(rows[1]!);
    expect(mocks.push).toHaveBeenCalledWith("/repos/r2/files/src/shop.py");
  });

  it("keeps the server's order", async () => {
    mocks.results = [
      hit({ page_id: "file_page:src/a/very/long/path/to/first.py", title: "first" }),
      hit({ page_id: "file_page:b.py", title: "second" }),
    ];
    await openWith("zephyrine");
    const titles = screen.getAllByText(/^(first|second)$/).map((e) => e.textContent);
    expect(titles).toEqual(["first", "second"]);
  });
});
