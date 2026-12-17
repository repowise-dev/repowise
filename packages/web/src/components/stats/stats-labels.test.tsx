// @vitest-environment jsdom

import { cleanup, fireEvent, render, renderHook } from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it } from "vitest";
import type { StatsHighlights } from "@repowise-dev/types/stats";
import {
  DEFAULT_STATS_LABELS,
  type StatsLabels,
  type TagWrapper,
} from "@repowise-dev/ui/stats/labels";
import { StatsReport } from "@repowise-dev/ui/stats/stats-report";
import enMessages from "../../../messages/en.json";
import zhMessages from "../../../messages/zh-CN.json";
import { useStatsLabels } from "./stats-labels";

afterEach(cleanup);

function labelsFor(locale: string, messages: Record<string, unknown>): StatsLabels {
  const wrapper = ({ children }: { children: ReactNode }) => (
    <NextIntlClientProvider locale={locale} messages={messages}>
      {children}
    </NextIntlClientProvider>
  );
  return renderHook(() => useStatsLabels(), { wrapper }).result.current;
}

function renderNodeToText(node: ReactNode): string {
  const { container } = render(<div>{node}</div>);
  return container.textContent ?? "";
}

function collectAriaLabels(root: Element): string[] {
  return Array.from(root.querySelectorAll("[aria-label]"))
    .map((el) => el.getAttribute("aria-label") ?? "")
    .filter(Boolean);
}

