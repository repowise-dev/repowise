// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { createTranslator } from "next-intl";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiClientError } from "@/lib/api/client";
import messages from "../../../messages/en.json";
import type { WorkspaceWelcomeFacts } from "@/components/welcome/workspace-welcome";

const mocks = vi.hoisted(() => ({
  getWorkspace: vi.fn(),
  getWorkspaceCoChanges: vi.fn(),
  getWorkspaceActions: vi.fn(),
  listJobs: vi.fn(),
  welcome: vi.fn(),
}));

vi.mock("@/lib/api/workspace", () => ({
  getWorkspace: mocks.getWorkspace,
  getWorkspaceCoChanges: mocks.getWorkspaceCoChanges,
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
vi.mock("./sync-buttons", () => ({ SyncButton: () => null, RemoveWorkspaceRepoButton: () => null }));
vi.mock("./workspace-next-actions-panel", () => ({ WorkspaceNextActionsPanel: () => null }));

import WorkspaceDashboardPage from "./page";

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
  mocks.listJobs.mockResolvedValue([]);
});

describe("the workspace page", () => {
  it("names the lowest-health repo from the attention order, not the display sort", async () => {
    mocks.getWorkspace.mockResolvedValue({
      workspace_name: "estate",
      repos: [repo("zeta"), repo("alpha")],
    });
    render(await WorkspaceDashboardPage());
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
    render(await WorkspaceDashboardPage());
    expect(screen.getByText("No repositories added yet")).toBeTruthy();
  });

  it("says recommendations failed to load rather than leaving the section out", async () => {
    mocks.getWorkspace.mockResolvedValue({ workspace_name: "estate", repos: [repo("a")] });
    mocks.getWorkspaceActions.mockRejectedValue(new ApiClientError(500, "boom"));
    mocks.getWorkspaceCoChanges.mockRejectedValue(new ApiClientError(500, "boom"));
    render(await WorkspaceDashboardPage());
    expect(screen.getByText("Couldn't load recommendations.")).toBeTruthy();
    expect(screen.getByText("Couldn't load co-changes.")).toBeTruthy();
  });

  it("leaves a section out when the server is too old to serve it", async () => {
    mocks.getWorkspace.mockResolvedValue({ workspace_name: "estate", repos: [repo("a")] });
    mocks.getWorkspaceActions.mockRejectedValue(new ApiClientError(404, "no route"));
    render(await WorkspaceDashboardPage());
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("names an index behind its checkout, and claims current only for what was compared", async () => {
    mocks.getWorkspace.mockResolvedValue({
      workspace_name: "estate",
      repos: [{ ...repo("a"), index_behind: true }, { ...repo("b"), index_behind: false }],
    });
    render(await WorkspaceDashboardPage());
    expect(screen.getByText(/1 index is behind its checkout \(a\)/)).toBeTruthy();
    expect(screen.getByText("Index behind HEAD")).toBeTruthy();
    expect(screen.getByText(/· 1 index behind its checkout$/)).toBeTruthy();
    cleanup();

    // Not compared: indexed, but never called current, and no alarm either.
    mocks.getWorkspace.mockResolvedValue({ workspace_name: "estate", repos: [repo("a")] });
    render(await WorkspaceDashboardPage());
    expect(screen.getByText("Workspace · 1 repository · 1 file · all indexed")).toBeTruthy();
    expect(screen.queryByRole("status")).toBeNull();
    cleanup();

    mocks.getWorkspace.mockResolvedValue({
      workspace_name: "estate",
      repos: [{ ...repo("a"), index_behind: false }],
    });
    render(await WorkspaceDashboardPage());
    expect(screen.getByText(/· all indexed and current$/)).toBeTruthy();
  });

  it("opens in triage order: status, figures, Do next, repositories, connections, details", async () => {
    mocks.getWorkspace.mockResolvedValue({
      workspace_name: "estate",
      workspace_root: "/home/me/estate",
      repos: [repo("a")],
      contract_summary: { total_contracts: 4, total_links: 2, by_type: { http: 4 } },
    });
    mocks.getWorkspaceCoChanges.mockResolvedValue({ co_changes: [], total: 0, total_mined: 0 });
    const { container } = render(await WorkspaceDashboardPage());
    const headings = [...container.querySelectorAll("h2")].map((h) => h.textContent);
    expect(headings).toEqual(["Repositories", "Connections", "Workspace details"]);
    // The root path is there, behind a deliberate click.
    expect(container.querySelector("details summary")?.textContent).toBe(
      "Show the workspace root path",
    );
  });

  it("counts only links between repositories where it says so", async () => {
    mocks.getWorkspace.mockResolvedValue({
      workspace_name: "estate",
      repos: [repo("a")],
      contract_summary: { total_contracts: 40, total_links: 23, links_between_repos: 1, by_type: { http: 40 } },
    });
    mocks.getWorkspaceCoChanges.mockResolvedValue({ co_changes: [], total: 0, total_mined: 0 });
    render(await WorkspaceDashboardPage());
    expect(screen.getByText(/1 link matches a provider in one repository to a consumer in another/)).toBeTruthy();
    expect(screen.queryByText(/23/)).toBeNull();
  });

  it("still counts an index whose re-sync failed as indexed", async () => {
    mocks.getWorkspace.mockResolvedValue({
      workspace_name: "estate",
      repos: [{ ...repo("a"), file_count: 10, index_behind: false }],
    });
    mocks.listJobs.mockResolvedValue([
      { id: "j", repository_id: "a", status: "failed", error_message: "boom" },
    ]);
    render(await WorkspaceDashboardPage());
    expect(screen.getByText(/· all indexed and current$/)).toBeTruthy();
  });

  it("shows a failed index with its reason", async () => {
    mocks.getWorkspace.mockResolvedValue({ workspace_name: "estate", repos: [repo("a")] });
    mocks.listJobs.mockResolvedValue([
      { id: "j", repository_id: "a", status: "failed", error_message: "out of memory" },
    ]);
    render(await WorkspaceDashboardPage());
    expect(screen.getByText("Index failed")).toBeTruthy();
    expect(screen.getByText(/The last index failed: out of memory/)).toBeTruthy();
  });
});
