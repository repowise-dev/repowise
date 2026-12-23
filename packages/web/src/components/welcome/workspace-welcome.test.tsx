// @vitest-environment jsdom

import React from "react";
import { SWRConfig } from "swr";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { lowestHealthStat, lowestRepoHealth } from "@repowise-dev/ui/workspace/workspace-overview";
import { sessionMomentTaken } from "@/lib/release-moment";

const mocks = vi.hoisted(() => ({
  search: "",
  welcomeSeen: {} as Record<string, string>,
  updateOnboardingState: vi.fn(),
  getWorkspaceSetup: vi.fn(),
  getWorkspaceFirstCalls: vi.fn(),
}));

vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams(mocks.search) }));
vi.mock("next/link", () => ({
  default: ({ children, href, onClick }: { children: React.ReactNode; href: string; onClick?: () => void }) => (
    <a
      href={href}
      onClick={(e) => {
        e.preventDefault();
        onClick?.();
      }}
    >
      {children}
    </a>
  ),
}));
vi.mock("@/lib/api/setup", () => ({
  getOnboardingState: async () => ({ welcome_seen: mocks.welcomeSeen, hints_enabled: true, signed_in: false }),
  updateOnboardingState: mocks.updateOnboardingState,
  // welcome-dialog imports these for the repo welcome.
  getRepoSetup: vi.fn(),
  connectSetupAgent: vi.fn(),
  setSetupHook: vi.fn(),
}));
vi.mock("@/lib/api/workspace", () => ({
  getWorkspaceSetup: mocks.getWorkspaceSetup,
  getWorkspaceFirstCalls: mocks.getWorkspaceFirstCalls,
}));
vi.mock("@/lib/api/meta", () => ({ getMetaVersion: async () => ({ server_version: "0.62.0" }) }));

import {
  WORKSPACE_WELCOME_KEY,
  WorkspaceWelcomeDialog,
  WorkspaceWelcomeMoment,
  firstWorkspaceCall,
  type WorkspaceWelcomeFacts,
} from "./workspace-welcome";
import { FIRST_CALL_POLL_MS } from "./welcome-dialog";

const FACTS: WorkspaceWelcomeFacts = {
  name: "acme",
  repoCount: 3,
  fileCount: 2911,
  contractLinks: 18,
  topCoChange: { a: "web-checkout", b: "payments-api", sessions: 41 },
  lowest: { name: "ledger-worker", value: "5.2" },
  notIndexed: ["notifications-svc"],
  members: ["payments-api", "web-checkout", "ledger-worker"],
};

const member = (alias: string, first_call_at: string | null) => ({
  alias,
  path: alias,
  repo_id: alias,
  status: "available" as const,
  first_call_at,
});

function wrap(node: React.ReactNode) {
  return render(<SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>{node}</SWRConfig>);
}

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  mocks.search = "";
  mocks.welcomeSeen = {};
  mocks.updateOnboardingState.mockResolvedValue({});
  mocks.getWorkspaceSetup.mockResolvedValue({ repos: [member("payments-api", null)], essentials_done: 0, open: 0 });
  mocks.getWorkspaceFirstCalls.mockResolvedValue({});
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("WorkspaceWelcomeMoment", () => {
  it("opens once for a new browser and stamps the workspace, not a repo", async () => {
    wrap(<WorkspaceWelcomeMoment facts={FACTS} />);
    expect(await screen.findByRole("heading", { name: "We mapped 3 repos in acme" })).toBeTruthy();
    expect(mocks.updateOnboardingState).toHaveBeenCalledWith({ welcome_seen_repo: WORKSPACE_WELCOME_KEY });
    expect(sessionMomentTaken()).toBe(true);
  });

  it("stays shut once seen on this machine", async () => {
    mocks.welcomeSeen = { [WORKSPACE_WELCOME_KEY]: "2026-11-19T00:00:00Z" };
    wrap(<WorkspaceWelcomeMoment facts={FACTS} />);
    await new Promise((r) => setTimeout(r, 0));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(mocks.updateOnboardingState).not.toHaveBeenCalled();
  });
});

