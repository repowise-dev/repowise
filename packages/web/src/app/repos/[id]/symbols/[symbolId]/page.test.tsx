// @vitest-environment jsdom
import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { SWRProvider } from "@/components/layout/swr-provider";
import SymbolEntityPage from "./page";

const documents = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api/symbols", () => ({
  getSymbolDetail: async (_repo: string, id: string) => ({
    symbol: {
      symbol_id: id, file_path: "src/app.py", name: id.split("::").pop(),
      kind: "function", visibility: "public", start_line: 1, signature: "def render()",
    },
    graph: { callers: [], callees: [], in_degree: 0, out_degree: 0 },
    governing_decisions: [],
    file_context: {},
  }),
  getSymbolDocuments: documents,
}));

const match = {
  file_path: "docs/手册 #1?.md", line: 24, section: "Guide > Billing", matched_token: "Invoice::render()",
};
const empty = { documents: [], truncated: false, unavailable: null };
const found = { ...empty, documents: [match] };

async function page(name = "render", id = "repo") {
  const params = Promise.resolve({ id, symbolId: encodeURIComponent(`src/app.py::${name}`) });
  return <SWRProvider>{await SymbolEntityPage({ params })}</SWRProvider>;
}

beforeEach(() => { documents.mockReset(); });

it("keeps detail usable during the client fetch and links to rendered Markdown", async () => {
  let resolve!: (data: typeof found) => void;
  documents.mockReturnValue(new Promise((done) => { resolve = done; }));
  const view = await page();
  expect(documents).not.toHaveBeenCalled();
  render(view);
  expect(screen.getByText("def render()")).toBeTruthy();
  expect(screen.getByRole("link", { name: "app.py" })).toBeTruthy();
  expect(screen.getByText("Loading…")).toBeTruthy();
  expect(documents).toHaveBeenCalledWith("repo", "src/app.py::render");
  await act(async () => resolve(found));
  const link = screen.getByRole("link", { name: match.file_path });
  const path = "/repos/repo/files/docs/%E6%89%8B%E5%86%8C%20%231%3F.md";
  expect(link.getAttribute("href")).toBe(path);
  const line = screen.getByRole("link", { name: `Line 24 ${match.file_path}` });
  expect(line.getAttribute("href")).toBe(`${path}?line=24`);
  expect(screen.getByText(match.section)).toBeTruthy();
  expect(screen.getByText(match.matched_token).tagName).toBe("CODE");
  expect(screen.queryByText(/Showing the first/)).toBeNull();
});

it("separates empty, missing checkout and truncated results across symbols and repos", async () => {
  documents.mockResolvedValueOnce({ ...found, truncated: true })
    .mockResolvedValueOnce(empty)
    .mockResolvedValueOnce({ ...empty, unavailable: "checkout_missing" });
  const view = render(await page("render", "billing"));
  expect(await screen.findByText(/Showing the first/)).toBeTruthy();
  view.rerender(await page("parse", "billing"));
  expect(await screen.findByText(/No references found/)).toBeTruthy();
  expect(screen.queryByText(match.file_path)).toBeNull();
  view.rerender(await page("parse", "other"));
  expect(await screen.findByText(/checkout is unavailable/)).toBeTruthy();
});

it("retries a failed request without leaving the page", async () => {
  let resolve!: (data: typeof found) => void;
  documents.mockRejectedValueOnce(new Error("offline"))
    .mockReturnValueOnce(new Promise((done) => { resolve = done; }));
  render(await page("render", "offline"));
  expect(await screen.findByRole("alert")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(screen.getByText("Loading…")).toBeTruthy();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  await act(async () => resolve(found));
  expect(await screen.findByText(match.file_path)).toBeTruthy();
  expect(documents).toHaveBeenCalledTimes(2);
});
