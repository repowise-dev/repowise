import { describe, expect, it } from "vitest";
import type { WorkspaceSetupResponse } from "@/lib/api/workspace";
import { nextAsk, withFirstCalls } from "./first-call-wait";

const AT = "2026-11-20T10:00:00Z";
type Row = [alias: string, status: "available" | "unavailable" | "not_indexed", first?: string];
const setup = (...rows: Row[]): WorkspaceSetupResponse => ({
  repos: rows.map(([alias, status, first]) => ({ alias, path: alias, repo_id: alias, status, first_call_at: first ?? null })),
  essentials_done: 0,
  open: 0,
});

describe("nextAsk", () => {
  it.each([
    ["the setup is not read yet", undefined, { api: AT }, [], null],
    ["no rows", setup(), {}, [], "calls"],
    ["no call yet", setup(["api", "available"]), {}, [], "calls"],
    ["no call yet beside an unreadable member", setup(["api", "available"], ["web", "unavailable"]), {}, [], "calls"],
    ["no member is readable", setup(["web", "unavailable"], ["job", "not_indexed"]), {}, [], "calls"],
    ["a call arrives", setup(["api", "available"]), { api: AT }, [], null],
    ["the setup already holds a call", setup(["api", "available", AT]), {}, [], null],
    ["a call to a member without a row", setup(["api", "available"], ["web", "unavailable"]), { web: AT }, [], "setup"],
    ["that member after the setup was read again", setup(["web", "unavailable"]), { web: AT }, ["web"], "calls"],
    ["the late member has its row", setup(["web", "available"]), { web: AT }, ["web"], null],
    ["a second late member", setup(["web", "unavailable"], ["job", "unavailable"]), { web: AT, job: AT }, ["web"], "setup"],
    ["a shown call beside a member without a row", setup(["api", "available"], ["web", "unavailable"]), { api: AT, web: AT }, [], null],
  ] as const)("%s", (_case, read, calls, reread, expected) => {
    expect(nextAsk(read, calls, new Set(reread))).toBe(expected);
  });

  it("fills in the calls of shown members only", () => {
    const { repos } = withFirstCalls(setup(["api", "available"], ["web", "unavailable"]), { api: AT, web: AT });
    expect(repos.map((r) => r.first_call_at)).toEqual([AT, null]);
  });
});
