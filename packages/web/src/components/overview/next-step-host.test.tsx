// @vitest-environment jsdom

import React from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ActionsSetup } from "@repowise-dev/types/actions";
import type { SetupResponse } from "@/lib/api/setup";
import { setupFixture, stepsFixture } from "@/components/setup/setup-fixture";
import { NextStepHost } from "./next-step-host";

const read = vi.hoisted(() => ({ data: undefined as SetupResponse | undefined }));
vi.mock("@/components/setup/use-setup", () => ({ useSetupData: () => ({ data: read.data }) }));
vi.mock("next/link", () => ({
  default: ({ href, children }: { href: string; children: React.ReactNode }) => <a href={href}>{children}</a>,
}));

const writeText = vi.fn().mockResolvedValue(undefined);

function firstSetup(agent: ActionsSetup["agent"], syncOpen = false) {
  return {
    setup: { agent, agent_calls: 0, rungs_done: [], rungs_open: [] } as unknown as ActionsSetup,
    syncOpen,
    indexUpToDate: true,
  };
}

beforeEach(() => {
  read.data = undefined;
  Object.assign(navigator, { clipboard: { writeText } });
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

async function copied(): Promise<string> {
  fireEvent.click(screen.getByRole("button", { name: "Copy prompt" }));
  await waitFor(() => expect(writeText).toHaveBeenCalled());
  return writeText.mock.calls[0]![0] as string;
}

describe("NextStepHost", () => {
  it("shows the step from the page's own read while Setup is still loading, with the prompt on it", async () => {
    render(<NextStepHost repoId="r1" repoName="orbit" first={firstSetup({ state: "none" })} />);
    expect(screen.getByRole("heading", { name: "Connect your agent" })).toBeTruthy();
    expect(await copied()).toContain("repowise agents add");
  });

  it("says nothing about installed agents before Setup has listed them, then names the one here", async () => {
    const first = firstSetup({ state: "none" });
    const { rerender } = render(<NextStepHost repoId="r1" repoName="orbit" first={first} />);
    const early = await copied();
    expect(early).toContain("`repowise agents add`");
    expect(early).not.toContain("No coding agent");

    writeText.mockClear();
    const known = setupFixture({ setup: stepsFixture([], { agent: { state: "none" } }) });
    read.data = {
      ...known,
      agents: (known.agents ?? []).map((a) => ({ ...a, connected: false, installed: a.id === "cursor" })),
    };
    rerender(<NextStepHost repoId="r1" repoName="orbit" first={first} />);
    expect(screen.getByRole("heading", { name: "Connect your agent" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Cop(y prompt|ied)/ }));
    await waitFor(() => expect(writeText.mock.calls[0]?.[0]).toContain("Cursor is installed but not connected"));
  });

  it("keeps the first paint's choice when Setup reads the hook as off but lists no sync step", () => {
    const first = firstSetup({ state: "called" });
    const { container, rerender } = render(<NextStepHost repoId="r1" repoName="orbit" first={first} />);
    read.data = setupFixture({
      sync: { installed: false, detail: "" },
      setup: stepsFixture([], { agent: { state: "called" } }),
    });
    rerender(<NextStepHost repoId="r1" repoName="orbit" first={first} />);
    expect(container.textContent).toBe("");
  });

  it("leaves the place empty from the start when both steps are done", () => {
    const { container } = render(
      <NextStepHost repoId="r1" repoName="orbit" first={firstSetup({ state: "called" })} />,
    );
    expect(container.textContent).toBe("");
  });

  it("hands a connected agent its first question about the busiest file", async () => {
    read.data = setupFixture({
      setup: stepsFixture([], { agent: { state: "configured", configured: ["claude-code"] } }),
    });
    render(<NextStepHost repoId="r1" repoName="orbit" hotspotPath="src/app.py" />);
    expect(screen.getByRole("heading", { name: "Ask your agent about this repo" })).toBeTruthy();
    expect(await copied()).toContain("src/app.py");
  });

  it("waits when neither read can say", () => {
    const { container } = render(<NextStepHost repoId="r1" repoName="orbit" />);
    expect(container.textContent).toBe("");
  });
});
