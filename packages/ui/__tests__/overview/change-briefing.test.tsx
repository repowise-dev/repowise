import { render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ChangeBriefing, type BriefingLinks } from "../../src/overview/index.js";
import { breakGroups, displayTitle, topChanges, type Briefing } from "../../src/overview/change-briefing-model.js";

const change = (n: number, title = `feat(core): change ${n}`) => ({ id: `pr-${n}`, title, ref: `#${n}` });
const theme = (component: string, ids: number[], signals: Record<string, number> = {}) => ({
  component,
  title: component === "ui" ? "@acme/ui" : null,
  root: `packages/${component}`,
  score: 1,
  highlight: true,
  signals,
  changes: ids.map((n) => change(n)),
  more_changes: 0,
});
const row = (component: string, symbol: string, certainty = "measured") => ({
  change_id: "pr-1",
  component,
  symbol,
  symbol_id: `packages/${component}/a.ts::${symbol}`,
  path: `packages/${component}/a.ts`,
  change: "removed",
  certainty,
});

function briefing(over: Partial<Briefing> = {}): Briefing {
  return {
    window: { kind: "7d", changes: 40, production_changes: 30, components_touched: 9 },
    depth: "plain",
    themes: [theme("core", [1, 2]), theme("ui", [1, 3])],
    might_break: [],
    might_break_total: 0,
    shape: { files: {}, files_added: [], dependencies: [], links: [] },
    other_changes: 0,
    ranked: [],
    coverage: { changes: 40, structure_read: 40, structure_pending: 0, summaries: 0, api_checked: 40, api_eligible: 40, complete: true },
    prose: null,
    prose_status: "off",
    ...over,
  };
}

const links: BriefingLinks = {
  change: (id, symbolId) =>
    id.startsWith("cl-") ? null : { href: `https://forge/${id}${symbolId ? "#row" : ""}`, external: true },
  file: (path) => `/files/${path}`,
  docs: (root) => (root ? `/docs/${root}` : null),
  allChanges: "/changes",
};

function show(b: Briefing, offer?: React.ReactNode) {
  return render(
    <ChangeBriefing
      briefing={b}
      links={links}
      offer={offer}
      sheet={{ open: null, onOpen: vi.fn(), title: "What changed", summary: "40 changes" }}
    />,
  );
}

const section = (name: string) => screen.getByRole("heading", { name }).closest("section")!;

