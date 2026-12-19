// @vitest-environment jsdom

import { fireEvent, render, renderHook } from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";
import type { ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { StatsHighlights } from "@repowise-dev/types/stats";
import { DEFAULT_STATS_LABELS, type StatsLabels, type TagWrapper } from "@repowise-dev/ui/stats/labels";
import { StatsReport } from "@repowise-dev/ui/stats/stats-report";
import enMessages from "../../../messages/en.json";
import zhMessages from "../../../messages/zh-CN.json";
import { useStatsLabels } from "./stats-labels";

const bold: TagWrapper = (c) => <b>{c}</b>;
const strong: TagWrapper = (c) => <strong>{c}</strong>;
const quote: TagWrapper = (c) => <q>{c}</q>;

const SAMPLE_ARGS: Record<string, unknown[]> = {
  hourLabel: [14], joinTwoDays: ["Sat", "Sun"], dateRange: ["Jan 2024", "Jun 2024"],
  daysUnit: [3], hoursUnit: [3], yearsUnit: [3], commitsUnit: [3],
  momentumSame: [1200], momentumUp: [1200], momentumDown: [1200], momentumCompare: [1500, 1200],
  archetypeWeekendProjectBecause: [52, "Sat and Sun"], archetypeNightShiftBecause: [34],
  archetypeDawnPatrolBecause: [28], archetypeWeekendWorkshopBecause: [31, "Sat and Sun"],
  archetypeOfficeHoursBecause: [72], archetypeAlwaysOnBecause: [15], archetypeSteadyStateBecause: ["Tuesday"],
  originRootCommit: [{ date: "Jan 1, 2024", subject: "init", author: "Ada", quote }],
  punchCardCellReadout: [{ day: "Monday", hour: "2pm", commits: 5, pct: 12, bold }],
  punchCardPeakReadout: [{ day: "Monday", hour: "2pm", commits: 1200, bold }],
  punchCardWeekendShare: [{ pct: 31, days: "Saturday and Sunday", bold }],
  punchCardQuietHoursPartial: [{ commits: 500, from: "1am", to: "5am", bold }],
  punchCardQuietHoursAll: [{ from: "1am", to: "5am", bold }],
  punchCardBusiestWeekday: [{ day: "Tuesday", commits: 1200, bold }],
  asOf: ["Jun 1, 2024"], indexStorage: ["5 MB"], sinceDate: ["Jan 2024"],
  headlineArchetype: ["acme", "Night Shift", strong], headlineSize: ["acme", "Village", strong],
  sizeClass: [{ name: "Village", blurb: "A tidy village. A few neighborhoods, easy to walk.", nloc: 17000 }],
  scopeComplete: ["Jan 2024 to Jun 2024"], scopePartial: [500, 2000, "Jan 2024 to Jun 2024"],
  gaugeActiveDaysPartial: [500], latestCommits: [500], latestCount: [500],
  busiestDayWithMonth: ["Oct 14, 2026", "Oct 2026", 1648],
};

function renderAll(labels: StatsLabels): Record<string, string> {
  return Object.fromEntries(
    Object.entries(labels).map(([key, value]) => {
      if (typeof value === "string") return [key, value];
      if (Array.isArray(value)) return [key, value.join(",")];
      const out = (value as (...a: unknown[]) => unknown)(...(SAMPLE_ARGS[key] ?? []));
      if (typeof out === "string") return [key, out];
      if (out && typeof out === "object" && "name" in out && "blurb" in out) {
        return [key, `${String(out.name)}|${String(out.blurb)}`];
      }
      return [key, renderToStaticMarkup(<>{out as ReactNode}</>)];
    }),
  );
}

function labelsFor(locale: string, messages: Record<string, unknown>): StatsLabels {
  const wrapper = ({ children }: { children: ReactNode }) => (
    <NextIntlClientProvider locale={locale} messages={messages}>{children}</NextIntlClientProvider>
  );
  return renderHook(() => useStatsLabels(), { wrapper }).result.current;
}

function weekendMatrix(): number[][] {
  return Array.from({ length: 7 }, (_, wd) =>
    Array.from({ length: 24 }, (_, h) => (h < 8 ? 0 : wd >= 5 ? 4 : 3) + (wd === 5 && h === 11 ? 20 : 0)),
  );
}

function sparseMatrix(): number[][] {
  return Array.from({ length: 7 }, (_, wd) =>
    Array.from({ length: 24 }, (_, h) => (wd === 2 && h === 14 ? 6 : 0)),
  );
}

function makeFixture(): StatsHighlights {
  const matrix = weekendMatrix();
  const total = matrix.flat().reduce((a, b) => a + b, 0);
  return {
    repo: { id: "r1", name: "demo" },
    index_storage_bytes: 5 * 1024 * 1024,
    scale: {
      file_count: 120, symbol_count: 900, module_count: 4, total_nloc: 17_000, test_nloc: 7_000,
      language_count: 1, languages: [{ language: "python", file_count: 120 }],
      size_class: { name: "Village", blurb: "A tidy village. A few neighborhoods, easy to walk.", nloc: 17_000 },
    },
    origin: {
      first_commit_at: "2024-01-01T00:00:00Z", first_commit_author: "Ada", first_commit_subject: "Init",
      last_commit_at: "2024-06-01T00:00:00Z", age_days: 152, total_commits: 5000, contributor_count: 12,
    },
    churn: { lines_added: 1000, lines_deleted: 200, net: 800, deleted_per_hundred: 20 },
    rhythm: {
      window: { commits: total, first_at: "2024-01-01T00:00:00Z", last_at: "2024-06-01T00:00:00Z", complete: true },
      punch_card: {
        matrix, peak: { weekday: 5, hour: 11, count: 24 },
        busiest_weekday: 5, peak_hour: 11, total,
        timezone_mode: "author_local",
      },
      velocity: { recent_90d: 16, prior_90d: 7, pct_change: 128.6 },
      busiest_month: { month: "2024-05", total: 900 }, busiest_day: { date: "2024-05-10", commits: 42 },
      longest_streak: { days: 12, start: "2024-02-01", end: "2024-02-12" },
      longest_silence: { hours: 72, start: "2024-03-01", end: "2024-03-04" },
      active_days: 60, code_half_life_days: 25,
    },
    people: { owner_count: 2, contributor_count: 12, single_owner_files: 4, silo_count: 0, truck_factor: 1, chronotypes: [], arrivals: [] },
    records: {},
  };
}

function makePartialFixture(): StatsHighlights {
  const base = makeFixture();
  return {
    ...base,
    rhythm: {
      ...base.rhythm,
      window: { commits: 6, first_at: "2024-01-01T00:00:00Z", last_at: "2024-06-01T00:00:00Z", complete: false },
      punch_card: { matrix: sparseMatrix(), peak: { weekday: 2, hour: 14, count: 6 }, busiest_weekday: 2, peak_hour: 14, total: 6, timezone_mode: "utc" },
    },
  };
}

function snapshotReport(data: StatsHighlights, labels?: Partial<StatsLabels>) {
  const { container, unmount } = render(<StatsReport data={data} labels={labels} />);
  const cell = container.querySelector('[data-cell="0-9"]');
  if (cell) fireEvent.click(cell);
  const snap = {
    text: container.textContent,
    html: container.innerHTML,
    aria: Array.from(container.querySelectorAll("[aria-label]"), (el) => el.getAttribute("aria-label")),
  };
  unmount();
  return snap;
}

describe("useStatsLabels", () => {
  it("matches DEFAULT_STATS_LABELS word-for-word in English and formats cleanly in zh-CN", () => {
    const enLabels = labelsFor("en", enMessages);
    expect(Object.keys(enLabels).sort()).toEqual(Object.keys(DEFAULT_STATS_LABELS).sort());
    const defaults = renderAll(DEFAULT_STATS_LABELS);
    const en = renderAll(enLabels);
    const zh = renderAll(labelsFor("zh-CN", zhMessages));
    expect(en).toEqual(defaults);
    for (const [key, text] of [...Object.entries(en), ...Object.entries(zh)]) {
      expect(text, key).not.toMatch(/[{}]|views\.stats/);
    }
  });

  it("renders identical output for default vs en.json and localized zh-CN copy", () => {
    const enLabels = labelsFor("en", enMessages);
    for (const fixture of [makeFixture(), makePartialFixture()]) {
      expect(snapshotReport(fixture, enLabels)).toEqual(snapshotReport(fixture));
    }
    const zhText = snapshotReport(makeFixture(), labelsFor("zh-CN", zhMessages)).text ?? "";
    expect(zhText).toContain("周末工坊");
    expect(zhText).toContain("初始提交于");
    expect(zhText).toContain("工作发生的时段");
    expect(zhText).toContain("节奏");
    for (const leaked of ["When the work happens", "Tempo", "Lines of code", "Taken back", "Weekend Workshop"]) {
      expect(zhText).not.toContain(leaked);
    }
  });
});
