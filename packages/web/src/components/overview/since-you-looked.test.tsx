// @vitest-environment jsdom

import React from "react";
import { act, cleanup, fireEvent, render as rtlRender, screen, waitFor, within } from "@testing-library/react";
import { NuqsTestingAdapter } from "nuqs/adapters/testing";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ChangeBriefingResponse } from "@/lib/api/changes";
import { ApiClientError } from "@/lib/api/client";
import { SEEN_CHANGES_PREFIX } from "@/lib/since-marker";

const mocks = vi.hoisted(() => ({ hook: vi.fn() }));
vi.mock("@/lib/hooks/use-change-briefing", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/hooks/use-change-briefing")>()),
  useChangeBriefing: mocks.hook,
}));
const model = vi.hoisted(() => ({ ready: true }));
vi.mock("@/components/setup/use-setup", () => ({ useCanAsk: () => model.ready }));

import { shortChangeId } from "@/lib/changes";
import { briefingSections, displayTitle, linkCitations, SinceYouLooked } from "./since-you-looked";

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
    coverage: { changes: 12, structure_read: 12, structure_pending: 0, structure_failed: 0, summaries: 4, api_checked: 12, api_eligible: 12, complete: true } as ChangeBriefingResponse["coverage"],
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

/** The panel keeps the open briefing section in the URL, so it renders under a query adapter. */
function render(ui: React.ReactElement, search = "") {
  return rtlRender(ui, {
    wrapper: ({ children }) => <NuqsTestingAdapter searchParams={search}>{children}</NuqsTestingAdapter>,
  });
}

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  window.localStorage.clear();
  window.sessionStorage.clear();
  model.ready = true;
});

