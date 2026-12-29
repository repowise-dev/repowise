// @vitest-environment jsdom

import React from "react";
import { cleanup, render, screen } from "@testing-library/react";
import { createTranslator } from "next-intl";
import { afterEach, describe, expect, it, vi } from "vitest";
import messages from "../../../messages/en.json";

const git = vi.hoisted(() => ({
  getAgentTrend: vi.fn(),
  getCommitEvolution: vi.fn(),
  getCommitHealthSummary: vi.fn(),
  getCommitStats: vi.fn(),
  getCommitsPage: vi.fn(),
}));
vi.mock("@/lib/api/git", () => git);
vi.mock("@/lib/api/history", () => ({ getWins: vi.fn().mockRejectedValue(new Error("502")) }));
vi.mock("next-intl/server", () => ({
  getTranslations: async (namespace: string) =>
    createTranslator({ locale: "en", messages, namespace: namespace as never }),
}));
vi.mock("next/navigation", () => ({ redirect: vi.fn(), useRouter: () => ({ push: vi.fn() }) }));

import { CommitsView } from "./commits-view";

afterEach(cleanup);

describe("CommitsView", () => {
  it("shows an error, never an empty index, when the commits cannot be read", async () => {
    for (const read of Object.values(git)) read.mockRejectedValue(new Error("502"));
    git.getCommitStats.mockResolvedValue({ total_commits: 42 });
    render(await CommitsView({ repoId: "r1", searchParams: {} }));
    expect(screen.getByRole("alert").textContent).toContain("Could not load commits");
    expect(screen.queryByText("No commits in this index")).toBeNull();
  });

  it("says why there is nothing to show when the index has no commits", async () => {
    for (const read of Object.values(git)) read.mockResolvedValue(null);
    git.getCommitStats.mockResolvedValue({ total_commits: 0 });
    git.getCommitsPage.mockResolvedValue({ items: [], total: 0 });
    render(await CommitsView({ repoId: "r1", searchParams: {} }));
    expect(screen.getByText("No commits in this index")).toBeTruthy();
  });
});
