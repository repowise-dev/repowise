// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";
import { SWRConfig } from "swr";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { WorkspaceBriefingResponse } from "@repowise-dev/api-client/workspace";
import type { RepoRow } from "@repowise-dev/ui/overview";
import messages from "../../../messages/en.json";

const mocks = vi.hoisted(() => ({ getWorkspaceBriefing: vi.fn(), listChanges: vi.fn() }));
vi.mock("@/lib/api/workspace", () => ({ getWorkspaceBriefing: mocks.getWorkspaceBriefing }));
vi.mock("@/lib/api/changes", () => ({ listChanges: mocks.listChanges }));

import { WorkspaceOverviewView } from "./overview-view";

const row = (name: string, extra: Partial<RepoRow> = {}): RepoRow => ({
  id: name,
  name,
  localPath: name,
  href: `/repos/${name}-id/overview`,
  status: "indexed",
  health: 8.1,
  fileCount: 3,
  hotspotCount: 0,
  docPageCount: 0,
  docFreshPageCount: 0,
  deadExportCount: 0,
  updatedAt: null,
  indexBehind: null,
  ...extra,
});

const facts = (alias: string, changes: number, summaries = changes) => ({
  alias,
  purpose: `The ${alias} service. It does more.`,
  changes,
  summaries,
  history_from: null,
});

function briefing(extra: Partial<WorkspaceBriefingResponse> = {}): WorkspaceBriefingResponse {
  return {
    window: { kind: "7d", since: "2026-12-10T00:00:00Z", until: "2026-12-17T00:00:00Z", cursor: null, history_reset: false },
    repos: [facts("web", 3), facts("api", 2, 1), facts("docs", 0)],
    links: [
      { source: "web", target: "api", kind: "http", count: 4, same_name: false },
      { source: "docs", target: "api", kind: "db", count: 2, same_name: true },
    ],
    unread: [],
    overview: null,
    changed: null,
    prose_status: "off",
    ...extra,
  };
}

function show(names = ["web", "api", "docs"], first?: string[]) {
  return render(
    <SWRConfig value={{ provider: () => new Map(), shouldRetryOnError: false }}>
      <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
        <WorkspaceOverviewView
          name="Shop"
          seenId="workspace:x"
          status="3 repositories"
          first={first}
          rows={names.map((n) => ({ repo: row(n), repoId: `${n}-id`, size: n === "docs" ? "3 files, main language Go" : undefined }))}
          actions={{}}
          next={null}
          sync={null}
          footer={null}
        />
      </NextIntlClientProvider>
    </SWRConfig>,
  );
}

afterEach(cleanup);
beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  mocks.getWorkspaceBriefing.mockReset().mockResolvedValue(briefing());
  mocks.listChanges.mockReset().mockResolvedValue({ items: [{ id: "pr-9", title: "Add a cart", headline: null }], total: 1 });
});

const text = () => document.body.textContent!;

describe("a large workspace", () => {
  const names = [...Array.from({ length: 12 }, (_, i) => `svc-${String(i).padStart(2, "0")}`), "core"];
  const listed = () => screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent).filter((n) => names.includes(n!));

  it("opens on the repositories that need attention, and lists the rest on request", async () => {
    show(names, ["core", ...names.slice(3, 12)]);
    expect(listed()).toEqual([...names.slice(3, 12), "core"]);
    fireEvent.click(screen.getByRole("button", { name: "Show all 13" }));
    expect(listed()).toEqual(names);
    fireEvent.click(screen.getByRole("button", { name: "Show fewer" }));
    expect(listed()).toHaveLength(10);
  });

  it("finds a repository that is not listed, and says when none matches", () => {
    show(names);
    expect(listed()).not.toContain("core");
    const find = screen.getByRole("searchbox", { name: "Find a repository" });
    fireEvent.change(find, { target: { value: " COR" } });
    expect(listed()).toEqual(["core"]);
    expect(screen.getByText("1 repository found")).toBeTruthy();
    fireEvent.change(find, { target: { value: "zzz" } });
    expect(screen.getByText("No repository matches “zzz”.")).toBeTruthy();
  });

  it("lists what most repositories depend on when a picture could not draw them all", async () => {
    mocks.getWorkspaceBriefing.mockResolvedValue(
      briefing({ links: names.slice(0, 12).map((source) => ({ source, target: "core", kind: "package", count: 3, same_name: false })) }),
    );
    show(names);
    expect(await screen.findByRole("heading", { name: "Most depended on" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "used by 12 repositories" }).getAttribute("href")).toBe("/workspace/system-map?node=core");
    expect(screen.queryByRole("group", { name: /How the repositories connect/ })).toBeNull();
  });

  it("adds no search to a small one", () => {
    show();
    expect(screen.queryByRole("searchbox")).toBeNull();
    expect(screen.queryByRole("button", { name: /Show all/ })).toBeNull();
  });
});

