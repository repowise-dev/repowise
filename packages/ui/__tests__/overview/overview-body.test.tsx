import { describe, expect, it } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import type { PeriodHealthSummaryResponse, WinsResponse } from "@repowise-dev/types/history";
import type { ActionsResponse } from "@repowise-dev/types/actions";
import type { OverviewSummaryResponse } from "@repowise-dev/types/overview";

import { AttentionAreas } from "../../src/overview/attention-areas.js";
import { HealthLede } from "../../src/overview/health-lede.js";
import { OverviewBody } from "../../src/overview/overview-body.js";
import { buildExplore, buildReads, hasActNow, inventoryRows } from "../../src/overview/overview-model.js";

const NOW = new Date("2026-12-01T12:00:00Z");

function summary(): OverviewSummaryResponse {
  return {
    repo: {
      id: "r1",
      name: "acme",
      local_path: "/src/acme",
      default_branch: "main",
      head_commit: "abc1234",
      updated_at: null,
    },
    stats: {
      file_count: 6328,
      symbol_count: 40000,
      entry_point_count: 12,
      doc_page_count: 300,
      doc_prose_page_count: 200,
      doc_coverage_pct: 80,
      freshness_score: 90,
      dead_export_count: 42,
      hotspot_count: 1059,
      silo_count: 3,
      module_count: 20,
      total_nloc: 500000,
      deltas: { average_health: null, hotspot_health: null, file_count: null },
    },
    health: {
      average_health: 8.04,
      hotspot_health: 6.66,
      maintainability_average: 8.6,
      performance_average: 9.7,
      worst_performer_path: null,
      worst_performer_score: null,
      open_findings: 10,
      severity_breakdown: {},
      last_indexed_at: null,
      snapshot_count: 1,
      history: [],
    },
    languages: [{ language: "python", file_count: 6000 }],
    attention: [],
    onboarding_targets: [],
    top_hotspots: [],
    recent_decisions: [
      { id: "d1", title: "Use SQLite", status: "active", source: "adr", created_at: null },
    ],
    savings: { available: true, saved_input_tokens: 5_000_000, inferred_saved_input_tokens: 10 },
    sync: {
      last_sync_at: null,
      last_resync_at: null,
      last_sync_model: null,
      active_job_id: null,
      page_count: 300,
      index_storage_bytes: 1_000_000,
    },
  } as unknown as OverviewSummaryResponse;
}

describe("HealthLede", () => {
  it("leads with the score and one hotspot reading, without the other pillars", () => {
    render(
      <HealthLede
        score={8.04}
        maintainability={8.6}
        performance={9.7}
        hotspotHealth={6.66}
        hotspotCount={1059}
        fileCount={6328}
        href="/h"
      />,
    );
    expect(screen.getByText("8.0")).toBeInTheDocument();
    expect(screen.getByText("6.6")).toBeInTheDocument();
    expect(document.body.textContent).toMatch(/Hotspots average 6\.6, the place fixes pay off most\./);
    expect(document.body.textContent).not.toMatch(/maintainability|performance|8\.6|9\.7/i);
    expect(screen.getByRole("button", { name: "What Code health means" })).toBeInTheDocument();
  });

  it("names hotspots that hold up as a good state", () => {
    render(<HealthLede score={7} hotspotHealth={7.5} hotspotCount={3} fileCount={10} href="/h" />);
    expect(document.body.textContent).toMatch(/as healthy as the rest of the code/);
  });

  it("takes its words as props", () => {
    render(
      <HealthLede
        score={7}
        hotspotHealth={5}
        hotspotCount={3}
        fileCount={10}
        href="/h"
        copy={{ reportLink: "Rapport", hotspotReading: (f) => <>Points chauds {f}</> }}
      />,
    );
    expect(screen.getByText("Rapport")).toBeInTheDocument();
    expect(document.body.textContent).toMatch(/Points chauds 5\.0/);
  });
});