describe("WorkspaceWelcomeDialog", () => {
  it("shows cross-repo cards, then the members waiting, then the cross-repo question", async () => {
    wrap(<WorkspaceWelcomeDialog open onOpenChange={vi.fn()} facts={FACTS} />);
    expect(screen.getByText("Contracts")).toBeTruthy();
    expect(screen.getByText(/changed together/).textContent).toBe("web-checkout and payments-api changed together.");
    expect(screen.getByText("work sessions")).toBeTruthy();
    expect(screen.getByText(/the lowest of 3 indexed/)).toBeTruthy();
    expect(screen.getByText(/Contracts that touch it are not seen yet/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Next: your agent" }));
    expect(screen.getByText("One workspace server answers about every repo in it.")).toBeTruthy();
    expect(await screen.findByText("payments-api")).toBeTruthy();
    expect(screen.getByText("Waiting for its first call")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Next: ask it" }));
    expect(screen.getByText(/It asks across these repos/)).toBeTruthy();
    expect(
      screen.getByText(/show me how payments-api, web-checkout and ledger-worker depend on each other/),
    ).toBeTruthy();
    expect(screen.getByRole("link", { name: "Finish in Setup" }).getAttribute("href")).toBe("/workspace/setup");
  });

  it("prints the lowest member's health as the overview ribbon does", () => {
    // 7.87 rounds to 7.9 but floors to 7.8; the card and the ribbon read one figure.
    const low = lowestRepoHealth([
      { name: "ledger-worker", health: 7.87 },
      { name: "payments-api", health: 8.4 },
    ]);
    const ribbon = lowestHealthStat(low, { label: "", sub: () => "", none: "" });
    wrap(
      <WorkspaceWelcomeDialog
        open
        onOpenChange={vi.fn()}
        facts={{ ...FACTS, lowest: low && { name: low.name, value: low.mark.value } }}
      />,
    );
    expect(ribbon.value).toBe("7.8");
    expect(screen.getByText(ribbon.value)).toBeTruthy();
    expect(screen.queryByText("7.9")).toBeNull();
  });

  it("asks only for the first calls while step 2 waits, until one lands", async () => {
    vi.useFakeTimers();
    try {
      wrap(<WorkspaceWelcomeDialog open onOpenChange={vi.fn()} facts={FACTS} />);
      fireEvent.click(screen.getByRole("button", { name: "Next: your agent" }));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10);
      });
      const poll = () =>
        act(async () => {
          await vi.advanceTimersByTimeAsync(FIRST_CALL_POLL_MS + 50);
        });
      await poll();
      // Once on open, once from the poll.
      expect(mocks.getWorkspaceFirstCalls).toHaveBeenCalledTimes(2);
      expect(screen.getByText("Waiting for its first call")).toBeTruthy();

      mocks.getWorkspaceFirstCalls.mockResolvedValue({ "payments-api": "2026-11-20T10:00:00Z" });
      await poll();
      expect(screen.getByText(/^First call /)).toBeTruthy();
      expect(screen.queryByText("Waiting for its first call")).toBeNull();

      await poll();
      await poll();
      expect(mocks.getWorkspaceFirstCalls).toHaveBeenCalledTimes(3);
      expect(mocks.getWorkspaceSetup).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps waiting when only a member it cannot show was called", async () => {
    vi.useFakeTimers();
    try {
      mocks.getWorkspaceSetup.mockResolvedValue({
        repos: [member("payments-api", null), { ...member("ledger-worker", null), status: "unavailable" as const }],
        essentials_done: 0,
        open: 0,
      });
      mocks.getWorkspaceFirstCalls.mockResolvedValue({ "ledger-worker": "2026-11-20T10:00:00Z" });
      wrap(<WorkspaceWelcomeDialog open onOpenChange={vi.fn()} facts={FACTS} />);
      fireEvent.click(screen.getByRole("button", { name: "Next: your agent" }));
      for (const ms of [10, FIRST_CALL_POLL_MS + 50, FIRST_CALL_POLL_MS + 50]) {
        await act(async () => {
          await vi.advanceTimersByTimeAsync(ms);
        });
      }
      expect(screen.getByText("Waiting for its first call")).toBeTruthy();
      expect(mocks.getWorkspaceFirstCalls).toHaveBeenCalledTimes(3);
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows a member that becomes readable during the wait", async () => {
    vi.useFakeTimers();
    try {
      const setup = (status: "available" | "unavailable") => ({
        repos: [{ ...member("payments-api", null), status }],
        essentials_done: 0,
        open: 0,
      });
      mocks.getWorkspaceSetup.mockResolvedValue(setup("unavailable"));
      wrap(<WorkspaceWelcomeDialog open onOpenChange={vi.fn()} facts={FACTS} />);
      fireEvent.click(screen.getByRole("button", { name: "Next: your agent" }));
      const wait = (ms: number) =>
        act(async () => {
          await vi.advanceTimersByTimeAsync(ms);
        });
      await wait(10);
      mocks.getWorkspaceSetup.mockResolvedValue(setup("available"));
      mocks.getWorkspaceFirstCalls.mockResolvedValue({ "payments-api": "2026-11-20T10:00:00Z" });
      await wait(FIRST_CALL_POLL_MS + 50);
      expect(screen.getByText(/^First call /)).toBeTruthy();
      expect(mocks.getWorkspaceSetup).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("looks once more for the missing rows when another member's call ends the wait", async () => {
    vi.useFakeTimers();
    try {
      const setup = (status: "available" | "unavailable") => ({
        repos: [member("payments-api", null), { ...member("web-checkout", null), status }],
        essentials_done: 0,
        open: 0,
      });
      mocks.getWorkspaceSetup.mockResolvedValue(setup("unavailable"));
      render(
        <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 60_000 }}>
          <WorkspaceWelcomeDialog open onOpenChange={vi.fn()} facts={FACTS} />
        </SWRConfig>,
      );
      fireEvent.click(screen.getByRole("button", { name: "Next: your agent" }));
      const wait = (ms: number) =>
        act(async () => {
          await vi.advanceTimersByTimeAsync(ms);
        });
      await wait(10);
      expect(screen.queryByText("web-checkout")).toBeNull();
      mocks.getWorkspaceSetup.mockResolvedValue(setup("available"));
      mocks.getWorkspaceFirstCalls.mockResolvedValue({ "payments-api": "2026-11-20T10:00:00Z" });
      await wait(FIRST_CALL_POLL_MS + 50);
      await wait(50);
      expect(screen.getByText("web-checkout")).toBeTruthy();
      await wait(FIRST_CALL_POLL_MS * 10);
      expect(mocks.getWorkspaceSetup).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps asking after a failed answer, at its own pace under the app's request sharing", async () => {
    vi.useFakeTimers();
    try {
      mocks.getWorkspaceFirstCalls.mockRejectedValueOnce(new Error("busy"));
      render(
        <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 60_000 }}>
          <WorkspaceWelcomeDialog open onOpenChange={vi.fn()} facts={FACTS} />
        </SWRConfig>,
      );
      fireEvent.click(screen.getByRole("button", { name: "Next: your agent" }));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10);
      });
      expect(screen.getByText("Waiting for its first call")).toBeTruthy();
      mocks.getWorkspaceFirstCalls.mockResolvedValue({ "payments-api": "2026-11-20T10:00:00Z" });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(FIRST_CALL_POLL_MS + 50);
      });
      expect(screen.getByText(/^First call /)).toBeTruthy();
    } finally {
      vi.useRealTimers();
    }
  });

  it("finds the first call across members", () => {
    expect(firstWorkspaceCall(null)).toBeNull();
    expect(
      firstWorkspaceCall({
        repos: [member("a", "2026-11-20T11:00:00Z"), member("b", "2026-11-20T09:00:00Z"), member("c", null)],
        essentials_done: 0,
        open: 0,
      }),
    ).toBe("2026-11-20T09:00:00Z");
  });
});
