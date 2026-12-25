import { describe, expect, it, vi, beforeEach } from "vitest";

const apiPost = vi.fn();
const apiGet = vi.fn();
const apiPatch = vi.fn();
vi.mock("./client", () => ({
  apiGet: (...args: unknown[]) => apiGet(...args),
  apiPatch: (...args: unknown[]) => apiPatch(...args),
  apiPost: (...args: unknown[]) => apiPost(...args),
}));

import {
  getPageVersions,
  listAllPages,
  listPageTree,
  regeneratePage,
  updatePageNotes,
} from "./pages";

describe("updatePageNotes", () => {
  it("names the repository, since several can hold the page id", async () => {
    await updatePageNotes("file_page:src/a.py", "note", "r1");
    const [path, body] = apiPatch.mock.calls[0]!;
    const url = new URL(path as string, "http://x");
    expect(url.pathname).toBe("/api/pages/lookup/notes");
    expect(url.searchParams.get("page_id")).toBe("file_page:src/a.py");
    expect(url.searchParams.get("repo_id")).toBe("r1");
    expect(body).toEqual({ human_notes: "note" });
  });
});

describe("listAllPages", () => {
  beforeEach(() => {
    apiGet.mockReset();
  });

  it("asks for full rows when no fields option is given", async () => {
    apiGet.mockResolvedValue([]);
    await listAllPages("r1");
    expect(apiGet.mock.calls[0]![1]).toMatchObject({
      repo_id: "r1",
      fields: "full",
    });
  });

  it("passes fields=summary through on every page of the listing", async () => {
    // A full batch means there may be more, so it pages again; the second
    // batch is short and ends the loop.
    const batch = Array.from({ length: 2000 }, (_, i) => ({ id: `p${i}` }));
    apiGet.mockResolvedValueOnce(batch).mockResolvedValueOnce([{ id: "last" }]);

    const all = await listAllPages("r1", { fields: "summary" });

    expect(all).toHaveLength(2001);
    expect(apiGet.mock.calls).toHaveLength(2);
    for (const call of apiGet.mock.calls) {
      expect(call[1]).toMatchObject({ fields: "summary" });
    }
    // Sequential, not fanned out: offsets follow one another.
    expect(apiGet.mock.calls.map((c) => (c[1] as { offset: number }).offset)).toEqual([
      0, 2000,
    ]);
  });

  it("keeps full listings on the smaller batch, where a row is ~15x heavier", async () => {
    apiGet.mockResolvedValue([]);
    await listAllPages("r1");
    expect(apiGet.mock.calls[0]![1]).toMatchObject({ limit: 500, fields: "full" });
  });
});

describe("listPageTree", () => {
  beforeEach(() => {
    apiGet.mockReset();
  });

  it("lists summaries and merges in the full rows of the hydrated types", async () => {
    apiGet.mockImplementation(async (_path: string, params: Record<string, unknown>) => {
      if (params.fields === "summary") {
        return [
          { id: "repo_overview:r", page_type: "repo_overview" },
          { id: "file_page:a.py", page_type: "file_page" },
        ];
      }
      return params.page_type === "repo_overview"
        ? [{ id: "repo_overview:r", page_type: "repo_overview", content: "# Overview" }]
        : [];
    });

    const pages = await listPageTree("r1");

    expect(pages).toEqual([
      { id: "repo_overview:r", page_type: "repo_overview", content: "# Overview" },
      { id: "file_page:a.py", page_type: "file_page" },
    ]);
    // Only the hydrated types are asked for in full, never the whole wiki.
    const full = apiGet.mock.calls
      .map((c) => c[1] as { fields: string; page_type?: string })
      .filter((p) => p.fields === "full")
      .map((p) => p.page_type)
      .sort();
    expect(full).toEqual(["architecture_diagram", "onboarding", "repo_overview"]);
  });

  it("asks for no full rows when the page type is not a hydrated one", async () => {
    apiGet.mockResolvedValue([]);
    await listPageTree("r1", "file_page");
    expect(apiGet.mock.calls).toHaveLength(1);
    expect(apiGet.mock.calls[0]![1]).toMatchObject({ page_type: "file_page", fields: "summary" });
  });
});

describe("regeneratePage", () => {
  beforeEach(() => {
    apiPost.mockReset();
    apiPost.mockResolvedValue({ job_id: "j1" });
  });

  it("sends only page_id when no style override is given", async () => {
    await regeneratePage("file_page:src/main.py");
    const params = apiPost.mock.calls[0]![3];
    expect(params).toEqual({ page_id: "file_page:src/main.py" });
    expect(params).not.toHaveProperty("style");
  });

  it("includes the style param for a per-page override", async () => {
    await regeneratePage("file_page:src/main.py", { style: "caveman" });
    expect(apiPost.mock.calls[0]![3]).toEqual({
      page_id: "file_page:src/main.py",
      style: "caveman",
    });
  });

  it("omits the style param for an empty override", async () => {
    await regeneratePage("file_page:src/main.py", { style: "" });
    expect(apiPost.mock.calls[0]![3]).toEqual({ page_id: "file_page:src/main.py" });
  });

  it("includes the cascade param when given", async () => {
    await regeneratePage("file_page:src/main.py", { cascade: "dependents" });
    expect(apiPost.mock.calls[0]![3]).toEqual({
      page_id: "file_page:src/main.py",
      cascade: "dependents",
    });
  });

  it("includes repo_id when given (workspace routing)", async () => {
    await regeneratePage("file_page:src/main.py", { repoId: "repo1" });
    expect(apiPost.mock.calls[0]![3]).toEqual({
      page_id: "file_page:src/main.py",
      repo_id: "repo1",
    });
  });

  it("sends a trimmed steering instruction in the body, not the URL", async () => {
    await regeneratePage("module_page:src/core", { steering: "  focus on the CLI  " });
    expect(apiPost.mock.calls[0]![1]).toEqual({ steering: "focus on the CLI" });
    expect(apiPost.mock.calls[0]![3]).toEqual({ page_id: "module_page:src/core" });
  });

  it("sends no body when the steering instruction is blank", async () => {
    await regeneratePage("module_page:src/core", { steering: "   " });
    expect(apiPost.mock.calls[0]![1]).toBeUndefined();
    expect(apiPost.mock.calls[0]![3]).toEqual({ page_id: "module_page:src/core" });
  });
});

describe("getPageVersions", () => {
  beforeEach(() => {
    apiGet.mockReset();
  });

  it("names the repository, which a repository-scoped credential needs", async () => {
    apiGet.mockResolvedValue([]);
    await getPageVersions("repo_overview:api", "r1");
    expect(apiGet).toHaveBeenCalledWith("/api/pages/lookup/versions", {
      page_id: "repo_overview:api",
      limit: 50,
      repo_id: "r1",
    });
  });

  it("leaves repo_id out when no repository is known", async () => {
    apiGet.mockResolvedValue([]);
    await getPageVersions("repo_overview:api");
    expect(apiGet.mock.calls[0]![1]).not.toHaveProperty("repo_id");
  });
});
