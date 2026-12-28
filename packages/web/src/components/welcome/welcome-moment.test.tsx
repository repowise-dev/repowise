// @vitest-environment jsdom

import React, { StrictMode } from "react";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { sessionMomentTaken } from "@/lib/release-moment";
import { WelcomeMoment } from "./welcome-moment";

const mocks = vi.hoisted(() => ({
  search: "",
  welcomeSeen: {} as Record<string, string>,
  getRepoSetup: vi.fn(),
  getOnboardingState: vi.fn(),
  updateOnboardingState: vi.fn(),
  isWorkspace: false,
  getDeadCodeSummary: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(mocks.search),
}));
vi.mock("@/lib/api/setup", () => ({
  getRepoSetup: mocks.getRepoSetup,
  getOnboardingState: mocks.getOnboardingState,
  updateOnboardingState: mocks.updateOnboardingState,
}));
vi.mock("@/lib/api/workspace", () => ({ getWorkspace: async () => ({ is_workspace: mocks.isWorkspace }) }));
vi.mock("@/lib/api/meta", () => ({ getMetaVersion: async () => ({ server_version: "0.59.0" }) }));
vi.mock("@/lib/api/dead-code", () => ({ getDeadCodeSummary: mocks.getDeadCodeSummary }));
vi.mock("@/lib/api/blast-radius", () => ({ analyzeBlastRadius: async () => Promise.reject(new Error("x")) }));
vi.mock("@/lib/api/code-health", () => ({ getHealthCoverage: async () => Promise.reject(new Error("x")) }));
vi.mock("@/lib/api/stats", () => ({ getStatsHighlights: async () => Promise.reject(new Error("x")) }));
// The dialog itself is covered in welcome-dialog.test.tsx.
vi.mock("./welcome-dialog", () => ({
  WelcomeDialog: ({ open, startAt, lenses }: { open: boolean; startAt: string; lenses: { key: string }[] }) =>
    open ? <div role="dialog" data-lenses={lenses.map((l) => l.key).join(" ")}>welcome from {startAt}</div> : null,
}));

const FIGURES = { health: null, decisionsToReview: null, docPages: 10, coveragePct: null };

function renderMoment() {
  render(
    <StrictMode>
      <WelcomeMoment repoId="r1" repoName="orbit-api" fileCount={12} figures={FIGURES} hotspotPath={null} />
    </StrictMode>,
  );
}

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  mocks.search = "";
  mocks.welcomeSeen = {};
  mocks.isWorkspace = false;
  mocks.getOnboardingState.mockImplementation(async () => ({
    welcome_seen: mocks.welcomeSeen, hints_enabled: true, signed_in: false,
  }));
  // A cold Setup read that has not answered: the welcome never waits for it.
  mocks.getRepoSetup.mockReturnValue(new Promise(() => {}));
  mocks.updateOnboardingState.mockResolvedValue({});
  mocks.getDeadCodeSummary.mockRejectedValue(new Error("x"));
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("WelcomeMoment", () => {
  it("opens once for a new browser and records the repo, the version and the session", async () => {
    renderMoment();
    await screen.findByRole("dialog");
    expect(mocks.updateOnboardingState).toHaveBeenCalledTimes(1);
    expect(mocks.updateOnboardingState).toHaveBeenCalledWith({ welcome_seen_repo: "r1" });
    expect(window.localStorage.getItem("repowise:last-seen-server-version")).toBe("0.59.0");
    expect(sessionMomentTaken()).toBe(true);
  });

  it.each([[0, "deadCode docs"], [3, "docs"]])(
    "says no file is unreachable only when none needs a look (%i)",
    async (need_a_look, lenses) => {
      mocks.getDeadCodeSummary.mockResolvedValue({
        analyzed_at: "2026-12-28T00:00:00Z", total_findings: 0, need_a_look, by_kind: {}, safe_to_delete_count: 0,
      });
      renderMoment();
      expect((await screen.findByRole("dialog")).dataset.lenses).toBe(lenses);
    },
  );

  it("stays shut for an existing user", async () => {
    window.localStorage.setItem("repowise:last-seen-server-version", "0.58.0");
    renderMoment();
    await waitFor(() => expect(mocks.getOnboardingState).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 0));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(mocks.updateOnboardingState).not.toHaveBeenCalled();
  });

  it("replays on demand with ?tour=1 without stamping a repo already seen", async () => {
    window.localStorage.setItem("repowise:last-seen-server-version", "0.58.0");
    mocks.search = "tour=1";
    mocks.welcomeSeen = { r1: "2026-10-20T00:00:00Z" };
    renderMoment();
    await screen.findByRole("dialog");
    expect(mocks.updateOnboardingState).not.toHaveBeenCalled();
    expect(window.localStorage.getItem("repowise:last-seen-server-version")).toBe("0.58.0");
    expect(sessionMomentTaken()).toBe(false);
  });

  it("opens on the agent step with ?tour=agent", async () => {
    mocks.search = "tour=agent";
    renderMoment();
    expect((await screen.findByRole("dialog")).textContent).toBe("welcome from agent");
  });

  it("leaves a workspace member to the workspace's own welcome, but still replays on request", async () => {
    mocks.isWorkspace = true;
    renderMoment();
    await waitFor(() => expect(mocks.getOnboardingState).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 0));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(mocks.updateOnboardingState).not.toHaveBeenCalled();
    expect(sessionMomentTaken()).toBe(false);
    cleanup();

    mocks.search = "tour=1";
    renderMoment();
    await screen.findByRole("dialog");
  });
});
