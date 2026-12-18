import { beforeEach, describe, expect, it, vi } from "vitest";

const apiGet = vi.fn();
vi.mock("./client", () => ({
  apiGet: (...args: unknown[]) => apiGet(...args),
}));

import { codeSearch } from "./search";

describe("codeSearch", () => {
  beforeEach(() => {
    apiGet.mockReset();
    apiGet.mockResolvedValue({ results: [] });
  });

  it("sends only the query and content mode by default", async () => {
    await codeSearch("needle");

    expect(apiGet).toHaveBeenCalledWith("/api/code-search", {
      q: "needle",
      mode: "content",
      regex: undefined,
      case_sensitive: undefined,
      whole_word: undefined,
      path_glob: undefined,
      repos: undefined,
      limit: undefined,
      max_lines_per_file: undefined,
    });
  });

  it("forwards every option, trims the glob and joins the repos", async () => {
    await codeSearch("a+b", {
      mode: "path",
      regex: true,
      case_sensitive: true,
      whole_word: true,
      path_glob: "  src/**  ",
      repos: ["r1", "r2"],
      limit: 50,
      max_lines_per_file: 5,
    });

    expect(apiGet).toHaveBeenCalledWith("/api/code-search", {
      q: "a+b",
      mode: "path",
      regex: true,
      case_sensitive: true,
      whole_word: true,
      path_glob: "src/**",
      repos: "r1,r2",
      limit: 50,
      max_lines_per_file: 5,
    });
  });

  it("drops a blank glob and an empty repo list", async () => {
    await codeSearch("x", { path_glob: "   ", repos: [] });

    const params = apiGet.mock.lastCall?.[1];
    expect(params.path_glob).toBeUndefined();
    expect(params.repos).toBeUndefined();
  });
});
