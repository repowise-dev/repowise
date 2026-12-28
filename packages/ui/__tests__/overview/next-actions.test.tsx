import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ActionsResponse, NextAction } from "@repowise-dev/types/actions";

import { NextActions, emptyState, groupByTier } from "../../src/overview/next-actions.js";
import { actionHref } from "../../src/overview/action-href.js";

function action(overrides: Partial<NextAction> = {}): NextAction {
  return {
    id: "act_1",
    rule: "fragile_file",
    tier: "plan",
    horizons: ["quarter"],
    severity: "high",
    title: "Raise test coverage on `src/a.py` from 62%",
    impact: "Changed 30 times in 90 days, and 9 of those commits were bug fixes.",
    why: [
      { label: "commits in 90 days", value: "30", basis: "measured" },
      { label: "line coverage", value: "Unknown, no report", basis: "unknown" },
    ],
    target: { kind: "file", path: "src/a.py", symbol: null },
    surface: "file",
    effort: "M",
    confidence: "high",
    value: 3,
    priority: 1.5,
    done_when: "Line coverage on this file reaches 80%.",
    command: null,
    marker: null,
    evidence_ids: [],
    evidence_total: 0,
    details: [],
    details_total: 0,
    commands: [],
    includes: [],
    fingerprint: "fp1",
    ...overrides,
  };
}

function response(week: NextAction[], quarter: NextAction[]): ActionsResponse {
  const horizon = (actions: NextAction[]) => ({
    actions,
    total: actions.length,
    hidden: 0,
    by_tier: actions.reduce<Record<string, number>>((acc, a) => {
      acc[a.tier] = (acc[a.tier] ?? 0) + 1;
      return acc;
    }, {}),
  });
  return {
    status: "available",
    anchor: "2026-09-28T09:45:08",
    week_start: "2026-09-21T09:45:08",
    context: {
      production_files: 100,
      active_authors_90d: 2,
      fix_commits_90d: 40,
      busy_threshold: 8,
      coverage: "unknown",
      history_too_short: false,
    },
    horizons: { week: horizon(week), quarter: horizon(quarter) },
    rules: [
      { rule: "fragile_file", status: "evaluated", reason: "", emitted: 1 },
      {
        rule: "knowledge_loss",
        status: "not_applicable",
        reason: "2 active authors in 90 days.",
        emitted: 0,
      },
    ],
    unavailable: {},
  };
}

/** Open one line of the list, and give back its row. */
function openItem(name: RegExp): HTMLElement {
  const line = screen.getAllByRole("button", { name }).find((b) => b.hasAttribute("aria-expanded"))!;
  fireEvent.click(line);
  return line.closest("li")!;
}

async function openDrawer(name: RegExp) {
  fireEvent.click(within(openItem(name)).getByRole("button", { name: /^Open details/ }));
  return screen.findByRole("dialog");
}

