import { describe, expect, it, vi } from "vitest";
import type { SetupResponse } from "@repowise-dev/types/generated/http";
import { agentMissing } from "../../src/core/agentMissing";

const NOW = Date.parse("2026-01-01T12:00:00Z");

function answer(state: "called" | "configured" | "none", ageSeconds: number, listed = true) {
  return {
    generated_at: new Date(NOW - ageSeconds * 1000).toISOString(),
    agents_available: listed,
    setup: { agent: { state } },
  } as unknown as SetupResponse;
}

function ask(answers: SetupResponse[], registersServer = false) {
  let i = 0;
  const readSetup = vi.fn(() => Promise.resolve(answers[Math.min(i++, answers.length - 1)]!));
  const missing = agentMissing({ registersServer, readSetup, wait: () => Promise.resolve(), now: () => NOW });
  return { missing, readSetup };
}

describe("agentMissing", () => {
  it("asks nothing in an editor that registers the server itself", async () => {
    const { missing, readSetup } = ask([answer("none", 1)], true);
    expect(await missing).toBe(false);
    expect(readSetup).not.toHaveBeenCalled();
  });

  it("is true once a fresh answer finds no agent, and false when one is configured or has called", async () => {
    expect(await ask([answer("none", 1)]).missing).toBe(true);
    expect(await ask([answer("configured", 1)]).missing).toBe(false);
    expect(await ask([answer("called", 1)]).missing).toBe(false);
  });

  it("waits for the rebuild when the answer is old, so an agent just connected is seen", async () => {
    const { missing, readSetup } = ask([answer("none", 120), answer("none", 120), answer("configured", 0)]);
    expect(await missing).toBe(false);
    expect(readSetup).toHaveBeenCalledTimes(3);
  });

  it("claims nothing when the agents could not be listed or no fresh answer comes", async () => {
    expect(await ask([answer("none", 1, false)]).missing).toBe(false);
    expect(await ask([answer("none", 120)]).missing).toBe(false);
  });
});
