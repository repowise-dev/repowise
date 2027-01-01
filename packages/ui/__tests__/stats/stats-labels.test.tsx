import { fireEvent, render, screen } from "@testing-library/react";
import type { StatsHighlights } from "@repowise-dev/types/stats";
import { describe, expect, it } from "vitest";
import { repoArchetype } from "../../src/stats/archetype";
import type { StatsLabels } from "../../src/stats/labels";
import { ageLabel, gapLabel, momentum } from "../../src/stats/numbers";
import { OriginBlock } from "../../src/stats/origin-block";
import { PunchCard } from "../../src/stats/punch-card";
import { StatsReport } from "../../src/stats/stats-report";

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

function makeReport(): StatsHighlights {
  const m = weekendMatrix();
  const total = m.flat().reduce((a, b) => a + b, 0);
  return {
    repo: { id: "r1", name: "demo" },
    index_storage_bytes: 5 * 1024 * 1024,
    scale: {
      file_count: 100, symbol_count: 500, module_count: 3, total_nloc: 17_000, test_nloc: 7_000,
      language_count: 1, languages: [{ language: "python", file_count: 100 }],
      size_class: { name: "Village", blurb: "A tidy village.", nloc: 17_000 },
    },
    origin: {
      first_commit_at: "2024-01-01T00:00:00Z", first_commit_author: "Ada", first_commit_subject: "Init",
      last_commit_at: "2024-06-01T00:00:00Z", age_days: 152, total_commits: 5000, contributor_count: 12,
    },
    churn: { lines_added: 1000, lines_deleted: 200, net: 800, deleted_per_hundred: 20 },
    rhythm: {
      window: { commits: total, first_at: "2024-01-01T00:00:00Z", last_at: "2024-06-01T00:00:00Z", complete: true },
      punch_card: {
        matrix: m, peak: { weekday: 5, hour: 11, count: 24 },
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

function makePartialReport(): StatsHighlights {
  const base = makeReport();
  const matrix = sparseMatrix();
  return {
    ...base,
    repo: { id: "r1", name: "" },
    rhythm: {
      ...base.rhythm,
      window: { commits: 6, first_at: "2024-01-01T00:00:00Z", last_at: "2024-06-01T00:00:00Z", complete: false },
      punch_card: { matrix, peak: { weekday: 2, hour: 14, count: 6 }, busiest_weekday: 2, peak_hour: 14, total: 6, timezone_mode: "utc" },
    },
  };
}

const CUSTOM: Partial<StatsLabels> = {
  weekdays: ["Lunes", "Martes", "Miercoles", "Jueves", "Viernes", "Sabado", "Domingo"],
  weekdaysShort: ["Lun", "Mar", "Mie", "Jue", "Vie", "Sab", "Dom"],
  hourLabel: (h) => `${h}h`,
  joinTwoDays: (a, b) => `${a} y ${b}`,
  dateRange: (a, b) => `${a}..${b}`,
  daysUnit: () => "dias",
  commitsUnit: () => "envios",
  thisRepo: "Este repo",
  asOf: (d) => `Al ${d}`,
  headlineArchetype: (n, a, strong) => (<>{n} actua como {strong(a)}</>),
  headlineSize: (n, s, strong) => (<>{n} mide {strong(s)}</>),
  sizeClass: () => ({ name: "Aldea", blurb: "Una aldea ordenada." }),
  indexStorage: (s) => `Indice ${s}`,
  scopeComplete: (r) => `Todo ${r}.`,
  scopePartial: (c, t, r) => `Ultimos ${c}/${t} ${r}.`,
  archetypeWeekendWorkshopName: "Taller Fin",
  archetypeWeekendWorkshopBecause: (p, d) => `${p}% en ${d}.`,
  originRootCommit: ({ date, subject, author, quote }) => (<>Origen {date} {subject ? quote(subject) : null} {author}</>),
  gaugeLinesOfCode: "Lineas", gaugeAge: "Edad", gaugePeople: "Personas",
  gaugeActiveDays: "Dias activos", gaugeTests: "Pruebas", gaugeTakenBack: "Retiradas",
  tempoTitle: "Ritmo", gaugeLongestStreak: "Racha", gaugeLongestSilence: "Silencio",
  gaugeBusiestDay: "Dia pico", gaugeCodeHalfLife: "Vida media", gaugeLast90Days: "90 dias",
  paceBefore: "antes", paceLast90: "ult 90",
  momentumUp: (p) => `subio desde ${p}`,
  punchCardTitle: "Cuando se trabaja", punchCardClockLocal: "Hora local", punchCardClockUtc: "Hora UTC",
  punchCardFooterLocal: "Pie local.", punchCardFooterUtc: "Pie UTC.",
  punchCardPeakReadout: ({ day, hour, commits, bold }) => (<>Pico {bold(`${day} ${hour}`)} ({commits})</>),
  punchCardCellReadout: ({ day, hour, commits, pct, bold }) => (<>Celda {bold(`${day} ${hour}`)} {commits} {pct}%</>),
  punchCardWeekendShareLabel: "Fin de semana", punchCardQuietHoursLabel: "Horas calmas",
  punchCardQuietHoursAll: ({ from, to, bold }) => (<>Sin actividad {bold(from)}-{bold(to)}</>),
  chronotypesUnavailable: "Habitos requieren hora local.",
};

describe("StatsReport custom labels", () => {
  it("applies custom labels across headline, origin, gauges, punch card, and tempo", () => {
    const { container } = render(<StatsReport data={makeReport()} labels={CUSTOM} />);
    const text = container.textContent ?? "";
    expect(text).toContain("demo actua como Taller Fin");
    expect(text).toContain("Origen Jan 1, 2024 Init Ada");
    expect(text).toContain("Indice 5.0 MB");
    expect(text).toContain("Lineas");
    expect(text).toContain("Ritmo");
    expect(text).toContain("subio desde 7");
    expect(text).toContain("Cuando se trabaja");
    expect(text).toContain("Hora local");
    expect(text).toContain("Sin actividad 0h-8h");
    fireEvent.click(container.querySelector('[data-cell="0-9"]')!);
    expect(container.textContent).toContain("Celda Lunes 9h 3");
  });

  it("applies size-class fallback, partial scope, and UTC chronotype note", () => {
    const { container } = render(<StatsReport data={makePartialReport()} labels={CUSTOM} />);
    const text = container.textContent ?? "";
    expect(text).toContain("Este repo mide Aldea");
    expect(text).toContain("Una aldea ordenada.");
    expect(text).toContain("Hora UTC");
    expect(text).toContain("Pie UTC.");
    expect(text).toContain("Ultimos 6/5000");
    expect(text).toContain("Habitos requieren hora local.");
  });
});

describe("standalone helpers and components with partial labels", () => {
  it("overrides only supplied keys and preserves English defaults", () => {
    render(<OriginBlock data={makeReport().origin} labels={{ originRootCommit: ({ date }) => `Born ${date}` }} />);
    expect(screen.getByText("Born Jan 1, 2024")).toBeInTheDocument();

    const { container } = render(
      <PunchCard data={makeReport().rhythm.punch_card} labels={{ punchCardTitle: "Rhythm Now" }} />,
    );
    expect(container.textContent).toContain("Rhythm Now");
    expect(container.textContent).toContain("Each author's local time");

    const arch = repoArchetype(weekendMatrix(), [5, 6], { archetypeWeekendWorkshopName: "Club" });
    expect(arch?.name).toBe("Club");
    expect(arch?.because).toContain("The week does not stop on Friday.");

    expect(momentum({ recent_90d: 100, prior_90d: 100, pct_change: 0 }, { momentumSteady: "Flat" })).toEqual({
      value: "Flat",
      sub: "100 commits against 100 the 90 days before",
    });
    expect(gapLabel(0.5, { underAnHourValue: "<" })).toEqual({ value: "<", unit: "an hour" });
    expect(ageLabel(400, { yearsUnit: () => "yr" })).toEqual({ value: "1", unit: "yr" });
  });
});
