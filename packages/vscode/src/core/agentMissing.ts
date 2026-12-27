import type { SetupResponse } from "@repowise-dev/types/generated/http";

/** The server rebuilds its setup answer once it is this old, and serves the old one meanwhile. */
const FRESH_MS = 60_000;
const RETRY_MS = 3_000;
const RETRIES = 10;

export interface AgentMissingDeps {
  /** The editor registers the MCP server itself, so there is nothing to ask. */
  registersServer: boolean;
  readSetup: () => Promise<SetupResponse>;
  wait: (ms: number) => Promise<void>;
  now: () => number;
}

/**
 * Whether no agent is set up to read this index: none has called it, and none
 * names the server in its config. False while that is not known.
 *
 * An agent connected a moment ago is missing from an old answer, so "none" is
 * only believed from a fresh one.
 */
export async function agentMissing({
  registersServer,
  readSetup,
  wait,
  now,
}: AgentMissingDeps): Promise<boolean> {
  if (registersServer) return false;
  for (let attempt = 0; attempt <= RETRIES; attempt++) {
    if (attempt > 0) await wait(RETRY_MS);
    const setup = await readSetup();
    if (!setup.agents_available || setup.setup?.agent?.state !== "none") return false;
    if (now() - Date.parse(setup.generated_at) < FRESH_MS) return true;
  }
  return false;
}
