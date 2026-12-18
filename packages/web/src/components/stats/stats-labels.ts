import { useMemo, type ReactNode } from "react";
import {
  useTranslations,
  type RichTranslationValues,
  type TranslationValues,
} from "next-intl";
import type {
  ArchetypeLabels,
  ArrivalsTimelineLabels,
  ChronotypeListLabels,
  ChurnLedgerLabels,
  LanguageSplitLabels,
  OriginBlockLabels,
  PunchCardLabels,
  RecordsListLabels,
  StatsLabels,
  StatsNumbersLabels,
  StatsReportOwnLabels,
  StatsTimeLabels,
} from "@repowise-dev/ui/stats/labels";

/** A translator scoped to `views.stats.ui`, from `useTranslations` or `getTranslations`. */
export type StatsTranslator = {
  (key: string, values?: TranslationValues): string;
  rich(key: string, values?: RichTranslationValues): ReactNode;
};

function timeAndNumbersLabels(t: StatsTranslator): StatsTimeLabels & StatsNumbersLabels {
  return {
    weekdays: [
      t("weekdays.mon"),
      t("weekdays.tue"),
      t("weekdays.wed"),
      t("weekdays.thu"),
      t("weekdays.fri"),
      t("weekdays.sat"),
      t("weekdays.sun"),
    ],
    weekdaysShort: [
      t("weekdaysShort.mon"),
      t("weekdaysShort.tue"),
      t("weekdaysShort.wed"),
      t("weekdaysShort.thu"),
      t("weekdaysShort.fri"),
      t("weekdaysShort.sat"),
      t("weekdaysShort.sun"),
    ],
    hourLabel: (h) =>
      t("hour", {
        hour24: h,
        hour12: h % 12 === 0 ? 12 : h % 12,
        period: h < 12 ? "am" : "pm",
      }),
    joinTwoDays: (first, second) => t("joinTwoDays", { first, second }),
    dateRange: (start, end) => t("dateRange", { start, end }),
    daysUnit: (count) => t("daysUnit", { count }),
    hoursUnit: (count) => t("hoursUnit", { count }),
    yearsUnit: (count) => t("yearsUnit", { count }),
    commitsUnit: (count) => t("commitsUnit", { count }),
    sentenceSeparator: t("sentenceSeparator"),
    momentumRecentOnly: t("momentumRecentOnly"),
    momentumSame: (prior) => t("momentumSame", { prior }),
    momentumUp: (prior) => t("momentumUp", { prior }),
    momentumDown: (prior) => t("momentumDown", { prior }),
    momentumCompare: (recent, prior) => t("momentumCompare", { recent, prior }),
    momentumSteady: t("momentumSteady"),
    underAnHourValue: t("underAnHourValue"),
    underAnHourUnit: t("underAnHourUnit"),
  };
}

function archetypeLabels(t: StatsTranslator): ArchetypeLabels {
  return {
    archetypeWeekendProjectName: t("archetypeWeekendProjectName"),
    archetypeWeekendProjectBecause: (pct, days) =>
      t("archetypeWeekendProjectBecause", { pct, days }),
    archetypeNightShiftName: t("archetypeNightShiftName"),
    archetypeNightShiftBecause: (pct) => t("archetypeNightShiftBecause", { pct }),
    archetypeDawnPatrolName: t("archetypeDawnPatrolName"),
    archetypeDawnPatrolBecause: (pct) => t("archetypeDawnPatrolBecause", { pct }),
    archetypeWeekendWorkshopName: t("archetypeWeekendWorkshopName"),
    archetypeWeekendWorkshopBecause: (pct, days) =>
      t("archetypeWeekendWorkshopBecause", { pct, days }),
    archetypeOfficeHoursName: t("archetypeOfficeHoursName"),
    archetypeOfficeHoursBecause: (pct) => t("archetypeOfficeHoursBecause", { pct }),
    archetypeAlwaysOnName: t("archetypeAlwaysOnName"),
    archetypeAlwaysOnBecause: (hours) => t("archetypeAlwaysOnBecause", { hours }),
    archetypeSteadyStateName: t("archetypeSteadyStateName"),
    archetypeSteadyStateBecause: (day) => t("archetypeSteadyStateBecause", { day }),
    contributorNightOwlName: t("contributorNightOwlName"),
    contributorNightOwlBecause: (pct) => t("contributorNightOwlBecause", { pct }),
    contributorDawnPatrolName: t("contributorDawnPatrolName"),
    contributorDawnPatrolBecause: (pct) => t("contributorDawnPatrolBecause", { pct }),
    contributorWeekendWarriorName: t("contributorWeekendWarriorName"),
    contributorWeekendWarriorBecause: (pct) => t("contributorWeekendWarriorBecause", { pct }),
    contributorNineToFiverName: t("contributorNineToFiverName"),
    contributorNineToFiverBecause: (pct) => t("contributorNineToFiverBecause", { pct }),
    contributorClockworkName: t("contributorClockworkName"),
    contributorClockworkBecause: (hours) => t("contributorClockworkBecause", { hours }),
    contributorTheCloserName: t("contributorTheCloserName"),
    contributorTheCloserBecause: (hour) => t("contributorTheCloserBecause", { hour }),
    contributorAfternoonRegularName: t("contributorAfternoonRegularName"),
    contributorAfternoonRegularBecause: (hour) =>
      t("contributorAfternoonRegularBecause", { hour }),
    contributorDaylightName: t("contributorDaylightName"),
    contributorDaylightBecause: (hour) => t("contributorDaylightBecause", { hour }),
  };
}