function evaluateAllLabels(labels: StatsLabels): Record<string, string> {
  const strong: TagWrapper = (chunks) => <strong>{chunks}</strong>;
  const bold: TagWrapper = (chunks) => <b>{chunks}</b>;
  const quote: TagWrapper = (chunks) => <q>{chunks}</q>;

  return {
    weekdays: labels.weekdays.join("|"),
    weekdaysShort: labels.weekdaysShort.join("|"),
    hourLabel: Array.from({ length: 24 }, (_, h) => labels.hourLabel(h)).join("|"),
    joinTwoDays: labels.joinTwoDays(labels.weekdays[5], labels.weekdays[6]),
    dateRange: labels.dateRange("Jan 2024", "Mar 2026"),
    daysUnit1: labels.daysUnit(1),
    daysUnit5: labels.daysUnit(5),
    hoursUnit1: labels.hoursUnit(1),
    hoursUnit5: labels.hoursUnit(5),
    yearsUnit1: labels.yearsUnit(1),
    yearsUnit3: labels.yearsUnit(3),
    commitsUnit1: labels.commitsUnit(1),
    commitsUnit12: labels.commitsUnit(12),
    sentenceSeparator: labels.sentenceSeparator,

    momentumRecentOnly: labels.momentumRecentOnly,
    momentumSame: labels.momentumSame(1200),
    momentumUp: labels.momentumUp(42),
    momentumDown: labels.momentumDown(1500),
    momentumCompare: labels.momentumCompare(1420, 1080),
    momentumSteady: labels.momentumSteady,
    underAnHourValue: labels.underAnHourValue,
    underAnHourUnit: labels.underAnHourUnit,

    archetypeWeekendProjectName: labels.archetypeWeekendProjectName,
    archetypeWeekendProjectBecause: labels.archetypeWeekendProjectBecause(52, "Sat and Sun"),
    archetypeNightShiftName: labels.archetypeNightShiftName,
    archetypeNightShiftBecause: labels.archetypeNightShiftBecause(27),
    archetypeDawnPatrolName: labels.archetypeDawnPatrolName,
    archetypeDawnPatrolBecause: labels.archetypeDawnPatrolBecause(24),
    archetypeWeekendWorkshopName: labels.archetypeWeekendWorkshopName,
    archetypeWeekendWorkshopBecause: labels.archetypeWeekendWorkshopBecause(33, "Sat and Sun"),
    archetypeOfficeHoursName: labels.archetypeOfficeHoursName,
    archetypeOfficeHoursBecause: labels.archetypeOfficeHoursBecause(78),
    archetypeAlwaysOnName: labels.archetypeAlwaysOnName,
    archetypeAlwaysOnBecause: labels.archetypeAlwaysOnBecause(16),
    archetypeSteadyStateName: labels.archetypeSteadyStateName,
    archetypeSteadyStateBecause: labels.archetypeSteadyStateBecause("Wednesday"),

    contributorNightOwlName: labels.contributorNightOwlName,
    contributorNightOwlBecause: labels.contributorNightOwlBecause(34),
    contributorDawnPatrolName: labels.contributorDawnPatrolName,
    contributorDawnPatrolBecause: labels.contributorDawnPatrolBecause(28),
    contributorWeekendWarriorName: labels.contributorWeekendWarriorName,
    contributorWeekendWarriorBecause: labels.contributorWeekendWarriorBecause(41),
    contributorNineToFiverName: labels.contributorNineToFiverName,
    contributorNineToFiverBecause: labels.contributorNineToFiverBecause(82),
    contributorClockworkName: labels.contributorClockworkName,
    contributorClockworkBecause: labels.contributorClockworkBecause(5),
    contributorTheCloserName: labels.contributorTheCloserName,
    contributorTheCloserBecause: labels.contributorTheCloserBecause(labels.hourLabel(19)),
    contributorAfternoonRegularName: labels.contributorAfternoonRegularName,
    contributorAfternoonRegularBecause: labels.contributorAfternoonRegularBecause(
      labels.hourLabel(14),
    ),
    contributorDaylightName: labels.contributorDaylightName,
    contributorDaylightBecause: labels.contributorDaylightBecause(labels.hourLabel(11)),

    originDateOnly: renderNodeToText(
      labels.originRootCommit({ date: "Jan 1, 2022", subject: null, author: null, quote }),
    ),
    originWithAuthor: renderNodeToText(
      labels.originRootCommit({ date: "Jan 1, 2022", subject: null, author: "Ada", quote }),
    ),
    originWithSubject: renderNodeToText(
      labels.originRootCommit({
        date: "Jan 1, 2022",
        subject: "initial commit",
        author: null,
        quote,
      }),
    ),
    originWithSubjectAndAuthor: renderNodeToText(
      labels.originRootCommit({
        date: "Jan 1, 2022",
        subject: "initial commit",
        author: "Ada",
        quote,
      }),
    ),

    punchCardAriaLabel: labels.punchCardAriaLabel,
    punchCardTitle: labels.punchCardTitle,
    punchCardClockLocal: labels.punchCardClockLocal,
    punchCardClockUtc: labels.punchCardClockUtc,
    punchCardGridAriaLabel: labels.punchCardGridAriaLabel,
    punchCardCellReadout1: renderNodeToText(
      labels.punchCardCellReadout({
        day: labels.weekdays[0],
        hour: labels.hourLabel(9),
        commits: 1,
        pct: 1,
        bold,
      }),
    ),
    punchCardCellReadoutMany: renderNodeToText(
      labels.punchCardCellReadout({
        day: labels.weekdays[2],
        hour: labels.hourLabel(15),
        commits: 1234,
        pct: 12,
        bold,
      }),
    ),
    punchCardPeakReadout: renderNodeToText(
      labels.punchCardPeakReadout({
        day: labels.weekdays[5],
        hour: labels.hourLabel(14),
        commits: 1050,
        bold,
      }),
    ),
    punchCardFooterLocal: labels.punchCardFooterLocal,
    punchCardFooterUtc: labels.punchCardFooterUtc,
    punchCardWeekendShareLabel: labels.punchCardWeekendShareLabel,
    punchCardWeekendShare: renderNodeToText(
      labels.punchCardWeekendShare({ pct: 32, days: "Saturday and Sunday", bold }),
    ),
    punchCardQuietHoursLabel: labels.punchCardQuietHoursLabel,
    punchCardQuietHoursPartial: renderNodeToText(
      labels.punchCardQuietHoursPartial({
        commits: 2500,
        from: labels.hourLabel(2),
        to: labels.hourLabel(6),
        bold,
      }),
    ),
    punchCardQuietHoursAll: renderNodeToText(
      labels.punchCardQuietHoursAll({
        from: labels.hourLabel(2),
        to: labels.hourLabel(6),
        bold,
      }),
    ),
    punchCardBusiestWeekdayLabel: labels.punchCardBusiestWeekdayLabel,
    punchCardBusiestWeekday: renderNodeToText(
      labels.punchCardBusiestWeekday({ day: labels.weekdays[2], commits: 1400, bold }),
    ),

    ledgerAriaLabel: labels.ledgerAriaLabel,
    ledgerTitle: labels.ledgerTitle,
    ledgerSentence: renderNodeToText(labels.ledgerSentence(42, strong)),
    ledgerBarAriaLabel: labels.ledgerBarAriaLabel({
      standing: 72_000,
      written: 120_000,
      deleted: 48_000,
    }),
    ledgerStandingItem: labels.ledgerStandingItem("72k"),
    ledgerTakenBackItem: labels.ledgerTakenBackItem("48k"),
    ledgerWrittenItem: labels.ledgerWrittenItem("120k"),

    recordsAriaLabel: labels.recordsAriaLabel,
    recordsTitle: labels.recordsTitle,
    recordsCountSummary: labels.recordsCountSummary(15),
    recordsColRecord: labels.recordsColRecord,
    recordsColHolder: labels.recordsColHolder,
    recordsColFigure: labels.recordsColFigure,
    recordsGroupFunctions: labels.recordsGroupFunctions,
    recordsGroupFiles: labels.recordsGroupFiles,
    recordsGroupCommits: labels.recordsGroupCommits,
    recordsGroupCommitsScoped: labels.recordsGroupCommitsScoped("latest 2,000"),
    recordInFile: labels.recordInFile("parser.ts"),
    recordLongestFunction: labels.recordLongestFunction,
    recordMostComplexSymbol: labels.recordMostComplexSymbol,
    recordMostPatchedFunction: labels.recordMostPatchedFunction,
    recordMostPatchedSub: labels.recordMostPatchedSub("parser.ts"),
    recordLongestName: labels.recordLongestName,
    recordMostReusedName: labels.recordMostReusedName,
    recordMostReusedSub: labels.recordMostReusedSub,
    recordDocumentedSymbols: labels.recordDocumentedSymbols,
    recordDocumentedPrimary: labels.recordDocumentedPrimary,
    recordDocumentedSub: labels.recordDocumentedSub({
      documented: 1240,
      total: 3100,
      asyncPct: 18,
    }),
    recordMostChangedFile: labels.recordMostChangedFile,
    recordMostImportedFile: labels.recordMostImportedFile,
    recordMostCentralFile: labels.recordMostCentralFile,
    recordMostCentralSub: labels.recordMostCentralSub,
    recordLargestFile: labels.recordLargestFile,
    recordGnarliestFile: labels.recordGnarliestFile,
    recordGnarliestSub: labels.recordGnarliestSub,
    recordDayOneFiles: labels.recordDayOneFiles,
    recordDayOnePrimary: labels.recordDayOnePrimary,
    recordDayOneSub: labels.recordDayOneSub(1450),
    recordLargestCycle: labels.recordLargestCycle,
    recordLargestCyclePrimary: labels.recordLargestCyclePrimary,
    recordLargestCycleSub1: labels.recordLargestCycleSub(1),
    recordLargestCycleSubMany: labels.recordLargestCycleSub(1200),
    recordBiggestCommit: labels.recordBiggestCommit,
    recordBiggestCommitSub: labels.recordBiggestCommitSub(142),
    recordWidestCommit: labels.recordWidestCommit,
    recordWidestCommitSub: labels.recordWidestCommitSub("12k"),
    recordBiggestCleanup: labels.recordBiggestCleanup,
    recordBiggestCleanupSub: labels.recordBiggestCleanupSub(120, 4800),
    unitLines: labels.unitLines,
    unitComplexity: labels.unitComplexity,
    unitCharacters: labels.unitCharacters,
    unitFunctions: labels.unitFunctions,
    unitImporters: labels.unitImporters,
    unitFiles: labels.unitFiles,
    filesUnit1: labels.filesUnit(1),
    filesUnit4: labels.filesUnit(4),
    unitLinesNetRemoved: labels.unitLinesNetRemoved,

    languagesAriaLabel: labels.languagesAriaLabel,
    languagesTitle: labels.languagesTitle,
    languagesByFileCount: labels.languagesByFileCount,

    arrivalsAriaLabel: labels.arrivalsAriaLabel,
    arrivalsTitle: labels.arrivalsTitle,
    arrivalsFirstSeenTitle: labels.arrivalsFirstSeenTitle,
    arrivalsPeopleCount: labels.arrivalsPeopleCount(1200),
    arrivalsChartAriaLabel: labels.arrivalsChartAriaLabel({
      count: 1200,
      first: "Jan 2022",
      last: "Mar 2026",
    }),
    arrivalsPartialNote: labels.arrivalsPartialNote("Jan 1, 2025"),

    chronotypeAriaLabel: labels.chronotypeAriaLabel,
    chronotypeTitle: labels.chronotypeTitle,
    chronotypeSubtitle: labels.chronotypeSubtitle(25),
    chronotypeCommits: labels.chronotypeCommits(1420),
    chronotypeStripAriaLabel: labels.chronotypeStripAriaLabel("Ada"),
    chronotypePeaksAround: labels.chronotypePeaksAround(labels.hourLabel(14)),
    chronotypePlainNightOwl: labels.chronotypePlainNightOwl,
    chronotypePlainEarlyBird: labels.chronotypePlainEarlyBird,
    chronotypePlainDaylight: labels.chronotypePlainDaylight,

    thisRepo: labels.thisRepo,
    asOf: labels.asOf("Mar 19, 2026"),
    headlineArchetype: renderNodeToText(
      labels.headlineArchetype("repowise", "Weekend Workshop", strong),
    ),
    headlineSize: renderNodeToText(labels.headlineSize("repowise", "Village", strong)),
    sizeSeedling: `${labels.sizeClass({ name: "Seedling", blurb: "A fresh sprout, small enough to hold in your head.", nloc: 400 }).name}|${labels.sizeClass({ name: "Seedling", blurb: "A fresh sprout, small enough to hold in your head.", nloc: 400 }).blurb}`,
    sizeHamlet: `${labels.sizeClass({ name: "Hamlet", blurb: "A cozy codebase you could read in an afternoon.", nloc: 2000 }).name}|${labels.sizeClass({ name: "Hamlet", blurb: "A cozy codebase you could read in an afternoon.", nloc: 2000 }).blurb}`,
    sizeVillage: `${labels.sizeClass({ name: "Village", blurb: "A tidy village. A few neighborhoods, easy to walk.", nloc: 9000 }).name}|${labels.sizeClass({ name: "Village", blurb: "A tidy village. A few neighborhoods, easy to walk.", nloc: 9000 }).blurb}`,
    sizeTown: `${labels.sizeClass({ name: "Town", blurb: "A proper town with its own districts and main streets.", nloc: 30000 }).name}|${labels.sizeClass({ name: "Town", blurb: "A proper town with its own districts and main streets.", nloc: 30000 }).blurb}`,
    sizeCity: `${labels.sizeClass({ name: "City", blurb: "A real city: busy, layered, plenty going on.", nloc: 90000 }).name}|${labels.sizeClass({ name: "City", blurb: "A real city: busy, layered, plenty going on.", nloc: 90000 }).blurb}`,
    sizeMetropolis: `${labels.sizeClass({ name: "Metropolis", blurb: "A sprawling metropolis with serious infrastructure.", nloc: 250000 }).name}|${labels.sizeClass({ name: "Metropolis", blurb: "A sprawling metropolis with serious infrastructure.", nloc: 250000 }).blurb}`,
    sizeMegalopolis: `${labels.sizeClass({ name: "Megalopolis", blurb: "A vast megalopolis, its own self-contained world.", nloc: 900000 }).name}|${labels.sizeClass({ name: "Megalopolis", blurb: "A vast megalopolis, its own self-contained world.", nloc: 900000 }).blurb}`,
    sizeUnknown: `${labels.sizeClass({ name: "Custom", blurb: "Custom blurb.", nloc: 10 }).name}|${labels.sizeClass({ name: "Custom", blurb: "Custom blurb.", nloc: 10 }).blurb}`,
    indexStorage: labels.indexStorage("42 MB"),
    scopeComplete: labels.scopeComplete("Jan 2022 to Mar 2026"),
    scopePartial: labels.scopePartial(2000, 12500, "Jan 2025 to Mar 2026"),
    gaugeLinesOfCode: labels.gaugeLinesOfCode,
    gaugeAge: labels.gaugeAge,
    sinceDate: labels.sinceDate("Jan 2022"),
    gaugePeople: labels.gaugePeople,
    gaugePeopleSub: labels.gaugePeopleSub,
    gaugeActiveDays: labels.gaugeActiveDays,
    gaugeActiveDaysPartial: labels.gaugeActiveDaysPartial(2000),
    gaugeActiveDaysAll: labels.gaugeActiveDaysAll,
    gaugeTests: labels.gaugeTests,
    perHundredUnit: labels.perHundredUnit,
    gaugeTestsSub: labels.gaugeTestsSub,
    gaugeTakenBack: labels.gaugeTakenBack,
    gaugeTakenBackSub: labels.gaugeTakenBackSub,
    tempoTitle: labels.tempoTitle,
    latestCommits: labels.latestCommits(2000),
    latestCount: labels.latestCount(2000),
    gaugeLongestStreak: labels.gaugeLongestStreak,
    gaugeLongestSilence: labels.gaugeLongestSilence,
    gaugeBusiestDay: labels.gaugeBusiestDay,
    busiestDayWithMonth: labels.busiestDayWithMonth("Feb 14, 2026", "Feb 2026", 1420),
    gaugeCodeHalfLife: labels.gaugeCodeHalfLife,
    gaugeCodeHalfLifeSub: labels.gaugeCodeHalfLifeSub,
    gaugeLast90Days: labels.gaugeLast90Days,
    paceBefore: labels.paceBefore,
    paceLast90: labels.paceLast90,
    chronotypesUnavailable: labels.chronotypesUnavailable,
  };
}

