// @vitest-environment jsdom

import React from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ChangeBriefingResponse } from "@/lib/api/changes";
import { ApiClientError } from "@/lib/api/client";
import { SEEN_CHANGES_PREFIX } from "@/lib/since-marker";

const mocks = vi.hoisted(() => ({ hook: vi.fn() }));
vi.mock("@/lib/hooks/use-change-briefing", () => ({ useChangeBriefing: mocks.hook }));

import { linkCitations, shortChangeId, SinceYouLooked } from "./since-you-looked";

const UNTIL = "2026-12-09T06:59:15+00:00";

function briefing(over: Partial<ChangeBriefingResponse> = {}): ChangeBriefingResponse {
  return {
    window: {
      kind: "7d",
      since: "2026-12-02T06:59:15+00:00",
      until: UNTIL,
      changes: 12,
      production_changes: 8,
      components_touched: 3,
    },
    depth: "plain",
    themes: [
      {
        component: "core",
        title: "Core",
        root: "src/core",
        score: 0.9,
        highlight: true,
        signals: { lines: 1200, changes: 4, files_added: 2, links: 0, breaking: 1 },
        changes: [
          { id: "pr-12", title: "Add the parser", headline: "Files now parse twice as fast" },
          { id: "pr-13", title: "Rename the loader", headline: null },
        ],
        more_changes: 2,
      },
    ],
    might_break: [
      { change_id: "pr-12", component: "core", kind: "api", change: "removed", path: "src/core/a.py", symbol: "load" },
    ],
    might_break_total: 1,
    shape: { files: { added: 2, removed: 0, renamed: 0 }, files_added: [], dependencies: [], links: [], links_total: 0 },
    other_changes: 8,
    ranked: [{ component: "core", root: "src/core", score: 0.9, highlight: true }],
    coverage: { changes: 12, structure_read: 12, structure_pending: 0, structure_failed: 0, summaries: 4 },
    prose: null,
    prose_status: "off",
    ...over,
  };
}

function seen(state: { briefing?: ChangeBriefingResponse; error?: unknown }) {
  const notFound = state.error instanceof ApiClientError && state.error.status === 404;
  mocks.hook.mockReturnValue({ briefing: state.briefing, error: state.error, notFound, isLoading: false });
}

const WEEK = <p>Last 7 days line</p>;

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  window.localStorage.clear();
  window.sessionStorage.clear();
});

