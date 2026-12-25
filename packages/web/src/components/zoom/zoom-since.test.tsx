// @vitest-environment jsdom

import React from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ChangeBriefingResponse } from "@/lib/api/changes";
import { ZoomSincePanel, ZoomSinceSection, type ZoomSince } from "./zoom-since";

const BRIEFING: ChangeBriefingResponse = {
  window: { kind: "7d", since: "2026-12-02T00:00:00+00:00", until: "2026-12-09T00:00:00+00:00", changes: 5, production_changes: 4, components_touched: 3 },
  depth: "plain",
  themes: [
    {
      component: "static",
      title: "Static",
      root: "app/static",
      score: 0.9,
      highlight: true,
      signals: { lines: 40, changes: 2 },
      changes: [{ id: "pr-7", title: "Rework the menus", headline: "Menus open on hover" }],
      more_changes: 0,
    },
    {
      component: "misc",
      title: "Misc",
      root: null,
      score: 0.5,
      highlight: true,
      signals: { changes: 1 },
      changes: [{ id: "pr-8", title: "Tidy" }],
    },
  ],
  might_break: [
    { change_id: "pr-7", component: "static", kind: "api", change: "removed", path: "app/static/menu.js", symbol: "openMenu" },
    { change_id: "pr-8", component: "misc", kind: "api", change: "removed", path: "misc.py", symbol: "old" },
  ],
  might_break_total: 2,
  shape: { files: { added: 0, removed: 0, renamed: 0 }, files_added: [], dependencies: [], links: [] },
  other_changes: 2,
  ranked: [],
  coverage: { changes: 5, structure_read: 5, structure_pending: 0, summaries: 2 },
  prose_status: "off",
};

function since(over: Partial<ZoomSince> = {}): ZoomSince {
  return {
    marker: null,
    kind: "7d",
    setKind: () => {},
    briefing: BRIEFING,
    notFound: false,
    failed: false,
    light: { highlightIds: new Set(["D:static"]), ownerOf: new Map([["D:static", "static"]]), cardOf: new Map([["static", "D:static"]]), unplaced: ["misc"] },
    ...over,
  };
}

afterEach(cleanup);

describe("ZoomSincePanel", () => {
  it("lists the lit components; a placed one selects its card, an unplaced one says so", () => {
    const onPick = vi.fn();
    render(<ZoomSincePanel since={since()} onPick={onPick} />);
    expect(screen.getByText(/^5 changes · .* · 7 days up to/)).toBeTruthy();
    // Only the placed component is lit, so the note counts one.
    expect(screen.getByText(/The component that changed most is lit, everything else is faint\./)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Static" }));
    expect(onPick).toHaveBeenCalledWith("D:static");
    expect(screen.queryByRole("button", { name: /Misc/ })).toBeNull();
    expect(screen.getByText("(not on the map)")).toBeTruthy();
    expect(screen.getByText("40 production lines, 2 changes")).toBeTruthy();
  });

  it("says when the briefing could not be loaded instead of loading forever", () => {
    render(<ZoomSincePanel since={since({ briefing: undefined, failed: true, light: null })} onPick={() => {}} />);
    expect(screen.getByText("Could not load what changed. Try again in a moment.")).toBeTruthy();
  });

  it("says when the repository has no changes indexed", () => {
    render(<ZoomSincePanel since={since({ briefing: undefined, notFound: true, light: null })} onPick={() => {}} />);
    expect(screen.getByText("No changes indexed for this repository yet.")).toBeTruthy();
  });
});

describe("ZoomSinceSection", () => {
  it("shows a lit card's changes, counts and only its own might-break rows", () => {
    render(<ZoomSinceSection repoId="r1" briefing={BRIEFING} component="static" />);
    expect(screen.getByText("Since you looked: Static")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Menus open on hover" }).getAttribute("href")).toBe("/repos/r1/changes/pr-7");
    expect(screen.getByText("openMenu")).toBeTruthy();
    expect(screen.queryByText("old")).toBeNull();
  });

  it("never claims nothing breaks when the list was capped before this component", () => {
    const capped = { ...BRIEFING, might_break: BRIEFING.might_break.slice(1), might_break_total: 40 };
    render(<ZoomSinceSection repoId="r1" briefing={capped} component="static" />);
    expect(screen.queryByText("Nothing measured removes or breaks a public declaration.")).toBeNull();
    expect(screen.getByText(/lists the first 20 possible breaks/)).toBeTruthy();
  });

  it("renders nothing for a component outside the themes", () => {
    const { container } = render(<ZoomSinceSection repoId="r1" briefing={BRIEFING} component="views" />);
    expect(container.textContent).toBe("");
  });
});
