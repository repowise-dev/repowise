import { describe, expect, it } from "vitest";
import { orderRepositories, parseRepoOrder, repoOrderCookie } from "./repo-order";

const repos = [
  { name: "Zulu", alias: null, status: "indexed" },
  { name: "beta", alias: "Alpha", status: "needs_index" },
  { name: "charlie", alias: null, status: "missing_dir" },
];
const displayName = (repo: (typeof repos)[number]) => repo.alias ?? repo.name;

describe("repository order preference", () => {
  it("defaults to the input order for missing or invalid values", () => {
    for (const value of [undefined, "default", "", "unexpected"]) {
      expect(orderRepositories(repos, parseRepoOrder(value), displayName, "en")).toBe(repos);
    }
  });

  it("sorts case-insensitively by displayed name without mutating input or dropping statuses", () => {
    expect(orderRepositories(repos, "alphabetical", displayName, "en").map((repo) => repo.status))
      .toEqual(["needs_index", "missing_dir", "indexed"]);
    expect(repos.map(displayName)).toEqual(["Zulu", "Alpha", "charlie"]);
  });

  it("round trips the supported preference values in a browser cookie", () => {
    for (const value of ["default", "alphabetical"] as const) {
      expect(parseRepoOrder(repoOrderCookie(value).split(";")[0]?.split("=")[1])).toBe(value);
    }
    expect(repoOrderCookie("alphabetical")).toContain("path=/");
  });
});
