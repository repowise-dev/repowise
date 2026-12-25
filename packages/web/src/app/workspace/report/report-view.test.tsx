// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";
import { SWRConfig } from "swr";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { WorkspaceRepoEntry } from "@repowise-dev/api-client/types";
import type { WorkspaceBriefingResponse } from "@repowise-dev/api-client/workspace";
import type { WorkspaceActionsResponse } from "@repowise-dev/types/actions";
import messages from "../../../../messages/en.json";

const mocks = vi.hoisted(() => ({ getWorkspaceBriefing: vi.fn(), listChanges: vi.fn() }));
vi.mock("@/lib/api/workspace", () => ({ getWorkspaceBriefing: mocks.getWorkspaceBriefing }));
vi.mock("@/lib/api/changes", () => ({ listChanges: mocks.listChanges }));

import { WorkspaceReport } from "./report-view";

const repo = (alias: string, extra: Partial<WorkspaceRepoEntry> = {}) =>
  ({ alias, repo_id: `${alias}-id`, health_score: 80, health_week_ago: null, ...extra }) as WorkspaceRepoEntry;

const facts = (alias: string, changes: number, summaries = changes) => ({
  alias,
  purpose: "",
  changes,
  summaries,
  history_from: null,
});

const written: WorkspaceBriefingResponse = {
  window: { kind: "7d", since: "2026-12-10T00:00:00Z", until: "2026-12-17T00:00:00Z", cursor: null, history_reset: false },
  repos: [facts("web", 3), facts("api", 2, 1)],
  links: [{ source: "web", target: "api", kind: "http", count: 4, same_name: false }],
  unread: [],
  overview: "x",
  changed: [
    {
      title: "Carts can be saved",
      detail: "d",
      changes: [
        { repo: "web", id: "pr-9", ref: "#9", title: "Save carts" },
        { repo: "api", id: "pr-4", ref: "#4", title: "Store carts" },
      ],
    },
  ],
  prose_status: "ready",
};

const actions = {
  repos: [
    {
      alias: "api",
      repo_id: "api-id",
      status: "available",
      reason: "",
      owners: { "src/a.py": "Ada" },
      horizons: {
        week: {
          actions: [
            {
              id: "x",
              title: "Break up `run`",
              impact: "It has many paths; easier to read.",
              surface: "findings",
              target: { kind: "file", path: "src/a.py", symbol: null },
              evidence_ids: [],
            },
          ],
          total: 1,
          hidden: 0,
          by_tier: { act_now: 0, plan: 1 },
        },
      },
    },
  ],
  cross_repo: [],
} as unknown as WorkspaceActionsResponse;

const READ = { addresses: 0, topics: 0, routes: 0, files: [] };

function show(props: Partial<Parameters<typeof WorkspaceReport>[0]> = {}) {
  const briefing = "briefing" in props ? props.briefing : written;
  mocks.getWorkspaceBriefing.mockImplementation(() =>
    briefing ? Promise.resolve(briefing) : Promise.reject(new Error("down")),
  );
  return render(
    <SWRConfig value={{ provider: () => new Map(), shouldRetryOnError: false }}>
      <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
        <WorkspaceReport
          name="Shop"
          repos={[repo("web"), repo("api")]}
          unread={READ}
          briefing={briefing}
          actions={actions}
          {...props}
        />
      </NextIntlClientProvider>
    </SWRConfig>,
  );
}

afterEach(cleanup);
beforeEach(() => {
  mocks.listChanges.mockReset().mockResolvedValue({ items: [], total: 0 });
});

const text = () => document.body.textContent!;

describe("the workspace report", () => {
  it("copies what the page says as a message", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    show();
    fireEvent.click(screen.getByRole("button", { name: "Copy as message" }));
    await screen.findByRole("button", { name: "Copied" });
    const message = writeText.mock.calls[0]![0] as string;
    expect(message.split("\n").slice(1)).toEqual([
      "All 2 repositories are in good health. One piece of work touched more than one repository in the 7 days to Dec 17, 2026.",
      "",
      "What changed:",
      "- Carts can be saved (web, api)",
      "",
      "Next:",
      "1. Break up run (api · Owner: Ada)",
    ]);
    expect(message.split("\n")[0]).toMatch(/^Shop, December 10\D+17, 2026$/);
  });

  it("says when copying is refused", async () => {
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: vi.fn().mockRejectedValue(new Error("denied")) },
      configurable: true,
    });
    show();
    fireEvent.click(screen.getByRole("button", { name: "Copy link" }));
    await screen.findByRole("button", { name: "Could not copy" });
  });

  it("compares with a week ago only where there is a value to compare", () => {
    show({ repos: [repo("web", { health_week_ago: 74 }), repo("api")] });
    expect(screen.getByText("7.4 a week ago")).toBeTruthy();
    expect(screen.queryByText("same as a week ago")).toBeNull();
  });

  it("names what it could not see", () => {
    show({ briefing: { ...written, unread: ["docs"] }, unread: { ...READ, addresses: 20, files: [{ alias: "api", count: 3 }] } });
    expect(text()).toContain("Not read, so not in this report: docs.");
    expect(text()).toContain("in a way we could not read: api (3)");
    expect(text()).toContain("20 calls have an address we could not read");
    expect(text()).toContain("1 of 5 changes have no written summary");
  });

  it("says every repository was read only when nothing was left unread", () => {
    const whole = { ...written, repos: [facts("web", 3), facts("api", 2)] };
    show({ briefing: whole });
    expect(text()).toContain("Every repository was read.");
    cleanup();
    show({ briefing: whole, unread: { ...READ, topics: 2 } });
    expect(text()).toContain("2 uses of a message queue have names we could not read.");
    expect(text()).not.toContain("Every repository was read.");
    cleanup();
    show({ briefing: whole, unread: { ...READ, routes: 1 } });
    expect(text()).toContain("1 route has a path we could not read.");
    expect(text()).not.toContain("Every repository was read.");
  });

  it("lists changes by repository, with no count of shared work, when nothing is written", async () => {
    show({ briefing: { ...written, changed: null, prose_status: "off" } });
    expect(screen.getByRole("link", { name: "3 changes" })).toBeTruthy();
    expect(text()).toContain("5 changes were merged in the 7 days to Dec 17, 2026.");
    expect(text()).not.toContain("shared work");
    await waitFor(() => expect(mocks.listChanges).toHaveBeenCalled());
  });

  it("does not call repositories clear that were never checked", () => {
    const none = {
      repos: [{ alias: "web", repo_id: null, status: "unavailable", reason: "Not indexed yet.", horizons: {} }],
      cross_repo: [],
    } as unknown as WorkspaceActionsResponse;
    show({ actions: none });
    expect(text()).toContain("No repository could be checked");
    expect(text()).toContain("Not checked for what to do next: web.");
    expect(text()).not.toContain("Nothing stands out");
  });

  it("says what may be missing when no shared work was found", () => {
    show({ briefing: { ...written, changed: [] } });
    expect(text()).toContain("No work that reaches across repositories was found");
    expect(text()).toContain("1 of 5 changes have no written summary");
  });

  it("still reads without the changes or the recommendations", () => {
    show({ briefing: undefined, actions: null });
    expect(text()).toContain("What changed could not be read.");
    expect(text()).toContain("Recommendations could not be loaded.");
    expect(text()).not.toContain("changes in 7 days");
  });
});
