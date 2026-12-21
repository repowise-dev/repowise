// @vitest-environment jsdom

import React from "react";
import { cleanup, render, screen } from "@testing-library/react";
import { createTranslator } from "next-intl";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";

const mocks = vi.hoisted(() => ({
  getReposSummary: vi.fn(),
  listJobs: vi.fn(),
  getWorkspace: vi.fn(),
  redirect: vi.fn((path: string) => {
    throw new Error(`NEXT_REDIRECT:${path}`);
  }),
}));

vi.mock("@/lib/api/repos", () => ({
  getReposSummary: mocks.getReposSummary,
}));
vi.mock("@/lib/api/jobs", () => ({
  listJobs: mocks.listJobs,
}));
vi.mock("@/lib/api/workspace", () => ({
  getWorkspace: mocks.getWorkspace,
}));
vi.mock("next/navigation", () => ({
  redirect: mocks.redirect,
  useRouter: () => ({ refresh: vi.fn(), push: vi.fn() }),
}));
vi.mock("next-intl/server", () => ({
  getTranslations: async (namespace?: string) =>
    createTranslator({
      locale: "en",
      namespace: namespace as never,
      messages: enMessages as never,
    }),
}));
vi.mock("@/components/layout/page-shell", () => ({
  PageShell: ({ children }: { children?: React.ReactNode }) => (
    <div data-testid="page-shell">{children}</div>
  ),
}));

import DashboardPage from "./page";

describe("DashboardPage", () => {
  beforeEach(() => {
    mocks.getReposSummary.mockReset();
    mocks.listJobs.mockReset();
    mocks.getWorkspace.mockReset();
    mocks.redirect.mockClear();
  });

  afterEach(() => {
    cleanup();
  });

  it("renders the unreachable API error instead of EmptyReposState when getReposSummary rejects", async () => {
    mocks.getReposSummary.mockRejectedValue(new Error("connect ECONNREFUSED"));
    mocks.listJobs.mockRejectedValue(new Error("connect ECONNREFUSED"));
    mocks.getWorkspace.mockRejectedValue(new Error("connect ECONNREFUSED"));

    const element = await DashboardPage();
    render(element);

    expect(screen.getByText(enMessages.shell.cantReachApiTitle)).toBeTruthy();
    expect(screen.getByText(enMessages.shell.cantReachApiBody)).toBeTruthy();
    expect(screen.queryByText(enMessages.repos.empty.title)).toBeNull();
    expect(mocks.redirect).not.toHaveBeenCalled();
  });

  it("renders the unreachable API error when getReposSummary rejects even if workspace check succeeds", async () => {
    mocks.getReposSummary.mockRejectedValue(new Error("HTTP 503"));
    mocks.listJobs.mockResolvedValue([]);
    mocks.getWorkspace.mockResolvedValue({ is_workspace: false });

    const element = await DashboardPage();
    render(element);

    expect(screen.getByText(enMessages.shell.cantReachApiTitle)).toBeTruthy();
    expect(screen.getByText(enMessages.shell.cantReachApiBody)).toBeTruthy();
    expect(screen.queryByText(enMessages.repos.empty.title)).toBeNull();
    expect(mocks.redirect).not.toHaveBeenCalled();
  });

  it("renders EmptyReposState only when getReposSummary resolves with zero repos", async () => {
    mocks.getReposSummary.mockResolvedValue({ repos: [] });
    mocks.listJobs.mockResolvedValue([]);
    mocks.getWorkspace.mockResolvedValue({ is_workspace: false });

    const element = await DashboardPage();
    render(element);

    expect(screen.getByText(enMessages.repos.empty.title)).toBeTruthy();
    expect(screen.queryByText(enMessages.shell.cantReachApiTitle)).toBeNull();
    expect(mocks.redirect).not.toHaveBeenCalled();
  });
});