describe("NextActions", () => {
  it("lists a line per action, and opens the reason, the place and the effort on it", () => {
    render(<NextActions data={response([], [action({ title: "Split it" })])} hrefFor={() => null} />);
    const line = screen.getByRole("button", { name: "Split it" });
    expect(line).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText(/Changed 30 times/)).toBeNull();
    fireEvent.click(line);
    expect(line).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText(/Changed 30 times/)).toBeInTheDocument();
    expect(screen.getByText("src/a.py")).toBeInTheDocument();
    expect(screen.getByText(/Medium effort/)).toBeInTheDocument();
    fireEvent.click(line);
    expect(screen.queryByText(/Changed 30 times/)).toBeNull();
  });

  it("sets paths in mono and leads with the time frame that has work", () => {
    render(<NextActions data={response([], [action()])} hrefFor={() => "/x"} />);
    const row = openItem(/^Raise test coverage/);
    expect(within(row).getByText("src/a.py").tagName).toBe("CODE");
    expect(screen.getByRole("radio", { name: /^90 days/ })).toHaveAttribute(
      "aria-checked",
      "true",
    );
    // The why figures live in the drawer, not on the row.
    expect(within(row).queryByText("Unknown, no report")).toBeNull();
  });

  it("switches horizon with the segmented control", () => {
    const now = action({ id: "act_now", tier: "act_now", severity: "critical", horizons: ["week"], title: "Clean up `b.ts`" });
    render(<NextActions data={response([now], [action()])} hrefFor={() => null} />);
    expect(screen.getByText("Now")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("radio", { name: /^90 days/ }));
    expect(screen.getByText("Worth planning")).toBeInTheDocument();
    expect(screen.queryByText("Now")).not.toBeInTheDocument();
  });

  it("explains an empty time frame instead of rendering nothing", () => {
    render(<NextActions data={response([], [])} hrefFor={() => null} />);
    expect(screen.getByText(/none of them produced work/)).toBeInTheDocument();
    expect(screen.getByText("2 active authors in 90 days.")).toBeInTheDocument();
  });

  it("removes a dismissed row at once and sends its fingerprint", async () => {
    const onSetState = vi.fn().mockResolvedValue(undefined);
    render(
      <NextActions data={response([], [action()])} hrefFor={() => null} onSetState={onSetState} />,
    );
    openItem(/^Raise test coverage/);
    fireEvent.click(screen.getByRole("button", { name: /More for Raise test coverage/ }));
    fireEvent.click(await screen.findByText("Dismiss"));
    expect(screen.queryByText(/Raise test coverage/)).not.toBeInTheDocument();
    await waitFor(() => expect(onSetState).toHaveBeenCalledTimes(1));
    expect(onSetState.mock.calls[0]?.[1]).toBe("dismissed");
    expect(onSetState.mock.calls[0]?.[0].fingerprint).toBe("fp1");
  });

  it("still says everything is answered once the re-read view drops the row", async () => {
    const onSetState = vi.fn().mockResolvedValue(undefined);
    const before = response([], [action()]);
    const { rerender } = render(
      <NextActions data={before} hrefFor={() => null} onSetState={onSetState} />,
    );
    const chip = () => screen.getByRole("radio", { name: /^90 days/ });
    expect(chip()).toHaveTextContent("1");
    openItem(/^Raise test coverage/);
    fireEvent.click(screen.getByRole("button", { name: /More for Raise test coverage/ }));
    fireEvent.click(await screen.findByText("Dismiss"));
    // Until the re-read lands, the count stays with the view, as the sentence does.
    expect(chip()).toHaveTextContent("1");
    await waitFor(() => expect(onSetState).toHaveBeenCalledTimes(1));

    const after = response([], []);
    after.horizons.quarter.hidden = 1;
    rerender(<NextActions data={after} hrefFor={() => null} onSetState={onSetState} />);
    expect(screen.getByText(/You have answered everything listed here/)).toBeInTheDocument();
    expect(screen.queryByText(/none of them produced work/)).toBeNull();
    expect(chip()).toHaveTextContent("0");
    // The other time frame held nothing to answer, so it reads as empty.
    fireEvent.click(screen.getByRole("radio", { name: /^7 days/ }));
    expect(screen.getByText(/none of them produced work/)).toBeInTheDocument();
  });

  it("brings a row back when the write fails", async () => {
    const onSetState = vi.fn().mockRejectedValue(new Error("nope"));
    render(
      <NextActions data={response([], [action()])} hrefFor={() => null} onSetState={onSetState} />,
    );
    openItem(/^Raise test coverage/);
    fireEvent.click(screen.getByRole("button", { name: /More for Raise test coverage/ }));
    fireEvent.click(await screen.findByText("Snooze for 14 days"));
    await waitFor(() => expect(screen.getByText(/Raise test coverage/)).toBeInTheDocument());
  });

  it("shows the top rows first, then Show all", () => {
    const many = [1, 2, 3, 4].map((n) => action({ id: `a${n}`, title: `Fix item ${n}`, horizons: ["week"] }));
    render(<NextActions data={response(many, [])} hrefFor={() => null} preview={3} />);
    expect(screen.getAllByRole("listitem")).toHaveLength(3);
    fireEvent.click(screen.getByRole("button", { name: "Show all 4" }));
    expect(screen.getAllByRole("listitem")).toHaveLength(4);
  });

  it("says so in one line when no time frame holds work, naming the open setup steps", () => {
    const setupOnly = action({ id: "s1", tier: "improve_signal", horizons: ["week", "quarter"] });
    render(
      <NextActions
        data={response([setupOnly], [setupOnly])}
        hrefFor={() => null}
        emptyLine=""
        setupHref="/repos/r/settings/setup"
      />,
    );
    expect(
      screen.getByText(/No priority fixes in the 1 check that ran\. 1 setup step would let Repowise check more\./),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Open setup/ })).toHaveAttribute("href", "/repos/r/settings/setup");
    expect(screen.queryByRole("listitem")).toBeNull();
    expect(screen.queryByRole("radiogroup")).toBeNull();
  });

  it("claims a clean result only when every check ran", () => {
    render(<NextActions data={response([], [])} hrefFor={() => null} emptyLine="" />);
    expect(screen.getByText("No priority fixes found. Repowise ran 1 check over this index.")).toBeInTheDocument();
    expect(screen.queryByText(/Nothing to do/)).toBeNull();
  });

  it("names the checks that did not run instead of reading as clean", () => {
    const data = { ...response([], []), unavailable: { git_history: "no git metadata" } };
    render(
      <NextActions data={data} hrefFor={() => null} emptyLine="" unavailableHint="Run repowise update." />,
    );
    expect(
      screen.getByText(/No priority fixes in the 1 check that ran\. Not checked: git history\. Run repowise update\./),
    ).toBeInTheDocument();
    expect(screen.queryByText(/No priority fixes found/)).toBeNull();
  });

  it("opens on a deep link's time frame with every row listed, under its anchor", () => {
    const many = ["a", "b", "c", "d"].map((id) => action({ id, horizons: ["week", "quarter"], tier: "plan" }));
    window.location.hash = "#do-next";
    const { container } = render(
      <NextActions
        data={response(many, many)}
        hrefFor={() => null}
        preview={3}
        initialHorizon="quarter"
        initialExpanded
        id="do-next"
      />,
    );
    expect(screen.getByRole("radio", { name: /^90 days/ })).toHaveAttribute("aria-checked", "true");
    expect(screen.getAllByRole("listitem")).toHaveLength(4);
    expect(container.querySelector("section#do-next")).not.toBeNull();
    // Landing on the anchor puts focus on the heading's toggle.
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Do next" }));
    window.location.hash = "";
  });

  it("renders nothing for a server that predates actions", () => {
    const { container } = render(<NextActions data={null} hrefFor={() => null} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("renders open but foldable by default, with the time frame under the summary", () => {
    render(<NextActions data={response([], [action()])} hrefFor={() => null} />);
    // The heading holds the toggle, never sits inside a <summary>.
    const heading = screen.getByRole("heading", { level: 2, name: "Do next" });
    expect(within(heading).getByRole("button", { name: "Do next" })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("radio", { name: /^90 days/ })).toBeInTheDocument();
    expect(screen.queryByText(/suggested/)).toBeNull();
  });

  it("folds behind its heading with a count when defaultOpen is false", () => {
    const now = action({ id: "act_now", tier: "act_now", horizons: ["week"], title: "Clean up `b.ts`" });
    render(
      <NextActions
        data={response([now], [action(), action({ id: "act_2" })])}
        hrefFor={() => null}
        defaultOpen={false}
      />,
    );
    // The count is the default time frame's, the same one its chip shows.
    const toggle = screen.getByRole("button", { name: "Do next · 1" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("radio", { name: /^90 days/ })).toBeNull();

    fireEvent.click(toggle);
    fireEvent.click(screen.getByRole("radio", { name: /^90 days/ }));
    expect(screen.getByRole("radio", { name: /^90 days/ })).toHaveAttribute("aria-checked", "true");
    // The title follows the time frame, and the section the user opened stays open.
    expect(screen.getByRole("button", { name: "Do next · 2" })).toHaveAttribute("aria-expanded", "true");
  });
});

describe("the row prompt", () => {
  it("opens the agent prompt from the row without opening the drawer", async () => {
    const loadPrompt = vi.fn().mockResolvedValue("Prompt from core");
    render(<NextActions data={response([], [action()])} hrefFor={() => null} loadPrompt={loadPrompt} />);
    openItem(/^Raise test coverage/);
    fireEvent.click(screen.getByRole("button", { name: /Copy prompt: Raise test coverage/ }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("Prompt from core")).toBeInTheDocument();
    expect(within(dialog).queryByText("Why it is on the list")).toBeNull();
    expect(loadPrompt).toHaveBeenCalledWith(action(), expect.any(String));
  });

  it("is absent when the host has no prompt", () => {
    render(<NextActions data={response([], [action()])} hrefFor={() => null} />);
    expect(screen.queryByRole("button", { name: /Copy prompt/ })).toBeNull();
  });
});

describe("the action drawer", () => {
  it("opens from the line with the evidence link, the facts and the prompt", async () => {
    const loadPrompt = vi.fn().mockResolvedValue("Prompt from core");
    render(
      <NextActions
        data={response([], [action()])}
        hrefFor={() => "/repos/r/files/src/a.py"}
        loadPrompt={loadPrompt}
      />,
    );
    const dialog = await openDrawer(/^Raise test coverage/);
    expect(within(dialog).getByRole("link", { name: /Open the file/ })).toHaveAttribute(
      "href",
      "/repos/r/files/src/a.py",
    );
    expect(within(dialog).getByText("Why it is on the list")).toBeInTheDocument();
    expect(within(dialog).getByText("Not measured.")).toBeInTheDocument();
    expect(await within(dialog).findByText("Prompt from core")).toBeInTheDocument();
    expect(loadPrompt).toHaveBeenCalledWith(action(), expect.any(String));
    expect(within(dialog).getByRole("button", { name: /Copy prompt/ })).toBeEnabled();
  });

  it("leaves the prompt out when the host cannot load one", async () => {
    render(<NextActions data={response([], [action()])} hrefFor={() => null} />);
    const dialog = await openDrawer(/^Raise test coverage/);
    expect(within(dialog).queryByText("Hand it to an agent")).toBeNull();
    expect(within(dialog).queryByRole("button", { name: /Copy prompt/ })).toBeNull();
  });
});

describe("the status sentence", () => {
  it("renders the sentence core wrote for the open time frame", () => {
    const data = {
      ...response([], [action()]),
      summary: { week: "Core wording, week.", quarter: "Core wording, quarter." },
    };
    render(<NextActions data={data} hrefFor={() => null} />);
    expect(screen.getByText("Core wording, quarter.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("radio", { name: /^7 days/ }));
    expect(screen.getByText("Core wording, week.")).toBeInTheDocument();
  });

  it("words the sentence locally for a view that carries no summary", () => {
    const now = action({ id: "n", tier: "act_now", horizons: ["week"] });
    render(<NextActions data={response([now], [action()])} hrefFor={() => null} />);
    expect(
      screen.getByText("1 thing worth doing in the 7 days to Sep 28, the last indexed commit, 1 of them now."),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("radio", { name: /^90 days/ }));
    expect(
      screen.getByText("1 thing worth doing in the 90 days to Sep 28, the last indexed commit."),
    ).toBeInTheDocument();
  });

  it("names the anchor's own day whatever the offset or the viewer's timezone", () => {
    for (const anchor of ["2026-09-28T23:30:00-07:00", "2026-09-28T00:15:00Z"]) {
      const data = { ...response([action({ horizons: ["week"] })], []), anchor };
      const { unmount } = render(<NextActions data={data} hrefFor={() => null} />);
      expect(
        screen.getByText("1 thing worth doing in the 7 days to Sep 28, the last indexed commit."),
      ).toBeInTheDocument();
      unmount();
    }
  });

  it("counts setup steps beside the work in the sentence, the tab and the folded heading", () => {
    const now = action({ id: "n", tier: "act_now", horizons: ["week"] });
    const steps = ["s1", "s2"].map((id) =>
      action({ id, tier: "improve_signal", rule: "sync_hook_missing", horizons: ["week"] }),
    );
    const { container } = render(
      <NextActions data={response([now, ...steps], [])} hrefFor={() => null} defaultOpen={false} />,
    );
    expect(
      screen.getByText(
        "1 thing worth doing in the 7 days to Sep 28, the last indexed commit, 1 of them now · 2 setup steps.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Do next · 1 · 2 setup steps" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Do next · 1 · 2 setup steps" }));
    expect(within(container).getByRole("radio", { name: /^7 days/ })).toHaveTextContent("1 + 2");
  });

  it("points to the other time frame when the open one is clear and no summary is sent", () => {
    render(<NextActions data={response([], [action()])} hrefFor={() => null} />);
    fireEvent.click(screen.getByRole("radio", { name: /^7 days/ }));
    expect(
      screen.getByText(
        "Nothing needs you in the 7 days to Sep 28, the last indexed commit. 1 thing is worth planning over 90 days.",
      ),
    ).toBeInTheDocument();
  });
});

describe("actionHref", () => {
  it("routes each surface to the page that holds its evidence", () => {
    expect(actionHref(action(), "/repos/r")).toBe("/repos/r/files/src/a.py");
    expect(
      actionHref(action({ surface: "performance", evidence_ids: ["perf2_x"] }), "/repos/r"),
    ).toBe("/repos/r/code-health?tab=performance&opportunity=perf2_x");
    expect(
      actionHref(action({ surface: "performance", evidence_ids: ["perf2_x"] }), "/repos/r", {
        performancePath: "production",
      }),
    ).toBe("/repos/r/production?opportunity=perf2_x");
    expect(
      actionHref(action({ surface: "performance", evidence_ids: [] }), "/repos/r", {
        performancePath: "production",
      }),
    ).toBe("/repos/r/production");
    expect(
      actionHref(
        action({ surface: "decisions", target: { kind: "decision", path: "d1", symbol: null } }),
        "/repos/r",
      ),
    ).toBe("/repos/r/decisions/d1");
    expect(
      actionHref(action({ surface: "setup", rule: "sync_hook_missing" }), "/repos/r"),
    ).toBe("/repos/r/settings/setup#sync_hook_missing");
  });
});

describe("the fix_first rule", () => {
  // Shaped the way core's `fix_first` rule emits a Fix-first item: title and
  // why verbatim, the gain first among the facts, the steps as evidence.
  const fixFirst = action({
    id: "act_fix",
    rule: "fix_first",
    tier: "act_now",
    horizons: ["week", "quarter"],
    title: "Extract lines 60-122 of quick_repo_scan into compute_info",
    impact: "quick_repo_scan: CCN 15, 44 lines, nests 3 deep; 4 files use it, changed 5 times in 90 days.",
    why: [
      { label: "gain", value: "+1.7 health on this file", basis: "inferred" },
      { label: "files that use it", value: "4", basis: "measured" },
    ],
    target: {
      kind: "symbol",
      path: "packages/cli/src/repowise/cli/ui/repo_scanner.py",
      symbol: "quick_repo_scan",
    },
    surface: "findings",
    effort: "S",
    done_when: "It leaves Fix first on the next update.",
    details: [
      {
        path: "packages/cli/src/repowise/cli/ui/repo_scanner.py",
        line: 60,
        symbol: null,
        marker: null,
        severity: null,
        reason: "Extract lines 60-122 of quick_repo_scan into compute_info(repo_path) -> info",
        ref: null,
      },
    ],
    details_total: 1,
    commands: [
      {
        purpose: "The full item: steps, tests to run, risk",
        mcp: 'get_health(fix_id="fix1_2b0e5c0acbb469f46aa9")',
        cli: "repowise health",
      },
    ],
  });

  it("keeps the row to title and file:line, and opens the why in the drawer", async () => {
    render(<NextActions data={response([fixFirst], [])} hrefFor={() => null} />);
    const row = openItem(/^Extract lines 60-122/);
    expect(within(row).getByText("packages/cli/src/repowise/cli/ui/repo_scanner.py:60")).toBeInTheDocument();
    expect(within(row).queryByText("+1.7 health on this file")).toBeNull();
    fireEvent.click(within(row).getByRole("button", { name: /^Open details/ }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("+1.7 health on this file")).toBeInTheDocument();
  });

  it("hands the item to the host's prompt, and no hot-path copy remains", async () => {
    const loadPrompt = vi.fn().mockResolvedValue("Extract lines 60-122 of quick_repo_scan");
    render(<NextActions data={response([fixFirst], [])} hrefFor={() => null} loadPrompt={loadPrompt} />);
    const dialog = await openDrawer(/^Extract lines 60-122/);
    await within(dialog).findByText("Extract lines 60-122 of quick_repo_scan");
    expect(loadPrompt).toHaveBeenCalledWith(fixFirst, expect.any(String));
    expect(document.body.textContent).not.toMatch(/hot path/i);
  });

  it("adds no location line when the title already names the file", () => {
    render(<NextActions data={response([], [action()])} hrefFor={() => null} />);
    const row = openItem(/^Raise test coverage/);
    expect(within(row).queryByText("src/a.py:")).toBeNull();
    expect(within(row).getAllByText("src/a.py").length).toBe(1);
  });
});

describe("host-configurable hints", () => {
  const unavailable = (): ActionsResponse => ({
    ...response([], [action()]),
    unavailable: { coverage: "no report" },
  });
  const withCli = () =>
    action({
      commands: [
        { purpose: "See the file", cli: "repowise get-risk src/a.py", mcp: "get_risk(src/a.py)" },
      ],
    } as Partial<NextAction>);

  it("shows the repowise update hint by default", () => {
    render(<NextActions data={unavailable()} hrefFor={() => null} />);
    expect(screen.getByText("repowise update").tagName).toBe("CODE");
    expect(screen.getByText(/to include them\./)).toBeInTheDocument();
  });

  it("hides the hint sentence when unavailableHint is null", () => {
    render(<NextActions data={unavailable()} hrefFor={() => null} unavailableHint={null} />);
    expect(screen.getByText(/Not checked: coverage\./)).toBeInTheDocument();
    expect(screen.queryByText("repowise update")).toBeNull();
  });

  it("renders a custom hint in place of the default", () => {
    render(
      <NextActions data={unavailable()} hrefFor={() => null} unavailableHint="Ask your admin." />,
    );
    expect(screen.getByText(/Ask your admin\./)).toBeInTheDocument();
    expect(screen.queryByText("repowise update")).toBeNull();
  });

  it("shows CLI command lines by default and hides them with showCliCommands=false", async () => {
    const data = response([], [withCli()]);
    const { unmount } = render(<NextActions data={data} hrefFor={() => null} />);
    await openDrawer(/^Raise test coverage/);
    expect(await screen.findByText("repowise get-risk src/a.py")).toBeInTheDocument();
    unmount();
    render(<NextActions data={data} hrefFor={() => null} showCliCommands={false} />);
    const dialog = await openDrawer(/^Raise test coverage/);
    expect(within(dialog).queryByText("repowise get-risk src/a.py")).toBeNull();
    expect(within(dialog).getByText(/get_risk\(src\/a\.py\)/)).toBeInTheDocument();
  });
});

describe("groupByTier", () => {
  it("gives each tier one heading, in tier order, whatever the row order", () => {
    const rows = [
      action({ id: "p1", tier: "plan" }),
      action({ id: "n1", tier: "act_now" }),
      action({ id: "p2", tier: "plan" }),
    ];
    expect(groupByTier(rows).map(([tier, items]) => [tier, items.map((a) => a.id)])).toEqual([
      ["act_now", ["n1"]],
      ["plan", ["p1", "p2"]],
    ]);
  });

  it("keeps rows of a tier it does not know, in a trailing group", () => {
    const rows = [
      action({ id: "x1", tier: "someday" as NextAction["tier"] }),
      action({ id: "p1", tier: "plan" }),
    ];
    expect(groupByTier(rows).map(([tier, items]) => [tier, items.map((a) => a.id)])).toEqual([
      ["plan", ["p1"]],
      ["someday", ["x1"]],
    ]);
  });
});

describe("emptyState", () => {
  it("is partial whenever a check could not run, even with setup steps open", () => {
    const step = action({ id: "s", tier: "improve_signal", horizons: ["week"] });
    const data = { ...response([step], []), unavailable: { coverage: "no report" } };
    expect(emptyState(data)).toEqual({ kind: "partial", checks: 1, missing: ["coverage"] });
  });

  it("counts setup steps from the server's setup facts when it read them", () => {
    const step = action({ id: "s", tier: "improve_signal", horizons: ["week"] });
    const data = { ...response([step], []), setup: { open: 3, offer: null, dismissed: false } } as ActionsResponse;
    expect(emptyState(data)).toEqual({ kind: "setup", checks: 1, steps: 3 });
  });

  it("never reads as clean when no check ran", () => {
    const data = { ...response([], []), rules: [] };
    expect(emptyState(data)).toEqual({ kind: "unchecked", missing: [] });
    const notApplicable = {
      ...response([], []),
      rules: [{ rule: "knowledge_loss", status: "not_applicable", reason: "", emitted: 0 }],
    } as ActionsResponse;
    expect(emptyState(notApplicable)).toEqual({ kind: "unchecked", missing: [] });
    // Unavailable checks and none that ran: still not a clean result, and not "the 0 checks that ran".
    const noneRan = { ...data, unavailable: { git_history: "no git" } };
    expect(emptyState(noneRan)).toEqual({ kind: "unchecked", missing: ["git_history"] });
    render(<NextActions data={data} hrefFor={() => null} emptyLine="" />);
    expect(screen.getByText("Repowise has not run its checks over this index yet.")).toBeInTheDocument();
    expect(screen.queryByText(/No priority fixes/)).toBeNull();
  });

  it("is complete when every check ran and nothing is open", () => {
    expect(emptyState(response([], []))).toEqual({ kind: "complete", checks: 1, answered: 0 });
  });

  it("is partial when a rule reports itself unavailable", () => {
    const data = {
      ...response([], []),
      rules: [
        { rule: "fragile_file", status: "evaluated", reason: "", emitted: 0 },
        { rule: "sync_hook_missing", status: "unavailable", reason: "no git", emitted: 0 },
      ],
    } as ActionsResponse;
    expect(emptyState(data)).toEqual({ kind: "partial", checks: 1, missing: ["sync_hook_missing"] });
  });

  it("names the work the reader answered beside a clean result", () => {
    const base = response([], []);
    const data = { ...base, horizons: { ...base.horizons, quarter: { ...base.horizons.quarter, hidden: 2 } } };
    render(<NextActions data={data} hrefFor={() => null} emptyLine="" />);
    expect(screen.getByText(/No priority fixes found\..*2 actions answered/)).toBeInTheDocument();
  });
});
