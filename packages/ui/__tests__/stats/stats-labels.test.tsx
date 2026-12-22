import { fireEvent, render, screen } from "@testing-library/react";
import type { StatsHighlights } from "@repowise-dev/types/stats";
import { describe, expect, it } from "vitest";
import { contributorArchetype, repoArchetype } from "../../src/stats/archetype";
import { ArrivalsTimeline } from "../../src/stats/arrivals-timeline";
import { ChronotypeList } from "../../src/stats/chronotype-list";
import { ChurnLedger } from "../../src/stats/churn-ledger";
import type { StatsLabels } from "../../src/stats/labels";
import { LanguageSplit } from "../../src/stats/language-split";
import { ageLabel, gapLabel, momentum } from "../../src/stats/numbers";
import { OriginBlock } from "../../src/stats/origin-block";
import { PunchCard } from "../../src/stats/punch-card";
import { RecordsList } from "../../src/stats/records-list";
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

function makeSectionFixtures() {
  const nightHours = Array.from({ length: 24 }, (_, h) => (h === 23 ? 18 : h === 14 ? 12 : 0));
  return {
    records: {
      longest_function: { name: "runPipeline", file_path: "src/run.ts", lines: 220 },
      most_changed_file: { path: "src/core.ts", commit_count: 88 },
      biggest_commit: { sha: "abc1234567", subject: "Initial import", lines_changed: 1400, files_changed: 14 },
    },
    arrivals: [
      { name: "Ada", first_commit_at: "2024-01-01T00:00:00Z" },
      { name: "Linus", first_commit_at: "2024-03-01T00:00:00Z" },
    ],
    chronotypes: [
      {
        name: "Ada", commits: 30, peak_hour: 23, label: "night_owl" as const,
        night_pct: 60, early_pct: 0, hour_commits: nightHours, weekday_commits: [5, 5, 5, 5, 5, 3, 2],
      },
      {
        name: "Grace", commits: 10, peak_hour: 7, label: "early_bird" as const,
        night_pct: 0, early_pct: 80, hour_commits: Array(24).fill(0), weekday_commits: Array(7).fill(0),
      },
    ],
  };
}

function makeReport(): StatsHighlights {
  const m = weekendMatrix();
  const total = m.flat().reduce((a, b) => a + b, 0);
  const sections = makeSectionFixtures();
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
    people: {
      owner_count: 2, contributor_count: 12, single_owner_files: 4, silo_count: 0, truck_factor: 1,
      chronotypes: sections.chronotypes, arrivals: sections.arrivals,
    },
    records: sections.records,
  };
}