describe("SinceYouLooked", () => {
  it("builds the briefing from the index when no model is configured", async () => {
    seen({ briefing: briefing() });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);

    expect(await screen.findByText("Since you looked")).toBeTruthy();
    // A first visit keeps the seven-day line and opens on seven days.
    expect(screen.getByText("Last 7 days line")).toBeTruthy();
    expect(mocks.hook).toHaveBeenLastCalledWith("r1", "7d", "plain", null);
    expect(screen.getByText(/12 changes merged in the 7 days up to/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Core" }).getAttribute("href")).toBe("/repos/r1/knowledge-graph?since=true&window=7d&component=core");
    expect(screen.getByText("1,200 production lines, 4 changes, 2 files added, 1 public API change")).toBeTruthy();
    // The headline when a model wrote one, else the title, each to its change page.
    expect(screen.getByRole("link", { name: "Files now parse twice as fast" }).getAttribute("href")).toBe(
      "/repos/r1/changes/pr-12",
    );
    expect(screen.getByRole("link", { name: "Rename the loader" })).toBeTruthy();
    expect(screen.getByText("and 2 more changes")).toBeTruthy();
    expect(screen.getByText("Might break for you")).toBeTruthy();
    expect(screen.getByText(/removed from src\/core\/a\.py/)).toBeTruthy();
    expect(screen.getByText("2 files added")).toBeTruthy();
    expect(screen.getByRole("link", { name: "8 other changes outside these components" })).toBeTruthy();
    // No model is not an alarm: no note, and Technical says why it cannot act.
    expect(screen.queryByText(/model/i, { selector: "p" })).toBeNull();
    expect(screen.getByRole("radio", { name: /^Technical/ }).getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByRole("radio", { name: /^Since last visit/ }).getAttribute("aria-disabled")).toBe("true");
  });

  it("says plainly when nothing measured breaks", async () => {
    seen({ briefing: briefing({ might_break: [], might_break_total: 0 }) });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    expect(await screen.findByText("Nothing measured changes a public interface.")).toBeTruthy();
  });

  it("shows the model's prose when ready, with cited changes linked", async () => {
    seen({
      briefing: briefing({
        prose_status: "ready",
        prose: "## The short version\n\n- Parsing is faster [pr-12].",
      }),
    });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    expect(await screen.findByText("The short version")).toBeTruthy();
    expect(screen.getByRole("link", { name: "pr-12" }).getAttribute("href")).toBe("/repos/r1/changes/pr-12");
    // The measured list gives way to the prose; the components stay doors to the map.
    expect(screen.queryByText("Might break for you")).toBeNull();
    expect(screen.getByText("Most changed, on the map:")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Core" })).toBeTruthy();
  });

  it("notes quietly what is still being prepared", async () => {
    seen({
      briefing: briefing({
        prose_status: "writing",
        coverage: { changes: 12, structure_read: 10, structure_pending: 2, structure_failed: 0, summaries: 4 },
      }),
    });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    expect(await screen.findByText(/Still reading the structure of 2 larger changes/)).toBeTruthy();
    expect(screen.getByText(/The repository's model is writing a summary/)).toBeTruthy();
    // The measured briefing shows meanwhile.
    expect(screen.getByText("Might break for you")).toBeTruthy();
  });

  it("opens a returning visit since the marker, in place of the seven-day line", async () => {
    window.localStorage.setItem(`${SEEN_CHANGES_PREFIX}r1`, "2026-12-06T00:00:00+00:00");
    seen({
      briefing: briefing({
        window: { kind: "since", since: "2026-12-06T00:00:01+00:00", until: UNTIL, changes: 0, production_changes: 0, components_touched: 0 },
        themes: [],
        might_break: [],
        prose_status: "none",
      }),
    });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    expect(await screen.findByText(/Nothing merged since the newest change you saw \(Dec/)).toBeTruthy();
    expect(mocks.hook).toHaveBeenLastCalledWith("r1", "since", "plain", "2026-12-06T00:00:00+00:00");
    expect(screen.queryByText("Last 7 days line")).toBeNull();
  });

  it("moves the marker to the newest change once the briefing has rendered", async () => {
    seen({ briefing: undefined });
    const { rerender } = render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    await screen.findByText("Reading what changed…");
    expect(window.localStorage.getItem(`${SEEN_CHANGES_PREFIX}r1`)).toBeNull();
    seen({ briefing: briefing() });
    rerender(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    await waitFor(() => expect(window.localStorage.getItem(`${SEEN_CHANGES_PREFIX}r1`)).toBe(UNTIL));
  });

  it("keeps the marker of a reader who looks at less than they missed", async () => {
    window.localStorage.setItem(`${SEEN_CHANGES_PREFIX}r1`, "2026-11-01T00:00:00+00:00");
    seen({ briefing: briefing() });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    await screen.findByText("Since you looked");
    expect(window.localStorage.getItem(`${SEEN_CHANGES_PREFIX}r1`)).toBe("2026-11-01T00:00:00+00:00");
  });

  it("keeps a shown briefing on screen when a later poll fails", async () => {
    mocks.hook.mockReturnValue({ briefing: briefing(), error: new Error("blip"), notFound: false, isLoading: false });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    expect(await screen.findByText("Since you looked")).toBeTruthy();
  });

  it("keeps the panel and its controls when a switch to another window fails", async () => {
    seen({ briefing: briefing() });
    const { rerender } = render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    await screen.findByText("Since you looked");
    seen({ briefing: undefined, error: new Error("500") });
    rerender(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    expect(await screen.findByText("Could not load this window. Pick it again, or another one.")).toBeTruthy();
    expect(screen.getByRole("radio", { name: /^30 days/ })).toBeTruthy();
  });

  it("starts another repository from its own first visit", async () => {
    seen({ briefing: briefing() });
    const { rerender } = render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    await screen.findByText("Since you looked");
    seen({ error: new ApiClientError(404, "No changes indexed") });
    rerender(<SinceYouLooked repoId="r2" weekLine={WEEK} />);
    await waitFor(() => expect(screen.queryByText("Since you looked")).toBeNull());
    expect(screen.getByText("Last 7 days line")).toBeTruthy();
  });

  it("explains a disabled window in a floating tooltip, never a line that moves the controls", async () => {
    seen({ briefing: briefing() });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    const since = await screen.findByRole("radio", { name: /^Since last visit/ });
    act(() => since.focus());
    const tip = await screen.findByRole("tooltip");
    expect(tip.textContent).toContain("Opens on your next visit");
    // The reason used to render as a paragraph under the control, which widened
    // the header and moved the option away from the pointer: the shake.
    // A tap has no hover: clicking the disabled option shows the reason too.
    act(() => since.blur());
    await waitFor(() => expect(screen.queryByRole("tooltip")).toBeNull());
    fireEvent.click(since);
    expect((await screen.findByRole("tooltip")).textContent).toContain("Opens on your next visit");
    const reason = /Opens on your next visit/;
    expect(Array.from(document.querySelectorAll("p")).some((p) => reason.test(p.textContent ?? ""))).toBe(false);
  });

  it("keeps the last briefing on screen, dimmed, while another window loads", async () => {
    seen({ briefing: briefing() });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    await screen.findByRole("link", { name: "Files now parse twice as fast" });
    // The hook still holds the seven-day answer: thirty days is loading.
    fireEvent.click(screen.getByRole("radio", { name: /^30 days/ }));
    await waitFor(() => expect(mocks.hook).toHaveBeenLastCalledWith("r1", "30d", "plain", null));
    const kept = screen.getByRole("link", { name: "Files now parse twice as fast" });
    expect(kept.closest("[aria-busy='true']")).toBeTruthy();
    expect(screen.getByText("Reading what changed…")).toBeTruthy();
  });

  it("shows the seven-day line alone when the repository has no changes indexed", async () => {
    seen({ error: new ApiClientError(404, "No changes indexed") });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    await waitFor(() => expect(mocks.hook).toHaveBeenCalledWith("r1", "7d", "plain", null));
    expect(screen.getByText("Last 7 days line")).toBeTruthy();
    expect(screen.queryByText("Since you looked")).toBeNull();
    expect(window.localStorage.getItem(`${SEEN_CHANGES_PREFIX}r1`)).toBeNull();
  });
});

describe("citations", () => {
  it("link each cited change and cut full shas to seven characters", () => {
    const sha = "8feff8809156416e20154966dcf8bc40f3ddf1c2";
    expect(shortChangeId(`merge-${sha}`)).toBe("merge-8feff88");
    expect(linkCitations(`Done [pr-12] and [merge-${sha}].`, "r1")).toBe(
      `Done [pr-12](/repos/r1/changes/pr-12) and [merge-8feff88](/repos/r1/changes/merge-${sha}).`,
    );
    // An existing markdown link is left alone.
    expect(linkCitations("[pr-12](https://x)", "r1")).toBe("[pr-12](https://x)");
  });
});