function buildFullFixture(): StatsHighlights {
  const matrix = Array.from({ length: 7 }, () => Array.from({ length: 24 }, () => 0));
  for (let wd = 0; wd < 5; wd += 1) {
    matrix[wd]![9] = wd === 0 ? 1 : 4;
    matrix[wd]![10] = 6;
    matrix[wd]![11] = 8;
    matrix[wd]![14] = wd === 2 ? 20 : 10;
    matrix[wd]![15] = 8;
    matrix[wd]![16] = 4;
  }
  matrix[5]![14] = 35;
  matrix[5]![15] = 20;
  matrix[6]![11] = 25;
  matrix[6]![15] = 20;

  const total = matrix.flat().reduce((a, b) => a + b, 0);

  return {
    repo: { id: "repo-1", name: "repowise" },
    scale: {
      file_count: 420,
      symbol_count: 3100,
      module_count: 18,
      total_nloc: 142_500,
      test_nloc: 38_000,
      language_count: 3,
      languages: [
        { language: "typescript", file_count: 240 },
        { language: "python", file_count: 140 },
        { language: "rust", file_count: 40 },
      ],
      size_class: {
        name: "City",
        blurb: "A real city: busy, layered, plenty going on.",
        nloc: 142_500,
      },
    },
    origin: {
      first_commit_at: "2022-01-15T10:00:00Z",
      first_commit_author: "Ada Lovelace",
      first_commit_subject: "initial commit",
      last_commit_at: "2026-03-19T18:00:00Z",
      age_days: 1524,
      total_commits: total,
      contributor_count: 14,
    },
    churn: {
      lines_added: 240_000,
      lines_deleted: 96_000,
      net: 144_000,
      deleted_per_hundred: 40,
    },
    rhythm: {
      window: {
        commits: total,
        first_at: "2022-01-15T10:00:00Z",
        last_at: "2026-03-19T18:00:00Z",
        complete: true,
      },
      punch_card: {
        matrix,
        peak: { weekday: 5, hour: 14, count: 35 },
        busiest_weekday: 5,
        peak_hour: 14,
        total,
        timezone_mode: "author_local",
      },
      velocity: {
        recent_90d: 180,
        prior_90d: 120,
        pct_change: 50,
      },
      busiest_month: { month: "2026-02", total: 142 },
      busiest_day: { date: "2026-02-14", commits: 28 },
      longest_streak: { days: 19, start: "2026-01-01", end: "2026-01-19" },
      longest_silence: { hours: 96, start: "2025-07-01", end: "2025-07-05" },
      active_days: 287,
      code_half_life_days: 64,
    },
    people: {
      owner_count: 8,
      contributor_count: 14,
      single_owner_files: 40,
      silo_count: 3,
      truck_factor: 2,
      chronotypes: [
        {
          name: "Ada Lovelace",
          commits: 80,
          peak_hour: 23,
          label: "night_owl",
          night_pct: 45,
          early_pct: 5,
          hour_commits: Array.from({ length: 24 }, (_, h) => (h === 23 ? 36 : h === 14 ? 44 : 0)),
          weekday_commits: [15, 15, 15, 15, 10, 5, 5],
        },
        {
          name: "Grace Hopper",
          commits: 14,
          peak_hour: 7,
          label: "early_bird",
          night_pct: 0,
          early_pct: 60,
          hour_commits: Array.from({ length: 24 }, (_, h) => (h === 7 ? 14 : 0)),
          weekday_commits: [3, 3, 3, 3, 2, 0, 0],
        },
      ],
      arrivals: [
        { name: "Ada Lovelace", first_commit_at: "2022-01-15T10:00:00Z" },
        { name: "Grace Hopper", first_commit_at: "2023-05-01T10:00:00Z" },
        { name: "Alan Turing", first_commit_at: "2024-09-12T10:00:00Z" },
      ],
    },
    records: {
      longest_function: { name: "parseGraphNodes", file_path: "src/core/parser.ts", lines: 285 },
      most_complex_symbol: { name: "resolveImports", file_path: "src/core/resolver.ts", complexity: 42 },
      most_patched_function: { name: "scheduleJob", file_path: "src/jobs/queue.ts", mod_count: 31 },
      longest_name: {
        name: "buildIncrementalSemanticIndexForWorkspace",
        file_path: "src/index/builder.ts",
      },
      most_common_name: { name: "render", count: 19 },
      symbol_shape: {
        total: 3100,
        async_count: 558,
        async_pct: 18,
        documented_count: 1860,
        documented_pct: 60,
      },
      most_changed_file: { path: "src/core/engine.ts", commit_count: 148 },
      most_central_file: { path: "src/types/index.ts", pagerank: 0.42, import_count: 95 },
      largest_file: { path: "src/core/parser.ts", nloc: 1420 },
      gnarliest_file: { path: "src/core/planner.ts", max_ccn: 38 },
      day_one_files: { count: 7, of: 420 },
      largest_cycle: { files: 4, cycle_count: 2 },
      biggest_commit: {
        sha: "abc1234567",
        subject: "feat: initial index pipeline",
        lines_changed: 8420,
        files_changed: 64,
      },
      widest_commit: {
        sha: "def7654321",
        subject: "refactor: rename package scope",
        files_changed: 180,
        lines_changed: 1420,
      },
      biggest_purge: {
        sha: "fed9876543",
        subject: "chore: drop legacy v1 adapter",
        lines_deleted: 5400,
        lines_added: 120,
      },
    },
  };
}