function makePartialReport(): StatsHighlights {
  const base = makeReport();
  const matrix = sparseMatrix();
  return {
    ...base,
    repo: { id: "r1", name: "" },
    people: { ...base.people, chronotypes: [] },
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
  hourLabel: (h) => `${h}h`, joinTwoDays: (a, b) => `${a} y ${b}`, dateRange: (a, b) => `${a}..${b}`,
  daysUnit: () => "dias", commitsUnit: () => "envios", thisRepo: "Este repo", asOf: (d) => `Al ${d}`,
  headlineArchetype: (n, a, strong) => (<>{n} actua como {strong(a)}</>),
  headlineSize: (n, s, strong) => (<>{n} mide {strong(s)}</>),
  sizeClass: () => ({ name: "Aldea", blurb: "Una aldea ordenada." }),
  indexStorage: (s) => `Indice ${s}`, scopeComplete: (r) => `Todo ${r}.`,
  scopePartial: (c, t, r) => `Ultimos ${c}/${t} ${r}.`,
  archetypeWeekendWorkshopName: "Taller Fin", archetypeWeekendWorkshopBecause: (p, d) => `${p}% en ${d}.`,
  contributorNightOwlName: "Buho Nocturno", contributorNightOwlBecause: (p) => `${p}% de noche`,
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
  ledgerTitle: "El registro", ledgerSentence: (c, strong) => (<>Por 100 lineas, {strong(`${c} borradas.`)}</>),
  recordsTitle: "Marcas", recordsGroupFunctions: "Funciones", recordsGroupCommitsScoped: (s) => `Envios (${s})`,
  recordLongestFunction: "Funcion mas larga", languagesTitle: "Idiomas", languagesByFileCount: "Por archivos",
  arrivalsTitle: "Llegadas", arrivalsFirstSeenTitle: "Primera vista", arrivalsPartialNote: (d) => `Desde ${d}.`,
  chronotypeTitle: "Quien programa cuando", chronotypePeaksAround: (h) => `pico ${h}`,
  chronotypePlainEarlyBird: "Madrugador", chronotypesUnavailable: "Habitos requieren hora local.",
};

describe("StatsReport custom labels", () => {
  it("applies custom labels across headline, origin, gauges, punch card, and tempo", () => {
    const { container } = render(<StatsReport data={makeReport()} labels={CUSTOM} />);
    const text = container.textContent ?? "";
    for (const s of [
      "demo actua como Taller Fin", "Origen Jan 1, 2024 Init Ada", "Indice 5.0 MB",
      "Lineas", "Ritmo", "subio desde 7", "Cuando se trabaja", "Hora local", "Sin actividad 0h-8h",
    ]) {
      expect(text).toContain(s);
    }
    fireEvent.click(container.querySelector('[data-cell="0-9"]')!);
    expect(container.textContent).toContain("Celda Lunes 9h 3");
  });

  it("applies size-class fallback, partial scope, and UTC chronotype note", () => {
    const { container } = render(<StatsReport data={makePartialReport()} labels={CUSTOM} />);
    const text = container.textContent ?? "";
    for (const s of [
      "Este repo mide Aldea", "Una aldea ordenada.", "Hora UTC", "Pie UTC.",
      "Ultimos 6/5000", "Primera vista", "Desde Jan 1, 2024.", "Envios (latest 6)", "Habitos requieren hora local.",
    ]) {
      expect(text).toContain(s);
    }
  });

  it("applies custom labels across records, ledger, languages, arrivals, and chronotypes", () => {
    const { container } = render(<StatsReport data={makeReport()} labels={CUSTOM} />);
    const text = container.textContent ?? "";
    for (const s of [
      "Marcas", "Funcion mas larga", "El registro", "Por 100 lineas, 20 borradas.",
      "Idiomas", "Por archivos", "Llegadas", "Quien programa cuando", "Buho Nocturno", "Madrugador", "pico 7h",
    ]) {
      expect(text).toContain(s);
    }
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

  it("overrides partial labels in section components and contributorArchetype", () => {
    const { records, arrivals, chronotypes } = makeSectionFixtures();
    const r = render(<RecordsList records={records} labels={{ recordsTitle: "Top" }} />).container.textContent;
    expect(r).toMatch(/Top.*Functions/s);
    const l = render(<ChurnLedger data={makeReport().churn!} labels={{ ledgerTitle: "Book" }} />).container.textContent;
    expect(l).toMatch(/Book.*For every 100 lines ever written/s);
    const lang = render(
      <LanguageSplit languages={makeReport().scale.languages} labels={{ languagesTitle: "Code" }} />,
    ).container.textContent;
    expect(lang).toMatch(/Code.*By file count/s);
    const arr = render(
      <ArrivalsTimeline arrivals={arrivals} partialSince="2024-01-01T00:00:00Z" labels={{ arrivalsFirstSeenTitle: "Seen" }} />,
    ).container.textContent;
    expect(arr).toMatch(/Seen.*The index holds commits from Jan 1, 2024/s);
    const chr = render(
      <ChronotypeList people={chronotypes} labels={{ chronotypeTitle: "Habits" }} />,
    ).container.textContent;
    expect(chr).toMatch(/Habits.*Night Owl/s);
    const who = contributorArchetype(chronotypes[0]!, [5, 6], { contributorNightOwlName: "Owl" });
    expect(who?.name).toBe("Owl");
    expect(who?.because).toContain("between 10pm and 5am");
  });
});