describe("buildReads", () => {
  it("keeps documentation and drops savings, dead code and index size", () => {
    const keys = buildReads(summary(), { base: "/r", costs: "/r/costs", settings: "/r/s" }).map(
      (r) => r.key,
    );
    expect(keys).toEqual(["docs"]);
  });
});

describe("OverviewBody", () => {
  it("is short: no ribbon, recent activity or composition, and renders the wins slot", () => {
    render(
      <OverviewBody
        summary={summary()}
        routes={{ base: "/r" }}
        commits={[]}
        totalNloc={500000}
        slots={{ wins: <p>Recent wins here</p> }}
      />,
    );
    expect(screen.getByText("Recent wins here")).toBeInTheDocument();
    for (const gone of ["Recent activity", "Composition", "Lines of code", "Estimated agent savings", "Dead code"]) {
      expect(screen.queryByText(gone)).toBeNull();
    }
    expect(screen.getByRole("link", { name: /Decisions/ })).toHaveAttribute("href", "/r/decisions");
  });

  it.each([
    ["what changed before Do next", false, ["Last 7 days", "DO NEXT", "WINS"]],
    ["Do next before what changed when something cannot wait", true, ["DO NEXT", "WINS", "Last 7 days"]],
  ])("puts %s, between the snapshot and the ask box", (_name, actNow, middle) => {
    const { container } = render(
      <OverviewBody
        summary={{
          ...summary(),
          attention_summary: { total: 1, areas: [] },
          attention: [{ id: "health-a.py", type: "hotspot", title: "x", target: "a.py", severity: "high", score: 1 }],
        } as unknown as OverviewSummaryResponse}
        routes={{ base: "/r" }}
        now={NOW}
        actNow={actNow}
        slots={{
          startHere: <p>START HERE</p>,
          currentChange: <p>CURRENT CHANGE</p>,
          ask: <p>ASK</p>,
          actions: <p>DO NEXT</p>,
          wins: <p>WINS</p>,
          nextStep: <p>NEXT STEP</p>,
          trailing: <p>PUBLISH</p>,
        }}
      />,
    );
    const text = container.textContent ?? "";
    const order = [
      "CURRENT CHANGE",
      "NEXT STEP",
      "Code health",
      ...middle,
      "ASK",
      "All findings by area",
      "Explore this codebase",
      "PUBLISH",
    ].map((s) => text.indexOf(s));
    expect(order.every((i) => i >= 0)).toBe(true);
    expect([...order].sort((a, b) => a - b)).toEqual(order);
    // The report's Start here stays on the report page.
    expect(text).not.toContain("START HERE");
  });

  it("keeps the attention areas before what changed for a host without actions", () => {
    const { container } = render(
      <OverviewBody
        summary={{
          ...summary(),
          attention: [{ id: "health-a.py", type: "hotspot", title: "x", target: "a.py", severity: "high", score: 1 }],
        } as unknown as OverviewSummaryResponse}
        routes={{ base: "/r" }}
        now={NOW}
        slots={{ wins: <p>WINS</p> }}
      />,
    );
    const text = container.textContent ?? "";
    const order = ["Needs attention", "WINS", "Last 7 days"].map((s) => text.indexOf(s));
    expect(order.every((i) => i >= 0)).toBe(true);
    expect([...order].sort((a, b) => a - b)).toEqual(order);
  });

  it("knows a work list that cannot wait by the Now tier of the week it opens on", () => {
    const view = (week: object, quarter: object) =>
      ({ horizons: { week: { by_tier: week }, quarter: { by_tier: quarter } } }) as unknown as ActionsResponse;
    expect(hasActNow(view({ act_now: 1 }, {}))).toBe(true);
    expect(hasActNow(view({ plan: 3 }, { act_now: 1 }))).toBe(false);
    expect(hasActNow(view({ plan: 3, act_now: 0 }, { plan: 9 }))).toBe(false);
    expect(hasActNow(null)).toBe(false);
  });

  it("shows each standing figure with its context and a door to its page, and leaves them out of Explore", () => {
    const withCounts = {
      ...summary(),
      health: {
        ...summary().health,
        band: "good",
        defect_accuracy: { k: 20, hits: 12, lift: 3.2, base_rate: 0.17, window_days: 180 },
      },
      explore: {
        decisions: { total: 12, accepted: 7, candidates: 4, needs_review: 1 },
        refactoring: { opportunities_total: 9, files_total: 9 },
        ownership: { sole_owned_files: 41 },
        security: { total: 10, source: 3, source_high: 1, elsewhere: 7 },
        coverage: { line_coverage_pct: 81.25, ingested_at: null },
      },
    } as unknown as OverviewSummaryResponse;
    render(<OverviewBody summary={withCounts} routes={{ base: "/r", report: "/r/report" }} now={NOW} />);
    const s = within(screen.getByRole("region", { name: "Where the codebase stands" }));
    expect(s.getByText("8.0")).toBeInTheDocument();
    expect(s.getByText("Good")).toBeInTheDocument();
    expect(
      s.getByText("In past history, the lowest-scoring files needed bug fixes 3.2× as often as the 17% baseline"),
    ).toBeInTheDocument();
    // Two doors with named destinations, not two "report" links.
    expect(s.getByRole("link", { name: /Explore code health/ })).toHaveAttribute("href", "/r/code-health");
    expect(s.getByRole("link", { name: /View repository report/ })).toHaveAttribute("href", "/r/report");
    // Units in the labels, and each whole figure (caption included) is the link.
    expect(s.getByRole("link", { name: /^Hotspot health/ })).toHaveTextContent("6.6/ 10");
    expect(s.getByRole("link", { name: /^Security findings/ })).toHaveAttribute("href", "/r/security");
    expect(s.getByRole("link", { name: /^Security findings/ })).toHaveTextContent("in your code, not tests · 1 high");
    expect(s.getByRole("link", { name: /^Line coverage/ })).toHaveTextContent("81.3%");
    expect(s.getByRole("link", { name: /^Single-author files/ })).toHaveTextContent("of 6,328 files");
    expect(s.getByRole("link", { name: /^Documentation pages/ })).toHaveTextContent("200 with model-written prose");
    // Explore keeps the doors the snapshot does not open.
    expect(screen.queryByRole("link", { name: /Code health map/ })).toBeNull();
    expect(screen.getByRole("link", { name: /^Decisions/ })).toHaveTextContent("7 in force, 1 to review");
    expect(screen.getByRole("link", { name: /^Refactoring/ })).toHaveTextContent("9 open opportunities");
    // The sidebar already lists every page, so Explore keeps no line of further doors.
    expect(screen.queryByText("Also")).toBeNull();
  });

  it("offers chat as the one further door only to a host with no ask box", () => {
    const { unmount } = render(<OverviewBody summary={summary()} routes={{ base: "/r", chat: "/r/chat" }} now={NOW} />);
    expect(screen.getByRole("link", { name: "Chat" })).toHaveAttribute("href", "/r/chat");
    unmount();
    render(
      <OverviewBody summary={summary()} routes={{ base: "/r", chat: "/r/chat" }} now={NOW} slots={{ ask: <p>ASK</p> }} />,
    );
    expect(screen.queryByRole("link", { name: "Chat" })).toBeNull();
  });

  it("keeps a host's deprecated beforeExplore slot, now last", () => {
    const { container } = render(
      <OverviewBody
        summary={summary()}
        routes={{ base: "/r" }}
        now={NOW}
        slots={{ header: <p>HEADER</p>, afterReads: <p>CONNECT</p>, beforeExplore: <p>COVERAGE PANEL</p> }}
      />,
    );
    const text = container.textContent ?? "";
    const order = ["HEADER", "CONNECT", "Code health", "Explore this codebase", "COVERAGE PANEL"].map((s) => text.indexOf(s));
    expect(order.every((i) => i >= 0)).toBe(true);
    expect([...order].sort((a, b) => a - b)).toEqual(order);
  });

  it("keeps the Docs door while the snapshot has no documentation figure", () => {
    const noDocs = {
      ...summary(),
      stats: { ...summary().stats, doc_page_count: 0, doc_prose_page_count: 0 },
      sync: { ...summary().sync, page_count: 0 },
    } as unknown as OverviewSummaryResponse;
    render(<OverviewBody summary={noDocs} routes={{ base: "/r" }} now={NOW} />);
    expect(screen.queryByRole("link", { name: /^Documentation pages/ })).toBeNull();
    expect(screen.getByRole("link", { name: "Docs" })).toHaveAttribute("href", "/r/docs");
  });

  it("links the inventory to Code Health's ranked fixes", () => {
    render(
      <OverviewBody
        summary={{
          ...summary(),
          attention_summary: { total: 1, areas: [] },
          attention: [{ id: "health-a.py", type: "hotspot", title: "x", target: "a.py", severity: "high", score: 1 }],
        } as unknown as OverviewSummaryResponse}
        routes={{ base: "/r" }}
        now={NOW}
        slots={{ actions: <p>DO NEXT</p> }}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "All findings by area" }));
    expect(screen.getByRole("link", { name: /View ranked health fixes/ })).toHaveAttribute("href", "/r/code-health#fix-first");
  });

  it("takes the single-author files from the files that count reads, not the graph's", () => {
    const base = summary();
    const counted = {
      ...base,
      explore: { ...base.explore, ownership: { sole_owned_files: 41, tracked_files: 48 } },
    } as unknown as OverviewSummaryResponse;
    render(<OverviewBody summary={counted} routes={{ base: "/r" }} now={NOW} />);
    expect(screen.getByRole("link", { name: /^Single-author files/ })).toHaveTextContent("of 48 files");
  });

  it("keeps an Explore door when the snapshot figure that would open it is absent", () => {
    const noOwnership = {
      ...summary(),
      explore: { decisions: null, refactoring: null, ownership: null, security: null, coverage: null },
    } as unknown as OverviewSummaryResponse;
    render(<OverviewBody summary={noOwnership} routes={{ base: "/r" }} now={NOW} />);
    expect(screen.queryByRole("link", { name: /^Single-author files/ })).toBeNull();
    expect(screen.getByRole("link", { name: /^Ownership/ })).toHaveAttribute("href", "/r/owners");
  });

  it("puts optional steps on the figure they would fill, as a quiet link", () => {
    const noReport = {
      ...summary(),
      explore: { decisions: null, refactoring: null, ownership: null, security: null, coverage: null },
    } as unknown as OverviewSummaryResponse;
    const prompts = {
      tests: { label: "add one", href: "/r/setup#coverage" },
      docs: { label: "write the rest", href: "/r/setup#model" },
    };
    const { unmount } = render(
      <OverviewBody summary={noReport} routes={{ base: "/r" }} now={NOW} snapshotPrompts={prompts} />,
    );
    expect(screen.getByText(/No coverage report yet/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "add one" })).toHaveAttribute("href", "/r/setup#coverage");
    expect(screen.getByRole("link", { name: "write the rest" })).toHaveAttribute("href", "/r/setup#model");
    unmount();
    // No prompt without the host's step, and no tests figure without a tests page.
    render(<OverviewBody summary={noReport} routes={{ base: "/r", tests: null }} now={NOW} />);
    expect(screen.queryByRole("link", { name: /^Tests/ })).toBeNull();
    expect(screen.queryByRole("link", { name: "write the rest" })).toBeNull();
  });

  it("renders a keyless index: pages built from the index, no backtest, no coverage figure", () => {
    const keyless = {
      ...summary(),
      stats: { ...summary().stats, doc_prose_page_count: 0 },
    } as unknown as OverviewSummaryResponse;
    render(<OverviewBody summary={keyless} routes={{ base: "/r" }} now={NOW} />);
    expect(screen.getByText("all built from the index")).toBeInTheDocument();
    expect(screen.queryByText(/In past history/)).toBeNull();
    // A server without the explore counts cannot say whether a report exists,
    // so the snapshot has no coverage figure and Explore keeps the Tests door.
    const snapshot = within(screen.getByRole("region", { name: "Where the codebase stands" }));
    expect(snapshot.queryByRole("link", { name: /^Line coverage/ })).toBeNull();
    expect(screen.getByRole("link", { name: /^Tests/ })).toHaveAttribute("href", "/r/tests");
  });
});