function rhythmLabels(t: StatsTranslator): OriginBlockLabels & PunchCardLabels {
  return {
    originRootCommit: ({ date, subject, author, quote }) => {
      if (subject && author) {
        return t.rich("originWithSubjectAndAuthor", { date, subject, author, q: quote });
      }
      if (subject) {
        return t.rich("originWithSubject", { date, subject, q: quote });
      }
      if (author) {
        return t("originWithAuthor", { date, author });
      }
      return t("originDateOnly", { date });
    },
    punchCardAriaLabel: t("punchCardAriaLabel"),
    punchCardTitle: t("punchCardTitle"),
    punchCardClockLocal: t("punchCardClockLocal"),
    punchCardClockUtc: t("punchCardClockUtc"),
    punchCardGridAriaLabel: t("punchCardGridAriaLabel"),
    punchCardCellReadout: ({ day, hour, commits, pct, bold }) =>
      t.rich("punchCardCellReadout", { day, hour, commits, pct, b: bold }),
    punchCardPeakReadout: ({ day, hour, commits, bold }) =>
      t.rich("punchCardPeakReadout", { day, hour, commits, b: bold }),
    punchCardFooterLocal: t("punchCardFooterLocal"),
    punchCardFooterUtc: t("punchCardFooterUtc"),
    punchCardWeekendShareLabel: t("punchCardWeekendShareLabel"),
    punchCardWeekendShare: ({ pct, days, bold }) =>
      t.rich("punchCardWeekendShare", { pct, days, b: bold }),
    punchCardQuietHoursLabel: t("punchCardQuietHoursLabel"),
    punchCardQuietHoursPartial: ({ commits, from, to, bold }) =>
      t.rich("punchCardQuietHoursPartial", { commits, from, to, b: bold }),
    punchCardQuietHoursAll: ({ from, to, bold }) =>
      t.rich("punchCardQuietHoursAll", { from, to, b: bold }),
    punchCardBusiestWeekdayLabel: t("punchCardBusiestWeekdayLabel"),
    punchCardBusiestWeekday: ({ day, commits, bold }) =>
      t.rich("punchCardBusiestWeekday", { day, commits, b: bold }),
  };
}

