// @vitest-environment jsdom

import React from "react";
import { SWRConfig } from "swr";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { CodeSearchResponse } from "@/lib/api/search";

const mocks = vi.hoisted(() => ({
  search: "",
  codeSearch: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(mocks.search),
  usePathname: () => "/search",
}));
vi.mock("next/link", () => ({
  default: ({ children, href }: { children: React.ReactNode; href: string }) => (
    <a href={href}>{children}</a>
  ),
}));
vi.mock("@/lib/api/search", () => ({ codeSearch: mocks.codeSearch }));

import { CodeSearchView, Highlighted } from "./code-search-view";

const REPOS = [
  { id: "r1", name: "alpha" },
  { id: "r2", name: "beta" },
];

const RESPONSE: CodeSearchResponse = {
  query: "refund",
  mode: "content",
  results: [
    {
      repo_id: "r1",
      repo_name: "alpha",
      file_path: "src/pay.py",
      indexed: true,
      path_ranges: [],
      matches: [{ line: 12, text: "def refund_order():", ranges: [[4, 10]] }],
      more_matches: true,
    },
    {
      repo_id: "r2",
      repo_name: "beta",
      file_path: "lib/api.ts",
      indexed: false,
      path_ranges: [],
      matches: [{ line: 3, text: "refund()", ranges: [[0, 6]] }],
      more_matches: false,
    },
  ],
  repos: [
    { repo_id: "r1", repo_name: "alpha", files: 1, matches: 1, truncated: false, error: null },
    { repo_id: "r2", repo_name: "beta", files: 1, matches: 1, truncated: false, error: null },
  ],
  total_files: 2,
  total_matches: 2,
  truncated: false,
  elapsed_ms: 42,
};

function renderView() {
  return render(
    <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>
      <CodeSearchView repos={REPOS} />
    </SWRConfig>,
  );
}

describe("CodeSearchView", () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mocks.search = "";
    vi.spyOn(window.history, "replaceState");
    mocks.codeSearch.mockReset();
    mocks.codeSearch.mockResolvedValue(RESPONSE);
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it("asks for a query before searching", () => {
    renderView();
    expect(screen.getByText("Search the code")).toBeTruthy();
    expect(mocks.codeSearch).not.toHaveBeenCalled();
  });

  it("searches every repo, groups hits by repo and links indexed files to the line", async () => {
    mocks.search = "q=refund";
    renderView();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(400);
    });
    expect(mocks.codeSearch).toHaveBeenCalledWith(
      "refund",
      expect.objectContaining({ mode: "content", regex: false, repos: [] }),
    );
    expect(await screen.findByText("src/pay.py")).toBeTruthy();
    expect(screen.getByRole("heading", { name: /alpha/ })).toBeTruthy();
    expect(screen.getByRole("heading", { name: /beta/ })).toBeTruthy();
    const lineLink = screen.getByRole("link", { name: "12" });
    expect(lineLink.getAttribute("href")).toBe("/repos/r1/files/src/pay.py?line=12");
    // Not indexed: no file page to open.
    expect(screen.queryByRole("link", { name: "lib/api.ts" })).toBeNull();
    expect(screen.getByText("not indexed")).toBeTruthy();
    expect(screen.getByText("More matches in this file")).toBeTruthy();
  });

  it("carries the toggles and the repo scope into the request and the URL", async () => {
    mocks.search = "q=refund";
    renderView();
    fireEvent.click(screen.getByRole("button", { name: "Use regular expression" }));
    fireEvent.click(screen.getByRole("button", { name: "Match case" }));
    fireEvent.click(screen.getByRole("button", { name: "beta" }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(400);
    });
    expect(mocks.codeSearch).toHaveBeenLastCalledWith(
      "refund",
      expect.objectContaining({ regex: true, case_sensitive: true, repos: ["r2"] }),
    );
    // Only the URL matters: the state argument passes Next's own through.
    expect(vi.mocked(window.history.replaceState).mock.lastCall?.[2]).toBe(
      "/search?q=refund&regex=1&case=1&repos=r2",
    );
  });

  it("keeps what was typed after the URL catches up with an older value", async () => {
    mocks.search = "q=re";
    const view = renderView();
    const input = screen.getByRole("searchbox");
    fireEvent.change(input, { target: { value: "refund" } });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(400);
    });
    // Typing goes on while the address bar shows `q=refund`...
    fireEvent.change(input, { target: { value: "refund_order" } });
    // ...and that URL echo reaches the view: it must not undo the typing.
    mocks.search = "q=refund";
    view.rerender(
      <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>
        <CodeSearchView repos={REPOS} />
      </SWRConfig>,
    );
    expect((input as HTMLInputElement).value).toBe("refund_order");
  });

  it("adopts a search arriving from outside, e.g. the command palette", () => {
    mocks.search = "q=refund";
    const view = renderView();
    mocks.search = "q=invoice";
    view.rerender(
      <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>
        <CodeSearchView repos={REPOS} />
      </SWRConfig>,
    );
    expect((screen.getByRole("searchbox") as HTMLInputElement).value).toBe("invoice");
  });
});

describe("Highlighted", () => {
  it("marks each range", () => {
    const { container } = render(<Highlighted text="a refund here" ranges={[[2, 8]]} />);
    expect(container.querySelector("mark")?.textContent).toBe("refund");
    expect(container.textContent).toBe("a refund here");
  });

  it("counts offsets in code points, as the server does", () => {
    // Python sees "🚀 deploy" as 8 code points; JS sees 9 UTF-16 units.
    const { container } = render(<Highlighted text="🚀 deploy" ranges={[[2, 8]]} />);
    expect(container.querySelector("mark")?.textContent).toBe("deploy");
  });
});
