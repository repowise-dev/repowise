// @vitest-environment jsdom
import { cleanup, render, screen, within } from "@testing-library/react";
import { NextIntlClientProvider, createTranslator } from "next-intl";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiClientError } from "@/lib/api/client";
import messages from "../../../messages/en.json";
import type { WorkspaceWelcomeFacts } from "@/components/welcome/workspace-welcome";

const mocks = vi.hoisted(() => ({
  getWorkspace: vi.fn(),
  getWorkspaceCoChanges: vi.fn(),
  getWorkspaceBriefing: vi.fn(),
  getWorkspaceActions: vi.fn(),
  listJobs: vi.fn(),
  welcome: vi.fn(),
}));

vi.mock("@/lib/api/workspace", () => ({
  getWorkspace: mocks.getWorkspace,
  getWorkspaceCoChanges: mocks.getWorkspaceCoChanges,
  getWorkspaceBriefing: mocks.getWorkspaceBriefing,
}));
vi.mock("@/lib/api/actions", () => ({ getWorkspaceActions: mocks.getWorkspaceActions }));
vi.mock("@/lib/api/jobs", () => ({ listJobs: mocks.listJobs }));
vi.mock("./indexing-progress", () => ({ IndexingProgress: () => null }));
vi.mock("@/components/shared/section-load-error", () => ({
  SectionLoadError: ({ title }: { title: string }) => <p role="alert">{title}</p>,
}));
vi.mock("@/lib/repo-order.server", () => ({ getRepoOrder: async () => "alphabetical" }));
vi.mock("next-intl/server", () => ({
  getLocale: async () => "en",
  getTranslations: async (namespace?: string) =>
    createTranslator({ locale: "en", namespace: namespace as never, messages: messages as never }),
}));
vi.mock("@/components/welcome/workspace-welcome", () => ({
  WorkspaceWelcomeMoment: ({ facts }: { facts: WorkspaceWelcomeFacts }) => {
    mocks.welcome(facts);
    return null;
  },
}));
vi.mock("./sync-buttons", () => ({
  SyncButton: ({ label }: { label: string }) => <button>{label}</button>,
  RemoveWorkspaceRepoButton: () => <button>Remove</button>,
}));
vi.mock("./workspace-next-actions-panel", () => ({ WorkspaceNextActionsPanel: () => <h2>Do next</h2> }));

import WorkspaceDashboardPage from "./page";

async function show() {
  return render(
    <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
      {await WorkspaceDashboardPage()}
    </NextIntlClientProvider>,
  );
}

function repo(alias: string) {
  return {
    alias,
    path: `/src/${alias}`,
    repo_id: alias,
    status: "indexed",
    health_score: 40,
    file_count: 1,
    symbol_count: 1,
    page_count: 0,
    fresh_page_count: 0,
    hotspot_count: 0,
    indexed_at: null,
  };
}

afterEach(cleanup);
beforeEach(() => {
  mocks.getWorkspaceCoChanges.mockResolvedValue(null);
  mocks.getWorkspaceActions.mockResolvedValue(null);
  mocks.getWorkspaceBriefing.mockRejectedValue(new ApiClientError(404, "no route"));
  mocks.listJobs.mockResolvedValue([]);
});