describe("the last 7 days", () => {
  const period = {
    total: 12,
    improved: 3,
    mixed: 1,
    worsened: 1,
    neutral: 7,
    unscanned: 0,
    findings_resolved: 5,
    findings_improved: null,
    findings_introduced: 2,
    findings_worsened: 0,
    net_findings: 3,
  } as unknown as PeriodHealthSummaryResponse;
  const wins = {
    since: "2026-11-24T00:00:00Z",
    findings_resolved: {
      count: 5,
      commits: 1,
      top_commits: [{ sha: "abc123", subject: "Drop the legacy parser", author_name: "a", resolved: 4 }],
    },
    files_improved: { count: 0 },
    refactorings_landed: { count: 0 },
  } as unknown as WinsResponse;
  const withHistory = (points: [string, number, number][]) =>
    ({
      ...summary(),
      health: {
        ...summary().health,
        history: points.map(([taken_at, average_health, hotspot_health]) => ({ taken_at, average_health, hotspot_health })),
      },
    }) as unknown as OverviewSummaryResponse;

  it("leads with the health move, resolved before added, and leaves the week's biggest cleanup to the Commits page", () => {
    const s = withHistory([["2026-11-20T10:00:00Z", 7.74, 6.76], ["2026-11-30T10:00:00Z", 8.0, 6.7]]);
    render(<OverviewBody summary={s} routes={{ base: "/r" }} now={NOW} week={period} weekWins={wins} />);
    expect(
      screen.getByText(/Health 8\.0 \(\+0\.3\) · 5 findings resolved or improved, 2 added or worsened · hotspots 6.6 \(−0\.1\)/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Biggest single cleanup/)).toBeNull();
  });

  it("shows the scores alone, not as moves, when the scoring changed inside the week", () => {
    const s = {
      ...summary(),
      health: {
        ...summary().health,
        history: [
          { taken_at: "2026-11-20T10:00:00Z", average_health: 7.74, hotspot_health: 6.76, analyzer_version: 48 },
          { taken_at: "2026-11-30T10:00:00Z", average_health: 8.0, hotspot_health: 5.4, analyzer_version: 49 },
        ],
      },
    } as unknown as OverviewSummaryResponse;
    const quiet = { ...period, findings_resolved: 0, findings_introduced: 0 } as PeriodHealthSummaryResponse;
    render(<OverviewBody summary={s} routes={{ base: "/r" }} now={NOW} week={quiet} />);
    expect(screen.getByText(/Health 8\.0 · .* · hotspots 6\.6 · scoring changed this week/)).toBeInTheDocument();
    expect(screen.queryByText(/\(−|\(\+|no change/)).toBeNull();
  });

  it("says nothing changed when no score, finding or cleanup moved", () => {
    const s = withHistory([["2026-11-20T10:00:00Z", 8.04, 6.66]]);
    const quiet = { ...period, findings_resolved: 0, findings_introduced: 0 } as PeriodHealthSummaryResponse;
    render(<OverviewBody summary={s} routes={{ base: "/r" }} now={NOW} week={quiet} />);
    expect(screen.getByText("Nothing changed this week.")).toBeInTheDocument();
  });

  it("uses resolved-or-improved and added-or-worsened wording for improved-only and worsened-only windows", () => {
    const s = withHistory([["2026-11-20T10:00:00Z", 8.04, 6.66]]);
    const onlyImprovedAndWorsened = {
      ...period,
      findings_resolved: 0,
      findings_improved: 2,
      findings_introduced: 0,
      findings_worsened: 1,
    } as PeriodHealthSummaryResponse;
    render(<OverviewBody summary={s} routes={{ base: "/r" }} now={NOW} week={onlyImprovedAndWorsened} />);
    expect(screen.getByText(/2 findings resolved or improved, 1 added or worsened/)).toBeInTheDocument();
  });

  it("says when the trend is under a week old", () => {
    const s = withHistory([["2026-11-30T10:00:00Z", 8.0, 6.7]]);
    render(<OverviewBody summary={s} routes={{ base: "/r" }} now={NOW} />);
    expect(screen.getByText("First week: changes show from next week.")).toBeInTheDocument();
  });

  it("names the week by its last day when the window ended before today", () => {
    const s = withHistory([["2026-11-30T10:00:00Z", 8.0, 6.7]]);
    const today = new Date(NOW.getTime() + 54 * 86_400_000);
    render(<OverviewBody summary={s} routes={{ base: "/r" }} now={NOW} today={today} />);
    expect(screen.queryByText("Last 7 days")).not.toBeInTheDocument();
    expect(screen.getByText(/^7 days to /)).toBeInTheDocument();
    expect(screen.getByText("Nothing earlier to compare with.")).toBeInTheDocument();
  });
});

describe("inventoryRows", () => {
  it("counts each area on the same basis as its card and page", () => {
    const rows = inventoryRows({
      ...summary(),
      // The queue inventory is lower; the row prints the open_findings headline.
      health: { ...summary().health, open_findings: 321, finding_counts: { inventory: 200 } },
      attention_summary: {
        total: 99,
        by_source: {},
        areas: ["health", "security", "refactoring", "decisions", "ownership", "doc_drift"].map((key) => ({
          key,
          total: 5,
          severity: "low",
          detail: "server detail",
          lead: null,
        })),
      },
      explore: {
        decisions: { total: 12, accepted: 7, candidates: 4, needs_review: 1 },
        refactoring: { opportunities_total: 9, files_total: 9 },
        ownership: { sole_owned_files: 41 },
        security: { total: 10, source: 1, source_high: 1, elsewhere: 9 },
        coverage: null,
      },
    } as unknown as OverviewSummaryResponse);
    expect(rows.map((r) => [r.key, r.total, r.unit ?? null, r.detail])).toEqual([
      ["health", 321, "open findings", "server detail"],
      ["security", 1, "findings in shipped source", "9 more in tests and docs"],
      ["refactoring", 9, "open opportunities", "server detail"],
      ["decisions", 1, "to review", ""],
      ["ownership", 41, "sole-owned files", "One author, no second reader"],
      ["doc_drift", 5, null, "server detail"],
    ]);
  });
});

describe("buildExplore", () => {
  it("names the open_findings headline on the code health door, not the queue inventory", () => {
    const s = summary();
    const entries = buildExplore(
      { ...s, health: { ...s.health, open_findings: 13563, finding_counts: { inventory: 11371 } } } as unknown as OverviewSummaryResponse,
      { base: "/r" },
    );
    expect(entries.find((e) => e.key === "code-health")?.description).toContain("13,563 open findings");
  });
});

describe("AttentionAreas", () => {
  it("shows the worst item's severity once, as a dot and a word, with no hidden copy", () => {
    render(
      <AttentionAreas
        prefix="/r"
        areas={[
          {
            key: "refactoring",
            total: 9,
            unit: "open opportunities",
            severity: "low",
            detail: "",
            lead: { title: "Split parse()", description: "+1.2 health", type: "refactoring", severity: "low" },
          },
        ]}
      />,
    );
    const row = screen.getByRole("link", { name: /Refactoring/ });
    expect(row).toHaveTextContent("9 open opportunities");
    expect(row.textContent!.match(/Low/g)).toHaveLength(1);
    expect(row.textContent).not.toMatch(/worst item is/);
  });
});

describe("AttentionAreas paths", () => {
  it("names a lead that is a path by its file first", () => {
    render(
      <AttentionAreas
        prefix="/r"
        areas={[
          {
            key: "health",
            total: 3,
            severity: "high",
            detail: "",
            lead: {
              title: "packages/core/src/deep/engine.py",
              target_id: "packages/core/src/deep/engine.py",
              description: "3 findings",
              type: "health_finding",
              severity: "high",
            },
          },
        ]}
      />,
    );
    expect(screen.getByText("engine.py")).toBeInTheDocument();
  });
});
