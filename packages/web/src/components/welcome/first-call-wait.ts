import type { WorkspaceSetupResponse } from "@/lib/api/workspace";

/** Alias to the time of a member's first agent call. */
export type FirstCalls = Record<string, string>;

/** The setup with each shown member's first call filled in from `calls`. */
export function withFirstCalls(setup: WorkspaceSetupResponse, calls: FirstCalls): WorkspaceSetupResponse {
  const repos = setup.repos.map((r) =>
    r.status === "available" ? { ...r, first_call_at: r.first_call_at ?? calls[r.alias] ?? null } : r,
  );
  return { ...setup, repos };
}

/** What a page waiting for the first call asks for next; null when it is done.
 *
 *  Only the calls, until a member the page shows has one. A call to a member
 *  without a row reads the setup again, once per member (`reread`): the index
 *  that answered it may be readable by now. */
export function nextAsk(
  setup: WorkspaceSetupResponse | undefined,
  calls: FirstCalls,
  reread: ReadonlySet<string>,
): "calls" | "setup" | null {
  if (!setup) return null;
  const shown = withFirstCalls(setup, calls).repos.filter((r) => r.status === "available");
  if (shown.some((r) => r.first_call_at)) return null;
  const rows = new Set(shown.map((r) => r.alias));
  return Object.keys(calls).some((alias) => !rows.has(alias) && !reread.has(alias)) ? "setup" : "calls";
}