function recordsLabels(t: StatsTranslator): RecordsListLabels {
  return {
    recordsAriaLabel: t("recordsAriaLabel"),
    recordsTitle: t("recordsTitle"),
    recordsCountSummary: (count) => t("recordsCountSummary", { count }),
    recordsColRecord: t("recordsColRecord"),
    recordsColHolder: t("recordsColHolder"),
    recordsColFigure: t("recordsColFigure"),
    recordsGroupFunctions: t("recordsGroupFunctions"),
    recordsGroupFiles: t("recordsGroupFiles"),
    recordsGroupCommits: t("recordsGroupCommits"),
    recordsGroupCommitsScoped: (scope) => t("recordsGroupCommitsScoped", { scope }),
    recordInFile: (file) => t("recordInFile", { file }),
    recordLongestFunction: t("recordLongestFunction"),
    recordMostComplexSymbol: t("recordMostComplexSymbol"),
    recordMostPatchedFunction: t("recordMostPatchedFunction"),
    recordMostPatchedSub: (file) => t("recordMostPatchedSub", { file }),
    recordLongestName: t("recordLongestName"),
    recordMostReusedName: t("recordMostReusedName"),
    recordMostReusedSub: t("recordMostReusedSub"),
    recordDocumentedSymbols: t("recordDocumentedSymbols"),
    recordDocumentedPrimary: t("recordDocumentedPrimary"),
    recordDocumentedSub: ({ documented, total, asyncPct }) =>
      t("recordDocumentedSub", { documented, total, asyncPct }),
    recordMostChangedFile: t("recordMostChangedFile"),
    recordMostImportedFile: t("recordMostImportedFile"),
    recordMostCentralFile: t("recordMostCentralFile"),
    recordMostCentralSub: t("recordMostCentralSub"),
    recordLargestFile: t("recordLargestFile"),
    recordGnarliestFile: t("recordGnarliestFile"),
    recordGnarliestSub: t("recordGnarliestSub"),
    recordDayOneFiles: t("recordDayOneFiles"),
    recordDayOnePrimary: t("recordDayOnePrimary"),
    recordDayOneSub: (total) => t("recordDayOneSub", { total }),
    recordLargestCycle: t("recordLargestCycle"),
    recordLargestCyclePrimary: t("recordLargestCyclePrimary"),
    recordLargestCycleSub: (count) => t("recordLargestCycleSub", { count }),
    recordBiggestCommit: t("recordBiggestCommit"),
    recordBiggestCommitSub: (files) => t("recordBiggestCommitSub", { files }),
    recordWidestCommit: t("recordWidestCommit"),
    recordWidestCommitSub: (lines) => t("recordWidestCommitSub", { lines }),
    recordBiggestCleanup: t("recordBiggestCleanup"),
    recordBiggestCleanupSub: (added, deleted) => t("recordBiggestCleanupSub", { added, deleted }),
    unitLines: t("unitLines"),
    unitComplexity: t("unitComplexity"),
    unitCharacters: t("unitCharacters"),
    unitFunctions: t("unitFunctions"),
    unitImporters: t("unitImporters"),
    unitFiles: t("unitFiles"),
    filesUnit: (count) => t("filesUnit", { count }),
    unitLinesNetRemoved: t("unitLinesNetRemoved"),
  };
}

function sidePanelLabels(
  t: StatsTranslator,
): ChurnLedgerLabels & LanguageSplitLabels & ArrivalsTimelineLabels & ChronotypeListLabels {
  return {
    ledgerAriaLabel: t("ledgerAriaLabel"),
    ledgerTitle: t("ledgerTitle"),
    ledgerSentence: (count, strong) => t.rich("ledgerSentence", { count, strong }),
    ledgerBarAriaLabel: ({ standing, written, deleted }) =>
      t("ledgerBarAriaLabel", { standing, written, deleted }),
    ledgerStandingItem: (count) => t("ledgerStandingItem", { count }),
    ledgerTakenBackItem: (count) => t("ledgerTakenBackItem", { count }),
    ledgerWrittenItem: (count) => t("ledgerWrittenItem", { count }),
    languagesAriaLabel: t("languagesAriaLabel"),
    languagesTitle: t("languagesTitle"),
    languagesByFileCount: t("languagesByFileCount"),
    arrivalsAriaLabel: t("arrivalsAriaLabel"),
    arrivalsTitle: t("arrivalsTitle"),
    arrivalsFirstSeenTitle: t("arrivalsFirstSeenTitle"),
    arrivalsPeopleCount: (count) => t("arrivalsPeopleCount", { count }),
    arrivalsChartAriaLabel: ({ count, first, last }) =>
      t("arrivalsChartAriaLabel", { count, first, last }),
    arrivalsPartialNote: (date) => t("arrivalsPartialNote", { date }),
    chronotypeAriaLabel: t("chronotypeAriaLabel"),
    chronotypeTitle: t("chronotypeTitle"),
    chronotypeSubtitle: (minCommits) => t("chronotypeSubtitle", { minCommits }),
    chronotypeCommits: (commits) => t("chronotypeCommits", { commits }),
    chronotypeStripAriaLabel: (name) => t("chronotypeStripAriaLabel", { name }),
    chronotypePeaksAround: (hour) => t("chronotypePeaksAround", { hour }),
    chronotypePlainNightOwl: t("chronotypePlainNightOwl"),
    chronotypePlainEarlyBird: t("chronotypePlainEarlyBird"),
    chronotypePlainDaylight: t("chronotypePlainDaylight"),
  };
}

