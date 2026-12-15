// @vitest-environment jsdom

import React from "react";
import { SWRConfig } from "swr";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { SetupResponse } from "@/lib/api/setup";
import { doneFixture, setupFixture, stepFixture, stepsFixture } from "./setup-fixture";

const mocks = vi.hoisted(() => ({ getRepoSetup: vi.fn() }));

vi.mock("@/lib/api/setup", () => ({ getRepoSetup: mocks.getRepoSetup }));

import { SetupProgressMark, setupEntryRepoId, useSetupEntry } from "./setup-entry";

const repo = (id: string, status: string | null = null) =>
  ({ id, name: id, workspace_status: status }) as never;

function Entry({ activeRepoId }: { activeRepoId?: string }) {
  const { href, progress } = useSetupEntry([repo("r1")], activeRepoId);
  return (
    <a href={href}>
      Setup
      <SetupProgressMark progress={progress} />
    </a>
  );
}

function renderEntry(setup: SetupResponse | null, active = true) {
  if (setup) mocks.getRepoSetup.mockResolvedValue(setup);
  return render(
    <SWRConfig value={{ provider: () => new Map() }}>
      <Entry activeRepoId={active ? "r1" : undefined} />
    </SWRConfig>,
  );
}

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("Setup entry", () => {
  it("counts the served ladder's rungs done while one is open, and links to the repo's Setup", async () => {
    renderEntry(setupFixture({ setup: stepsFixture([], { rungs_done: [1, 3, 4, 5] }) }));
    const link = await screen.findByRole("link", { name: "Setup , 4 of 5 setup steps done" });
    expect(link.getAttribute("href")).toBe("/repos/r1/settings/setup");
    expect(link.textContent).toContain("4/5");
  });

  it("stays once every rung is done, with a quiet done state", async () => {
    renderEntry(doneFixture({ setup: stepsFixture([], { rungs_done: [1, 2, 3, 4, 5, 6, 7] }) }));
    expect(await screen.findByRole("link", { name: "Setup , Set up" })).toBeTruthy();
  });

  it("counts a rung a new step opens again as not done", async () => {
    const steps = [stepFixture("coverage_stale")];
    renderEntry(doneFixture({ setup: stepsFixture(steps, { rungs_done: [1, 2, 3, 4, 5], rungs_open: [4] }) }));
    expect(await screen.findByRole("link", { name: "Setup , 4 of 5 setup steps done" })).toBeTruthy();
  });

  it("shows no count while the setup steps could not be read", async () => {
    renderEntry(doneFixture());
    await waitFor(() => expect(mocks.getRepoSetup).toHaveBeenCalled());
    expect(screen.getByRole("link", { name: "Setup" })).toBeTruthy();
  });

  it("links to the workspace Setup and reads nothing with no indexed repo active", async () => {
    renderEntry(null, false);
    const link = screen.getByRole("link", { name: "Setup" });
    expect(link.getAttribute("href")).toBe("/settings/setup");
    await waitFor(() => expect(mocks.getRepoSetup).not.toHaveBeenCalled());
  });

  it("follows the active repo only once it has an index", () => {
    expect(setupEntryRepoId([repo("r1")], "r1")).toBe("r1");
    expect(setupEntryRepoId([repo("r1", "needs_index")], "r1")).toBeUndefined();
    expect(setupEntryRepoId([repo("ws:x")], "ws:x")).toBeUndefined();
    expect(setupEntryRepoId([repo("r1")], undefined)).toBeUndefined();
  });
});