describe("main changes", () => {
  it("leads with the stories, each opening on its changes and saying what it leaves out", () => {
    show(
      briefing({
        stories: [
          {
            title: "Resolve calls by type",
            why: "12 changes under packages/core/resolve",
            change_count: 12,
            changes: [change(1, "feat: resolve C# calls"), { id: "cl-9", title: "Go calls", ref: null }],
            paths: ["packages/core/resolve"],
          },
        ],
      }),
    );
    const main = section("Main changes");
    expect(within(main).getByText("Resolve calls by type")).toBeTruthy();
    expect(within(main).getByText("12 changes under packages/core/resolve")).toBeTruthy();
    expect(within(main).getByText("12 changes").closest("summary")).toBeTruthy();
    expect(within(main).getByRole("link", { name: /^resolve C# calls/, hidden: true }).getAttribute("href")).toBe("https://forge/pr-1");
    // A change with nowhere to go is its words, not a dead link.
    expect(within(main).getByText("Go calls").closest("a")).toBeNull();
    expect(within(main).getByText(/2 of 12 listed here\./)).toBeTruthy();
    expect(within(main).queryByText("change 3")).toBeNull();
  });

  it("falls back to each component's top changes, once each", () => {
    for (const stories of [undefined, null, []]) {
      const { unmount } = show(briefing({ stories }));
      expect(within(section("Main changes")).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
        "change 1#1core",
        "change 3#3@acme/ui",
        "change 2#2core",
      ]);
      unmount();
    }
    expect(topChanges(briefing(), 1).map((t) => t.change.id)).toEqual(["pr-1"]);
  });

  it("puts the host's offer to write it up first", () => {
    show(briefing(), <button type="button">Write it up</button>);
    const offer = screen.getByRole("button", { name: "Write it up" });
    expect(offer.compareDocumentPosition(section("Main changes")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});

describe("what might break", () => {
  it("counts per component over the total, provisional while changes are unread", () => {
    show(
      briefing({
        might_break: [row("ui", "Card"), row("ui", "List", "uncertain")],
        might_break_total: 342,
        might_break_groups: [
          { component: "ui", title: "@acme/ui", count: 296 },
          { component: "core", title: null, count: 46 },
        ],
        coverage: { ...briefing().coverage, api_checked: 18, api_eligible: 434, api_partial: 4, complete: false },
      }),
    );
    const breaks = section("Might break for you");
    expect(
      within(breaks).getByText(
        "342 possible interface changes found so far. Checked 18 of 434 changes for interface breaks, 4 of them only in part.",
      ),
    ).toBeTruthy();
    expect(within(breaks).getByText("@acme/ui").closest("summary")?.textContent).toBe("@acme/ui296");
    expect(within(breaks).getByText(/2 of 296 listed here\./)).toBeTruthy();
    expect(within(breaks).getByText("(not confirmed)")).toBeTruthy();
    expect(within(breaks).getByRole("link", { name: "Card", hidden: true }).getAttribute("href")).toBe("https://forge/pr-1#row");
    // Counted, but none of its rows are listed: named, nothing to open.
    expect(within(breaks).getByText("core").closest("details")).toBeNull();
  });

  it("groups an older server's rows by what it does count", () => {
    const names = (b: Briefing) => breakGroups(b).map((g) => [g.name, g.count, g.rows.length]);
    // Every row is here: count them.
    expect(names(briefing({ might_break: [row("ui", "A"), row("core", "B"), row("ui", "C")], might_break_total: 3 }))).toEqual([
      ["@acme/ui", 2, 2],
      ["core", 1, 1],
    ]);
    // Capped: the components' own counts, and the rest unnamed.
    const capped = briefing({
      themes: [theme("core", [1], { breaking: 24 }), theme("ui", [2], { breaking: 296 })],
      might_break: [row("ui", "A"), row("web", "B")],
      might_break_total: 342,
    });
    expect(names(capped)).toEqual([
      ["@acme/ui", 296, 1],
      ["core", 24, 0],
      [null, 22, 1],
    ]);
  });

  it("folds the components past the first four", () => {
    const groups = [9, 8, 7, 6, 5, 4].map((count, i) => ({ component: `c${i}`, title: null, count }));
    show(briefing({ might_break_total: 39, might_break_groups: groups }));
    expect(screen.getByText("Show 2 more").closest("details")?.textContent).toContain("c4");
    expect(screen.getByText("c3").closest("details")).toBeNull();
  });

  it("says nothing breaks only when every change was checked", () => {
    const { unmount } = show(briefing());
    expect(screen.getByText(/^Nothing measured removes or breaks/)).toBeTruthy();
    unmount();
    show(briefing({ coverage: { ...briefing().coverage, api_checked: 5, complete: false } }));
    expect(screen.getByText("None found in the 5 checked. Checked 5 of 40 changes for interface breaks.")).toBeTruthy();
  });
});

describe("explore", () => {
  it("keeps the component counts and the code's shape folded, with a way to every change", () => {
    show(briefing({ themes: [theme("core", [1], { lines: 1200, changes: 1 })] }));
    const explore = screen.getByText("Explore by component").closest("details")!;
    expect(explore.open).toBe(false);
    expect(explore.textContent).toContain("1 of 9 components, most changed first");
    expect(explore.textContent).toContain("1,200 production lines, 1 change");
    expect(within(explore).getByRole("link", { name: /See all changes/, hidden: true }).getAttribute("href")).toBe("/changes");
  });

  it("does not repeat the way in to a component when the host has no map", () => {
    show(briefing({ themes: [theme("core", [1])] }));
    expect(screen.getByRole("link", { name: "core", hidden: true }).getAttribute("href")).toBe("/docs/packages/core");
    expect(screen.queryByRole("link", { name: "documentation", hidden: true })).toBeNull();
  });
});

describe("the written briefing", () => {
  it("leads, with the measured facts folded behind it and no offer", () => {
    show(
      briefing({
        prose_status: "ready",
        prose: "## The short version\nCalls resolve by type [pr-1, pr-3].\n## Keep in mind\n- Notable ones: [pr-1].\n- Reindex once.",
        refs: { "pr-1": "#1", "pr-3": "#3" },
      }),
      <button type="button">Write it up</button>,
    );
    expect(screen.getByText(/Calls resolve by type/).textContent).toBe("Calls resolve by type #1, #3.");
    expect(screen.getByText("Reindex once. (+1 more)")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Write it up" })).toBeNull();
    const facts = screen.getByText("Measured facts").closest("details")!;
    expect(facts.open).toBe(false);
    expect(facts.textContent).toContain("Main changes");
  });
});

describe("change titles", () => {
  it("drop a conventional-commit prefix and keep any other first word", () => {
    expect(displayTitle("feat(report): remediation units")).toBe("remediation units");
    expect(displayTitle("fix!: stop the shake")).toBe("stop the shake");
    expect(displayTitle("Python: drop 3.8 support")).toBe("Python: drop 3.8 support");
  });
});