describe("SinceYouLooked", () => {
  it("builds the briefing from the index when no model is configured", async () => {
    seen({ briefing: briefing() });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);

    expect(await screen.findByText("Since you looked")).toBeTruthy();
    // One block: the briefing takes the seven-day line's place, on a first visit too.
    expect(screen.queryByText("Last 7 days line")).toBeNull();
    expect(mocks.hook).toHaveBeenLastCalledWith("r1", "7d", "plain", null);
    // Numbers first: changes, components, possible breaks, then the dates.
    expect(screen.getByText(/^12 changes · 3 components · 1 possible break · 7 days up to/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Core" }).getAttribute("href")).toBe("/repos/r1/knowledge-graph?since=true&window=7d&component=core");
    expect(screen.getByText("1,200 production lines, 4 changes, 2 files added, 1 removed or changed public declaration")).toBeTruthy();
    // The headline when a model wrote one, else the title, each to its change page.
    expect(screen.getByRole("link", { name: "Files now parse twice as fast" }).getAttribute("href")).toBe(
      "/repos/r1/changes/pr-12",
    );
    expect(screen.getByRole("link", { name: "Rename the loader" })).toBeTruthy();
    expect(screen.getByText("and 2 more changes")).toBeTruthy();
    expect(screen.getByText("Might break for you")).toBeTruthy();
    // The row names the interface, opens its change at that row, and its file's page.
    expect(screen.getByRole("link", { name: "load" }).getAttribute("href")).toBe("/repos/r1/changes/pr-12");
    expect(screen.getByRole("link", { name: "src/core/a.py" }).getAttribute("href")).toContain("src/core/a.py");
    expect(screen.getByText("Checked 12 of 12 changes for interface breaks.")).toBeTruthy();
    expect(screen.getByText("2 files added")).toBeTruthy();
    expect(screen.getByRole("link", { name: "8 other changes outside these components" }).getAttribute("href")).toBe(
      "/repos/r1/commits?view=changes",
    );
    // No model is not an alarm: no note, and Technical says why it cannot act.
    expect(screen.queryByText(/model/i, { selector: "p" })).toBeNull();
    expect(screen.getByRole("radio", { name: /^Technical/ }).getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByRole("radio", { name: /^Since last visit/ }).getAttribute("aria-disabled")).toBe("true");
  });

  it("folds the week's health score into the numbers line, alone across a scoring change", async () => {
    seen({ briefing: briefing() });
    const week = { until: new Date(UNTIL), firstWeek: false, health: { now: 8.04, delta: 0.3 }, hotspots: null, findings: null, win: null, scoringChanged: false };
    const { rerender } = render(<SinceYouLooked repoId="r1" weekLine={WEEK} week={week} />);
    expect(await screen.findByText(/^Health 8\.0 \(\+0\.3 this week\) · 12 changes/)).toBeTruthy();
    rerender(<SinceYouLooked repoId="r1" weekLine={WEEK} week={{ ...week, health: { now: 8.04, delta: null }, scoringChanged: true }} />);
    expect(await screen.findByText(/^Health 8\.0 \(scoring changed this week\) · 12 changes/)).toBeTruthy();
    // A health week that ends days after the briefing's (a quiet repository) shows the score alone.
    rerender(<SinceYouLooked repoId="r1" weekLine={WEEK} week={{ ...week, until: new Date(Date.parse(UNTIL) + 5 * 86_400_000) }} />);
    expect(await screen.findByText(/^Health 8\.0 · 12 changes/)).toBeTruthy();
  });

  it("says plainly when nothing measured breaks", async () => {
    seen({ briefing: briefing({ might_break: [], might_break_total: 0 }) });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    expect(await screen.findByText("Nothing measured removes or breaks a public declaration.")).toBeTruthy();
  });

  it("shows the short version, then one row per section that opens the full briefing", async () => {
    seen({
      briefing: {
        ...briefing({
          prose_status: "ready",
          prose: [
            "## The short version",
            "",
            "- Parsing is faster [pr-12].",
            "",
            "## What is different now",
            "",
            "### Faster parsing",
            "Files parse twice as fast [pr-12].",
            "",
            "## Might break for you",
            "",
            "Nothing to worry about.",
          ].join("\n"),
        }),
        refs: { "pr-12": "#12" },
        might_break_measured: 1,
      } as ChangeBriefingResponse,
    });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    expect(await screen.findByText("The short version")).toBeTruthy();
    // The forge ref, quiet, to the change's own page: never the raw id.
    expect(screen.getByRole("link", { name: "#12" }).getAttribute("href")).toBe("/repos/r1/changes/pr-12");
    expect(screen.queryByText("pr-12")).toBeNull();
    // One row per later section; the might-break row reads the measured rows, not the prose.
    expect(screen.getByRole("button", { name: /What is different now/ }).textContent).toContain("Faster parsing");
    const breakRow = screen.getByRole("button", { name: /Might break for you/ });
    expect(breakRow.textContent).toContain("1 public declaration measured as removed or changed.");
    expect(breakRow.textContent).toContain("Checked 12 of 12 changes for interface breaks.");
    fireEvent.click(breakRow);
    const sheet = await screen.findByRole("dialog");
    // The sheet lists the measured row under the prose, folded at Plain.
    expect(within(sheet).getByText("Nothing to worry about.")).toBeTruthy();
    expect(within(sheet).getByText("The 1 change, with its file")).toBeTruthy();
    expect(within(sheet).getByRole("link", { name: "load" })).toBeTruthy();
    // Each component opens its wiki page.
    expect(within(sheet).getByRole("link", { name: "Core" }).getAttribute("href")).toContain("module_page");
  });

  it("opens the full briefing from the URL, at the named section", async () => {
    seen({
      briefing: {
        ...briefing({ prose_status: "ready", prose: "## The short version\n\n- Faster [pr-12]." }),
        refs: { "pr-12": "!12" },
      } as ChangeBriefingResponse,
    });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />, "?briefing=might-break-for-you");
    const sheet = await screen.findByRole("dialog");
    // The prose left Might break out: the section is still there, from the facts.
    expect(sheet.querySelector("#briefing-might-break-for-you")).toBeTruthy();
    expect(within(sheet).getByRole("link", { name: "load" })).toBeTruthy();
    // GitLab writes a merge request as !12.
    expect(within(sheet).getAllByRole("link", { name: "!12" }).length).toBeGreaterThan(0);
  });

  it("renders a cited id the server gave no ref for as plain text, and a model-written outside link as its words", async () => {
    seen({
      briefing: {
        ...briefing({
          prose_status: "ready",
          prose: "## The short version\n\n- Faster [pr-12] [pr-99]. See [the docs](https://evil.example).",
        }),
        refs: { "pr-12": "#12" },
      } as ChangeBriefingResponse,
    });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    await screen.findByRole("link", { name: "#12" });
    expect(screen.queryByRole("link", { name: /99/ })).toBeNull();
    expect(screen.queryByText("pr-99")).toBeNull();
    // Nor a guess at the forge's syntax, which would read as verified.
    expect(screen.queryByText("#99")).toBeNull();
    expect(screen.getByText(/See the docs/)).toBeTruthy();
    // Words the model linked to a change with no ref stay as words.
    cleanup();
    seen({
      briefing: {
        ...briefing({ prose_status: "ready", prose: "## The short version\n\n- See [the parser change](/repos/r1/changes/pr-99) for more." }),
        refs: {},
      } as ChangeBriefingResponse,
    });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    expect(await screen.findByText(/See the parser change for more/)).toBeTruthy();
    expect(screen.queryByRole("link", { name: "the docs" })).toBeNull();
  });

  it("survives a malformed escape in a model-written change link", async () => {
    seen({
      briefing: {
        ...briefing({ prose_status: "ready", prose: "## The short version\n\n- Odd [x](/repos/r1/changes/%E0%A4%A)." }),
        refs: {},
      } as ChangeBriefingResponse,
    });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    expect(await screen.findByText(/Odd/)).toBeTruthy();
  });

  it("closes the full briefing when the window changes", async () => {
    seen({
      briefing: {
        ...briefing({ prose_status: "ready", prose: "## The short version\n\n- Faster [pr-12]." }),
        refs: { "pr-12": "#12" },
      } as ChangeBriefingResponse,
    });
    const updates: string[] = [];
    rtlRender(<SinceYouLooked repoId="r1" weekLine={WEEK} />, {
      wrapper: ({ children }) => (
        <NuqsTestingAdapter searchParams="?briefing=full" onUrlUpdate={(e) => updates.push(e.queryString)}>
          {children}
        </NuqsTestingAdapter>
      ),
    });
    await screen.findByRole("dialog");
    fireEvent.click(screen.getAllByRole("radio", { name: /^30 days/, hidden: true })[0]!);
    await waitFor(() => expect(updates.at(-1)).toBe(""));
  });

  it("never says nothing breaks when not every change was checked", async () => {
    seen({
      briefing: {
        ...briefing({ might_break: [], might_break_total: 0 }),
        coverage: { changes: 12, structure_read: 3, structure_pending: 0, structure_failed: 0, summaries: 4, api_checked: 3, api_eligible: 8, api_partial: 1, complete: false },
      } as ChangeBriefingResponse,
    });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    expect(await screen.findByText("None found in the 3 checked.")).toBeTruthy();
    expect(screen.getByText("Checked 3 of 8 changes for interface breaks, 1 of them only in part.")).toBeTruthy();
    expect(screen.queryByText("Nothing measured removes or breaks a public declaration.")).toBeNull();
    // The summary line does not claim "no breaks" either.
    expect(screen.getByText(/· no breaks found in the changes checked ·/)).toBeTruthy();
  });

  it("counts the breaks that came with commits outside the window's changes", async () => {
    seen({
      briefing: {
        ...briefing({ might_break: [], might_break_total: 0 }),
        coverage: { changes: 12, structure_read: 12, structure_pending: 0, structure_failed: 0, summaries: 4, api_checked: 8, api_eligible: 8, api_partial: 0, api_outside: 2, complete: false },
      } as ChangeBriefingResponse,
    });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    expect(
      await screen.findByText("Checked 8 of 8 changes for interface breaks. Not listed: 2 breaks made by commits outside this window's changes."),
    ).toBeTruthy();
    expect(screen.queryByText("Nothing measured removes or breaks a public declaration.")).toBeNull();
  });

  it("says breaks are not checked yet, and that it is refreshing, while nothing has been read", async () => {
    seen({
      briefing: {
        ...briefing({ might_break: [], might_break_total: 0, prose_status: "writing" }),
        shape: { ...briefing().shape, read: 0 },
        coverage: { changes: 12, structure_read: 0, structure_pending: 5, structure_failed: 0, summaries: 4, api_checked: 0, api_eligible: 8, api_partial: 0, complete: false },
      } as ChangeBriefingResponse,
    });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    expect(await screen.findByText("Not checked yet. The changes are still being read.")).toBeTruthy();
    expect(screen.getByText(/· breaks not checked yet ·/)).toBeTruthy();
    expect(screen.queryByText(/None found in the 0 checked/)).toBeNull();
    expect(screen.queryByText(/no breaks found/)).toBeNull();
    expect(screen.getAllByRole("status").some((el) => el.textContent === "Refreshing")).toBe(true);
  });

  it("claims no coverage a server did not report", async () => {
    seen({
      briefing: {
        ...briefing({ might_break: [], might_break_total: 0 }),
        coverage: { changes: 12, structure_read: 12, structure_pending: 0, structure_failed: 0, summaries: 4 },
      } as ChangeBriefingResponse,
    });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    expect(await screen.findByText("None found in the changes checked.")).toBeTruthy();
    expect(screen.queryByText(/^Checked \d+ of/)).toBeNull();
  });

  it("names a method with its class and marks a row the comparison could not confirm", async () => {
    seen({
      briefing: briefing({
        might_break: [
          { change_id: "pr-12", change: "removed", path: "src/core/a.py", symbol: "send", symbol_id: "src/core/a.py::Client::send", certainty: "measured" },
          { change_id: "pr-13", change: "signature", path: "src/core/b.py", symbol: "get", qualified: "Store.get", certainty: "uncertain" },
        ],
        might_break_total: 2,
      }),
    });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    const send = await screen.findByRole("link", { name: "Client.send" });
    // The change page, scrolled to this interface's row.
    expect(send.getAttribute("href")).toBe(`/repos/r1/changes/pr-12#${encodeURIComponent("api:src/core/a.py::Client::send")}`);
    expect(screen.getByRole("link", { name: "Store.get" })).toBeTruthy();
    expect(screen.getAllByText("not confirmed")).toHaveLength(1);
    // A row from before the server marked certainty: an unknown signature effect is not confirmed either.
    cleanup();
    seen({
      briefing: briefing({
        might_break: [{ change_id: "pr-14", change: "signature", effect: "unknown", path: "src/core/c.py", symbol: "put" }],
        might_break_total: 1,
      }),
    });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    await screen.findByRole("link", { name: "put" });
    expect(screen.getByText("not confirmed")).toBeTruthy();
    // A signature change the comparison could not confirm is not called incompatible.
    expect(screen.getByText(/signature changed in/)).toBeTruthy();
    expect(screen.queryByText(/changed incompatibly/)).toBeNull();
  });

  it("offers two questions about the seven days, each opening chat", async () => {
    seen({ briefing: briefing() });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    const ask = await screen.findByRole("link", { name: "What changed in Core in the last 7 days?" });
    expect(ask.getAttribute("href")).toBe(`/repos/r1/chat?q=${encodeURIComponent("What changed in Core in the last 7 days?")}`);
  });

  it("offers no questions when no model can answer them", async () => {
    seen({ briefing: briefing() });
    model.ready = false;
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    await screen.findByText("Since you looked");
    expect(screen.queryByText("Ask about these 7 days:")).toBeNull();
  });

  it("says so when polling ran out, and when history was rewritten", async () => {
    mocks.hook.mockReturnValue({
      briefing: {
        ...briefing({ prose_status: "writing" }),
        window: { ...briefing().window, history_reset: true },
      },
      error: undefined,
      notFound: false,
      isLoading: false,
      stalled: true,
    });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    expect(await screen.findByText(/Still being prepared after two minutes/)).toBeTruthy();
    expect(screen.getByText(/History was rewritten since your last visit/)).toBeTruthy();
    expect(screen.queryByText(/is writing a summary/)).toBeNull();
  });

  it.each([
    [{ read: 0 }, "The structure of none of the 12 changes was read."],
    [{ files: { added: 0, removed: 0, renamed: 0 }, read: 5 }, "No structural change measured in the 5 of 12 changes read for structure (dependency version changes and references to folders in this repository are not counted)."],
    [{ dependencies: [{ change: "added", name: "httpx" }], dependencies_total: 1, read: 5, dependencies_unread: 2 }, "In the 5 of 12 changes read for structure: 2 files added, 1 dependency added or removed (version changes and references to folders in this repository are not counted) (not measured in 2 of the 5 read)"],
  ])("says the shape for what was read (%#)", async (shape, text) => {
    const base = briefing().shape;
    seen({ briefing: briefing({ shape: { ...base, ...(shape.read === 0 ? { files: { added: 0, removed: 0, renamed: 0 } } : {}), ...shape } as ChangeBriefingResponse["shape"] }) });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    expect(await screen.findByText(text)).toBeTruthy();
  });

  it("says a rebuilt index lost the reader's place, and scopes the shape to the changes read", async () => {
    seen({
      briefing: briefing({
        window: { ...briefing().window, history_reset: true, history_rebuilt: true },
        shape: { ...briefing().shape, read: 5, dependencies_unread: 5, links_unread: 2 },
      }),
    });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    expect(await screen.findByText(/The index was rebuilt since your last visit/)).toBeTruthy();
    expect(screen.queryByText(/History was rewritten/)).toBeNull();
    expect(
      screen.getByText(
        "In the 5 of 12 changes read for structure: 2 files added, dependencies not measured, connections involving the files added not measured in 2 of the 5 changes read",
      ),
    ).toBeTruthy();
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

  it("does not count the pending compare of the window's ends as a change", async () => {
    const pending = { changes: 12, structure_read: 12, structure_failed: 0, summaries: 4, api_pending: true };
    seen({ briefing: briefing({ coverage: { ...pending, structure_pending: 1 } }) });
    const { unmount } = render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    await screen.findByText("Might break for you");
    expect(screen.queryByText(/Still reading the structure/)).toBeNull();
    unmount();
    seen({ briefing: briefing({ coverage: { ...pending, structure_pending: 3 } }) });
    render(<SinceYouLooked repoId="r1" weekLine={WEEK} />);
    expect(await screen.findByText(/Still reading the structure of 2 larger changes/)).toBeTruthy();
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
    expect(screen.getAllByText("Reading what changed…").length).toBeGreaterThan(0);
    expect(screen.getByRole("status").textContent).toBe("Reading what changed…");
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

describe("briefing sections", () => {
  it("cut at level-two headings, outside code fences, with an anchor of their own each", () => {
    const sections = briefingSections(
      ["Lead line.", "## Notes", "a", "```", "## not a heading", "```", "## Notes", "b"].join("\n"),
    );
    expect(sections.map((s) => [s.title, s.slug])).toEqual([
      [null, "top"],
      ["Notes", "notes"],
      ["Notes", "notes-2"],
    ]);
    expect(sections[1]?.body).toContain("## not a heading");
  });
});

describe("change titles", () => {
  it("drop a conventional-commit prefix and keep any other first word", () => {
    expect(displayTitle("feat(report): remediation units")).toBe("remediation units");
    expect(displayTitle("fix!: stop the shake")).toBe("stop the shake");
    expect(displayTitle("Python: drop 3.8 support")).toBe("Python: drop 3.8 support");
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
