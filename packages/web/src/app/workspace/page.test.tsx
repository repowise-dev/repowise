// @vitest-environment jsdom
import { cleanup, render } from "@testing-library/react";
import { createTranslator } from "next-intl";
import { afterEach, describe, expect, it, vi } from "vitest";
import messages from "../../../messages/en.json";
import type { WorkspaceWelcomeFacts } from "@/components/welcome/workspace-welcome";

const mocks = vi.hoisted(() => ({
  getWorkspace: vi.fn(),
  welcome: vi.fn(),
}));

vi.mock("@/lib/api/workspace", () => ({
  getWorkspace: mocks.getWorkspace,
  getWorkspaceCoChanges: async () => null,
}));
vi.mock("@/lib/api/actions", () => ({ getWorkspaceActions: async () => null }));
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
});