describe("the workspace overview", () => {
  it("says what depends on what, and lists changes by repository, when nothing is written", async () => {
    show();
    await screen.findByText(/calls api\./);
    expect(text()).toContain("Written summaries are off, so changes are listed by repository.");
    expect(screen.getAllByRole("link", { name: "3 changes" })[0]!.getAttribute("href")).toBe("/repos/web-id/commits?view=changes");
    const newest = await screen.findAllByRole("link", { name: "Add a cart" });
    expect(newest[0]!.getAttribute("href")).toBe("/repos/web-id/changes/pr-9");
  });

  it("fills each row, and takes a shared table name for no connection", async () => {
    show();
    await screen.findByText(/calls api\./);
    expect(screen.getByRole("link", { name: "Calls api" }).getAttribute("href")).toBe("/workspace/system-map?node=web");
    expect(screen.getByRole("link", { name: "Called by web" })).toBeTruthy();
    expect(screen.getByText("No connection found yet")).toBeTruthy();
    expect(screen.getAllByRole("link", { name: "3 changes" })).toHaveLength(2);
    expect(screen.getByRole("link", { name: "0 changes" })).toBeTruthy();
    expect(screen.getAllByText("Changes in the 7 days to Dec 17, 2026")).not.toHaveLength(0);
    expect(screen.getByText("The web service.")).toBeTruthy();
    // Nobody wrote this one's overview, so its size stands in.
    expect(screen.getByText("3 files, main language Go")).toBeTruthy();
    expect(screen.queryByText("The docs service.")).toBeNull();
  });

  it("shows written work with its changes linked, and what it may miss", async () => {
    mocks.getWorkspaceBriefing.mockResolvedValue(
      briefing({
        prose_status: "ready",
        overview: "Together a shop. web calls api.",
        changed: [
          {
            title: "Carts can be saved",
            detail: "Both sides changed.",
            changes: [
              { repo: "web", id: "pr-9", ref: "#9", title: "Save carts" },
              { repo: "api", id: "commit-0123456789abcdef0123456789abcdef01234567", ref: null, title: "Store carts" },
            ],
          },
        ],
      }),
    );
    show();
    await screen.findByText("Carts can be saved");
    expect(screen.getByRole("link", { name: "#9" }).getAttribute("href")).toBe("/repos/web-id/changes/pr-9");
    expect(screen.getByRole("link", { name: "0123456" })).toBeTruthy();
    expect(text()).toContain("1 piece of work across repositories, from 5 changes in the 7 days up to Dec 17, 2026");
    const title = screen.getByRole("button", { name: "Carts can be saved" });
    const detail = document.getElementById(title.getAttribute("aria-controls")!)!;
    expect([title.getAttribute("aria-expanded"), detail.hidden]).toEqual(["false", true]);
    fireEvent.click(title);
    expect([title.getAttribute("aria-expanded"), detail.hidden]).toEqual(["true", false]);
    expect(text()).toContain("1 change has no written summary");
    // One sentence at first; the repository's first mention in the text is a link to it.
    expect(text()).not.toContain("web calls api.");
    fireEvent.click(screen.getByRole("button", { name: "More" }));
    expect(text()).toContain("web calls api.");
    // Named only past the first sentence, so its row still says what it is.
    expect(screen.getByText("The web service.")).toBeTruthy();
    expect(document.querySelector("header p a")!.getAttribute("href")).toBe("/repos/web-id/overview");
    expect(mocks.listChanges).not.toHaveBeenCalled();
  });

  it("does not describe a repository again that the first sentence names", async () => {
    mocks.getWorkspaceBriefing.mockResolvedValue(briefing({ prose_status: "ready", overview: "web sells what api keeps. Together a shop." }));
    show();
    await screen.findByText(/Together|sells what/);
    expect(screen.queryByText("The web service.")).toBeNull();
  });

  it("lists three pieces of work, and the rest on request", async () => {
    const changed = [1, 2, 3, 4].map((n) => ({ title: `Work ${n}`, detail: "Both sides.", changes: [] }));
    mocks.getWorkspaceBriefing.mockResolvedValue(briefing({ prose_status: "ready", changed }));
    show();
    await screen.findByText("Work 3");
    expect(screen.queryByText("Work 4")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Show 1 more" }));
    expect(screen.getByText("Work 4")).toBeTruthy();
  });

  it("keeps the text about the workspace when the changes were not written", async () => {
    mocks.getWorkspaceBriefing.mockResolvedValue(briefing({ prose_status: "failed", overview: "Together a shop." }));
    show();
    await screen.findByText("Together a shop.");
    expect(text()).toContain("The summary could not be written this time.");
    expect(screen.getAllByRole("link", { name: "3 changes" })).toHaveLength(2);
  });

  it("asks for another window and words the rows by it", async () => {
    show();
    await screen.findAllByRole("link", { name: "3 changes" });
    mocks.getWorkspaceBriefing.mockResolvedValue(
      briefing({ window: { ...briefing().window, kind: "30d" }, repos: [facts("web", 40), facts("api", 2), facts("docs", 0)] }),
    );
    fireEvent.click(screen.getByRole("radio", { name: "30 days" }));
    await screen.findAllByRole("link", { name: "40 changes" });
    expect(screen.getAllByText("Changes in the 30 days to Dec 17, 2026")).not.toHaveLength(0);
    expect(mocks.getWorkspaceBriefing).toHaveBeenLastCalledWith({ window: "30d" });
  });

  it("opens on the last visit, asks from its marker, and keeps this visit's", async () => {
    const at = (day: string) => btoa(JSON.stringify({ web: `2026-12-${day}T00:00:00+00:00~abc` }));
    window.localStorage.setItem("repowise:changes-seen:workspace:x", JSON.stringify({ at: "2026-12-12T00:00:00Z", cursor: at("12") }));
    mocks.getWorkspaceBriefing.mockResolvedValue(
      briefing({ window: { ...briefing().window, kind: "since", since: "2026-12-12T00:00:00Z", cursor: at("17") } }),
    );
    show();
    await screen.findAllByRole("link", { name: "3 changes" });
    expect(screen.getAllByText("Changes since your last visit")).not.toHaveLength(0);
    expect(mocks.getWorkspaceBriefing).toHaveBeenLastCalledWith({
      window: "since",
      since: "2026-12-12T00:00:00.000Z",
      after: at("12"),
    });
    const kept = JSON.parse(window.localStorage.getItem("repowise:changes-seen:workspace:x")!) as { cursor: string };
    expect(kept.cursor).toBe(at("17"));
  });

  it("says so when the changes cannot be read, and keeps the repositories", async () => {
    mocks.getWorkspaceBriefing.mockRejectedValue(new Error("down"));
    show();
    await screen.findByText(/Could not load this window/);
    expect(screen.getByRole("link", { name: "web" })).toBeTruthy();
    expect(screen.queryByText("No connection found yet")).toBeNull();
    mocks.getWorkspaceBriefing.mockResolvedValue(briefing());
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await screen.findByText(/calls api\./);
  });

  it("does not say nothing changed when nothing was read", async () => {
    mocks.getWorkspaceBriefing.mockResolvedValue(
      briefing({ window: { ...briefing().window, since: null, until: null }, repos: [], links: [], unread: ["web", "api", "docs"] }),
    );
    show();
    await screen.findByText("What changed could not be read.");
    expect(text()).not.toContain("No changes");
  });

  it("claims nothing for a repository that was not read", async () => {
    mocks.getWorkspaceBriefing.mockResolvedValue(
      briefing({ repos: [facts("web", 0), facts("api", 0)], links: [], unread: ["docs"], prose_status: "none" }),
    );
    show();
    await screen.findByText("No connection between these repositories has been found yet.");
    expect(text()).toContain("No changes in the 7 days up to Dec 17, 2026.");
    expect(text()).toContain("Not read: docs.");
    expect(screen.getAllByText("No connection found yet")).toHaveLength(2);
  });
});