function sizeClassMap(t: StatsTranslator): Record<string, { name: string; blurb: string }> {
  return {
    Seedling: {
      name: t("sizeClasses.seedling.name"),
      blurb: t("sizeClasses.seedling.blurb"),
    },
    Hamlet: {
      name: t("sizeClasses.hamlet.name"),
      blurb: t("sizeClasses.hamlet.blurb"),
    },
    Village: {
      name: t("sizeClasses.village.name"),
      blurb: t("sizeClasses.village.blurb"),
    },
    Town: {
      name: t("sizeClasses.town.name"),
      blurb: t("sizeClasses.town.blurb"),
    },
    City: {
      name: t("sizeClasses.city.name"),
      blurb: t("sizeClasses.city.blurb"),
    },
    Metropolis: {
      name: t("sizeClasses.metropolis.name"),
      blurb: t("sizeClasses.metropolis.blurb"),
    },
    Megalopolis: {
      name: t("sizeClasses.megalopolis.name"),
      blurb: t("sizeClasses.megalopolis.blurb"),
    },
  };
}

function reportOwnLabels(t: StatsTranslator): StatsReportOwnLabels {
  const sizeClasses = sizeClassMap(t);
  return {
    thisRepo: t("thisRepo"),
    asOf: (date) => t("asOf", { date }),
    headlineArchetype: (name, archetype, strong) =>
      t.rich("headlineArchetype", { name, archetype, strong }),
    headlineSize: (name, size, strong) => t.rich("headlineSize", { name, size, strong }),
    sizeClass: (size) => sizeClasses[size.name] ?? { name: size.name, blurb: size.blurb },
    indexStorage: (size) => t("indexStorage", { size }),
    scopeComplete: (range) => t("scopeComplete", { range }),
    scopePartial: (commits, total, range) => t("scopePartial", { commits, total, range }),
    gaugeLinesOfCode: t("gaugeLinesOfCode"),
    gaugeAge: t("gaugeAge"),
    sinceDate: (date) => t("sinceDate", { date }),
    gaugePeople: t("gaugePeople"),
    gaugePeopleSub: t("gaugePeopleSub"),
    gaugeActiveDays: t("gaugeActiveDays"),
    gaugeActiveDaysPartial: (commits) => t("gaugeActiveDaysPartial", { commits }),
    gaugeActiveDaysAll: t("gaugeActiveDaysAll"),
    gaugeTests: t("gaugeTests"),
    perHundredUnit: t("perHundredUnit"),
    gaugeTestsSub: t("gaugeTestsSub"),
    gaugeTakenBack: t("gaugeTakenBack"),
    gaugeTakenBackSub: t("gaugeTakenBackSub"),
    tempoTitle: t("tempoTitle"),
    latestCommits: (commits) => t("latestCommits", { commits }),
    latestCount: (commits) => t("latestCount", { commits }),
    gaugeLongestStreak: t("gaugeLongestStreak"),
    gaugeLongestSilence: t("gaugeLongestSilence"),
    gaugeBusiestDay: t("gaugeBusiestDay"),
    busiestDayWithMonth: (date, month, total) => t("busiestDayWithMonth", { date, month, total }),
    gaugeCodeHalfLife: t("gaugeCodeHalfLife"),
    gaugeCodeHalfLifeSub: t("gaugeCodeHalfLifeSub"),
    gaugeLast90Days: t("gaugeLast90Days"),
    paceBefore: t("paceBefore"),
    paceLast90: t("paceLast90"),
    chronotypesUnavailable: t("chronotypesUnavailable"),
  };
}

/**
 * The Stats page's copy from the catalog. `t` is scoped to `views.stats.ui`.
 */
export function buildStatsLabels(t: StatsTranslator): StatsLabels {
  return {
    ...timeAndNumbersLabels(t),
    ...archetypeLabels(t),
    ...rhythmLabels(t),
    ...recordsLabels(t),
    ...sidePanelLabels(t),
    ...reportOwnLabels(t),
  };
}

/** The same copy in a client component, memoised on the translator. */
export function useStatsLabels(): StatsLabels {
  const t = useTranslations("views.stats.ui");
  return useMemo(() => buildStatsLabels(t), [t]);
}