function buildPartialUtcFixture(): StatsHighlights {
  const matrix = Array.from({ length: 7 }, () => Array.from({ length: 24 }, () => 0));
  matrix[1]![10] = 6;
  matrix[2]![14] = 8;
  matrix[3]![16] = 4;

  return {
    repo: { id: "repo-2", name: "tiny-village" },
    scale: {
      file_count: 85,
      symbol_count: 420,
      module_count: 6,
      total_nloc: 12_400,
      language_count: 1,
      languages: [{ language: "python", file_count: 85 }],
      size_class: {
        name: "Village",
        blurb: "A tidy village. A few neighborhoods, easy to walk.",
        nloc: 12_400,
      },
    },
    origin: {
      first_commit_at: "2024-06-01T12:00:00Z",
      first_commit_author: null,
      first_commit_subject: null,
      last_commit_at: "2026-03-19T12:00:00Z",
      age_days: 200,
      total_commits: 4500,
      contributor_count: 4,
    },
    churn: null,
    rhythm: {
      window: {
        commits: 2000,
        first_at: "2025-09-01T00:00:00Z",
        last_at: "2026-03-19T12:00:00Z",
        complete: false,
      },
      punch_card: {
        matrix,
        peak: { weekday: 2, hour: 14, count: 8 },
        busiest_weekday: 2,
        peak_hour: 14,
        total: 18,
        timezone_mode: "utc",
      },
      velocity: {
        recent_90d: 18,
        prior_90d: 0,
        pct_change: null,
      },
      busiest_month: null,
      busiest_day: { date: "2026-03-01", commits: 5 },
      longest_streak: { days: 1, start: "2026-03-01", end: "2026-03-01" },
      longest_silence: { hours: 0.5, start: "2026-03-01", end: "2026-03-01" },
      active_days: 12,
      code_half_life_days: 1,
    },
    people: {
      owner_count: 2,
      contributor_count: 4,
      single_owner_files: 10,
      silo_count: 1,
      truck_factor: 1,
      chronotypes: [],
      arrivals: [
        { name: "Linus", first_commit_at: "2025-09-05T10:00:00Z" },
        { name: "Margaret", first_commit_at: "2025-11-12T10:00:00Z" },
      ],
    },
    records: {
      most_central_file: { path: "src/app.py", pagerank: 0.55 },
      day_one_files: { count: 1, of: 85 },
      largest_cycle: { files: 2, cycle_count: 1 },
      biggest_commit: {
        sha: "1112223334",
        subject: "feat: add CLI",
        lines_changed: 450,
        files_changed: 8,
      },
    },
    index_storage_bytes: 18 * 1024 * 1024,
  };
}