describe("the workspace page", () => {
  it("shows the workspace folder name for a root repository", async () => {
    mocks.getWorkspace.mockResolvedValue({
      workspace_name: "estate",
      workspace_root: "/home/user/ws-root",
      repos: [{ ...repo("primary"), path: "." }],
    });
    render(await WorkspaceDashboardPage());
    expect(screen.getByText("ws-root")).toBeTruthy();
    expect(screen.queryByText(".")).toBeNull();
  });

  it("names the lowest-health repo from the attention order, not the display sort", async () => {
    mocks.getWorkspace.mockResolvedValue({
      workspace_name: "estate",
      repos: [repo("zeta"), repo("alpha")],
    });
    await show();
    const facts = mocks.welcome.mock.calls.at(-1)?.[0] as WorkspaceWelcomeFacts;
    expect(facts.lowest?.name).toBe("zeta");
  });

  it("hands a failed workspace read to the error boundary, not the empty state", async () => {
    // An empty page here would tell someone with a working workspace to run
    // `repowise init`. The boundary says it failed and offers Retry.
    const down = new ApiClientError(503, "down");
    mocks.getWorkspace.mockRejectedValue(down);
    await expect(WorkspaceDashboardPage()).rejects.toBe(down);
  });

  it("says a loaded workspace with no repositories has none yet", async () => {
    mocks.getWorkspace.mockResolvedValue({ workspace_name: "estate", repos: [] });
    await show();
    expect(screen.getByText("No repositories added yet")).toBeTruthy();
  });

  it("says recommendations failed to load rather than leaving the section out", async () => {
    mocks.getWorkspace.mockResolvedValue({ workspace_name: "estate", repos: [repo("a")] });
    mocks.getWorkspaceActions.mockRejectedValue(new ApiClientError(500, "boom"));
    await show();
    expect(screen.getByText("Couldn't load recommendations.")).toBeTruthy();
  });

  it("leaves a section out when the server is too old to serve it", async () => {
    mocks.getWorkspace.mockResolvedValue({ workspace_name: "estate", repos: [repo("a")] });
    mocks.getWorkspaceActions.mockRejectedValue(new ApiClientError(404, "no route"));
    await show();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("names an index behind its checkout, and claims current only for what was compared", async () => {
    mocks.getWorkspace.mockResolvedValue({
      workspace_name: "estate",
      repos: [{ ...repo("a"), index_behind: true }, { ...repo("b"), index_behind: false }],
    });
    await show();
    expect(screen.getByText(/1 index is behind its checkout \(a\)/)).toBeTruthy();
    expect(screen.getByText("Index behind HEAD")).toBeTruthy();
    expect(screen.getByText(/· 1 index behind its checkout$/)).toBeTruthy();
    cleanup();

    // Not compared: indexed, but never called current, and no alarm either.
    mocks.getWorkspace.mockResolvedValue({ workspace_name: "estate", repos: [repo("a")] });
    await show();
    expect(screen.getByText("1 repository · 1 file · all indexed")).toBeTruthy();
    cleanup();

    mocks.getWorkspace.mockResolvedValue({
      workspace_name: "estate",
      repos: [{ ...repo("a"), index_behind: false }],
    });
    await show();
    expect(screen.getByText(/· all indexed and current$/)).toBeTruthy();
  });

  it("reads in order, with the root path behind a click", async () => {
    mocks.getWorkspace.mockResolvedValue({
      workspace_name: "estate",
      workspace_root: "/home/me/estate",
      repos: [repo("a")],
    });
    const { container } = await show();
    const headings = [...container.querySelectorAll("h1, h2")].map((h) => h.textContent);
    expect(headings).toEqual(["estate", "Repositories", "What changed"]);
    expect(screen.getByRole("navigation", { name: "Breadcrumb" }).textContent).toBe("DashboardWorkspace overview");
    expect(container.querySelector("details summary")?.textContent).toBe("Show the workspace root path");
  });

  it("puts Do next before what changed only when a repository has work that cannot wait", async () => {
    mocks.getWorkspace.mockResolvedValue({ workspace_name: "estate", repos: [repo("a")] });
    const order = async (act_now: number) => {
      const week = { actions: [], total: 1, hidden: 0, by_tier: { act_now, plan: 1 } };
      mocks.getWorkspaceActions.mockResolvedValue({ repos: [{ alias: "a", horizons: { week } }, { alias: "b", horizons: {} }], cross_repo: [] });
      const { container } = await show();
      const titles = [...container.querySelectorAll("h2")].map((h) => h.textContent);
      cleanup();
      return titles;
    };
    expect(await order(0)).toEqual(["Repositories", "What changed", "Do next"]);
    expect(await order(1)).toEqual(["Repositories", "Do next", "What changed"]);
  });

  it("offers a row's own button only where something needs doing", async () => {
    mocks.getWorkspace.mockResolvedValue({
      workspace_name: "estate",
      repos: [{ ...repo("a"), index_behind: false }, { ...repo("b"), index_behind: true }],
    });
    await show();
    const section = screen.getByRole("heading", { name: "Repositories" }).closest("section")!;
    expect(within(section).getAllByRole("button").map((b) => b.textContent)).toEqual(["Sync now"]);
    expect(screen.getByRole("button", { name: "Sync workspace" })).toBeTruthy();
  });

  it("gives a repository's size in place of a purpose only when no model wrote its overview", async () => {
    mocks.getWorkspace.mockResolvedValue({
      workspace_name: "estate",
      repos: [
        { ...repo("a"), file_count: 41, top_language: "go", overview_written: false },
        { ...repo("b"), file_count: 7, top_language: "unknown", overview_written: false },
        { ...repo("c"), file_count: 9, top_language: "go", overview_written: true },
        { ...repo("d"), file_count: 8, top_language: "go", overview_written: null },
      ],
    });
    await show();
    expect(screen.getByText("41 files, main language Go")).toBeTruthy();
    expect(screen.getByText("7 files")).toBeTruthy();
    expect(screen.queryByText(/^[89] files/)).toBeNull();
  });

  it("still counts an index whose re-sync failed as indexed", async () => {
    mocks.getWorkspace.mockResolvedValue({
      workspace_name: "estate",
      repos: [{ ...repo("a"), file_count: 10, index_behind: false }],
    });
    mocks.listJobs.mockResolvedValue([
      { id: "j", repository_id: "a", status: "failed", error_message: "boom" },
    ]);
    await show();
    expect(screen.getByText(/· all indexed and current$/)).toBeTruthy();
  });

  it("shows a failed index with its reason", async () => {
    mocks.getWorkspace.mockResolvedValue({ workspace_name: "estate", repos: [repo("a")] });
    mocks.listJobs.mockResolvedValue([
      { id: "j", repository_id: "a", status: "failed", error_message: "out of memory" },
    ]);
    await show();
    expect(screen.getByText("Index failed")).toBeTruthy();
    expect(screen.getByText(/The last index failed: out of memory/)).toBeTruthy();
  });
});