describe("useStatsLabels", () => {
  it("fills every label the ui defines", () => {
    const labels = labelsFor("en", enMessages);
    expect(Object.keys(labels).sort()).toEqual(Object.keys(DEFAULT_STATS_LABELS).sort());
  });

  it("matches DEFAULT_STATS_LABELS word-for-word in English with zero placeholder leaks", () => {
    const en = evaluateAllLabels(labelsFor("en", enMessages));
    const defaults = evaluateAllLabels(DEFAULT_STATS_LABELS);

    for (const [key, text] of Object.entries(en)) {
      expect(text, key).not.toMatch(/[{}]|views\.stats/);
    }
    expect(en).toEqual(defaults);
  });

  it("formats every zh-CN label cleanly with zero placeholder or key leaks", () => {
    const zh = evaluateAllLabels(labelsFor("zh-CN", zhMessages));
    for (const [key, text] of Object.entries(zh)) {
      expect(text, key).not.toMatch(/[{}]|views\.stats/);
    }
    expect(zh.hourLabel).toContain("0:00");
    expect(zh.hourLabel).toContain("13:00");
    expect(zh.hourLabel).not.toMatch(/am|pm/);
    expect(zh.sentenceSeparator).toBe("");
    expect(zh.paceBefore).toBe("前90天");
    expect(zh.paceLast90).toBe("近90天");
  });

  it("renders <StatsReport> word-for-word identically between default English and en.json on full fixture", () => {
    const data = buildFullFixture();
    const enLabels = labelsFor("en", enMessages);

    const defaultView = render(<StatsReport data={data} />);
    const enView = render(<StatsReport data={data} labels={enLabels} />);

    expect(enView.container.textContent).toBe(defaultView.container.textContent);
    expect(enView.container.innerHTML).toBe(defaultView.container.innerHTML);
    expect(collectAriaLabels(enView.container)).toEqual(collectAriaLabels(defaultView.container));

    for (const cellId of ["0-9", "5-14"]) {
      const defaultCell = defaultView.container.querySelector(`[data-cell="${cellId}"]`);
      const enCell = enView.container.querySelector(`[data-cell="${cellId}"]`);
      expect(defaultCell).not.toBeNull();
      expect(enCell).not.toBeNull();
      fireEvent.click(defaultCell!);
      fireEvent.click(enCell!);
      expect(enView.container.textContent).toBe(defaultView.container.textContent);
    }
  });

  it("renders <StatsReport> word-for-word identically between default English and en.json on partial UTC fixture", () => {
    const data = buildPartialUtcFixture();
    const enLabels = labelsFor("en", enMessages);

    const defaultView = render(<StatsReport data={data} />);
    const enView = render(<StatsReport data={data} labels={enLabels} />);

    expect(enView.container.textContent).toBe(defaultView.container.textContent);
    expect(enView.container.innerHTML).toBe(defaultView.container.innerHTML);
    expect(collectAriaLabels(enView.container)).toEqual(collectAriaLabels(defaultView.container));
  });

  it("fully localizes <StatsReport> in zh-CN across both fixtures", () => {
    const zhLabels = labelsFor("zh-CN", zhMessages);

    const fullView = render(<StatsReport data={buildFullFixture()} labels={zhLabels} />);
    const fullText = fullView.container.textContent ?? "";
    const fullAria = collectAriaLabels(fullView.container).join(" | ");

    expect(fullText).toContain("代码账本");
    expect(fullText).toContain("每写下 100 行代码，就有 40 行被回撤。");
    expect(fullText).toContain("纪录");
    expect(fullText).toContain("编程语言");
    expect(fullText).toContain("工作发生的时段");
    expect(fullText).toContain("谁在什么时段写代码");
    expect(fullText).toContain("周末工坊");
    expect(fullText).toContain("最长函数");
    expect(fullText).toContain("按文件数");
    expect(fullText).toContain("前90天");
    expect(fullText).toContain("近90天");

    const forbiddenFull = [
      "The ledger",
      "For every 100 lines ever written",
      "When the work happens",
      "Who keeps which hours",
      "Lines of code",
      "Taken back",
      "By file count",
      "Weekend Workshop",
      "Longest function",
      "Records",
      "Busiest weekday",
      "Quiet hours",
      "Weekend share",
      "Night Owl",
      "Early bird",
    ];
    for (const phrase of forbiddenFull) {
      expect(fullText, `unexpected English text: ${phrase}`).not.toContain(phrase);
      expect(fullAria, `unexpected English aria-label: ${phrase}`).not.toContain(phrase);
    }

    const partialView = render(<StatsReport data={buildPartialUtcFixture()} labels={zhLabels} />);
    const partialText = partialView.container.textContent ?? "";
    const partialAria = collectAriaLabels(partialView.container).join(" | ");

    expect(partialText).toContain("村庄");
    expect(partialText).toContain("整洁的小村");
    expect(partialText).toContain("按 UTC 时间");
    expect(partialText).toContain("首次出现");
    expect(partialText).toContain("提交时段习惯需要每次提交的当地时间");
    expect(partialText).toContain("不到");
    expect(partialText).toContain("1 小时");

    const forbiddenPartial = [
      "A tidy village",
      "Hours in UTC",
      "First seen",
      "Commit-hour habits",
      "Under",
      "an hour",
      "Most central file",
      "Records",
    ];
    for (const phrase of forbiddenPartial) {
      expect(partialText, `unexpected English text: ${phrase}`).not.toContain(phrase);
      expect(partialAria, `unexpected English aria-label: ${phrase}`).not.toContain(phrase);
    }
  });
});
