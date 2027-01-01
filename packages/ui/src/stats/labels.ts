/**
 * Every string the Stats page and its subcomponents render, so a host can
 * translate them without pulling an i18n runtime into `@repowise-dev/ui`.
 * Every component accepts `labels?: Partial<...>` and falls back to these
 * English defaults.
 */

import { Fragment, createElement, type ReactNode } from "react";
import type { StatsSizeClass } from "@repowise-dev/types/stats";
import { formatNumber } from "../lib/format";

/** Seven weekday labels in Monday..Sunday order (index 0 = Monday). */
export type WeekdayTuple = readonly [string, string, string, string, string, string, string];

/** Wraps an emphasized fragment (such as a `<strong>`, `<b>`, or `<q>`). */
export type TagWrapper = (chunks: ReactNode) => ReactNode;

const frag = (...children: ReactNode[]): ReactNode => createElement(Fragment, null, ...children);

export interface StatsTimeLabels {
  weekdays: WeekdayTuple;
  weekdaysShort: WeekdayTuple;
  hourLabel: (hour24: number) => string;
  joinTwoDays: (first: string, second: string) => string;
  dateRange: (start: string, end: string) => string;
  daysUnit: (count: number) => string;
  hoursUnit: (count: number) => string;
  yearsUnit: (count: number) => string;
  commitsUnit: (count: number) => string;
  sentenceSeparator: string;
}

export interface StatsNumbersLabels {
  momentumRecentOnly: string;
  momentumSame: (prior: number) => string;
  momentumUp: (prior: number) => string;
  momentumDown: (prior: number) => string;
  momentumCompare: (recent: number, prior: number) => string;
  momentumSteady: string;
  underAnHourValue: string;
  underAnHourUnit: string;
}

export interface RepoArchetypeLabels {
  archetypeWeekendProjectName: string;
  archetypeWeekendProjectBecause: (pct: number, days: string) => string;
  archetypeNightShiftName: string;
  archetypeNightShiftBecause: (pct: number) => string;
  archetypeDawnPatrolName: string;
  archetypeDawnPatrolBecause: (pct: number) => string;
  archetypeWeekendWorkshopName: string;
  archetypeWeekendWorkshopBecause: (pct: number, days: string) => string;
  archetypeOfficeHoursName: string;
  archetypeOfficeHoursBecause: (pct: number) => string;
  archetypeAlwaysOnName: string;
  archetypeAlwaysOnBecause: (hours: number) => string;
  archetypeSteadyStateName: string;
  archetypeSteadyStateBecause: (day: string) => string;
}

export interface OriginBlockLabels {
  originRootCommit: (params: {
    date: string;
    subject: string | null;
    author: string | null;
    quote: TagWrapper;
  }) => ReactNode;
}

export interface PunchCardLabels {
  punchCardAriaLabel: string;
  punchCardTitle: string;
  punchCardClockLocal: string;
  punchCardClockUtc: string;
  punchCardGridAriaLabel: string;
  punchCardCellReadout: (params: {
    day: string;
    hour: string;
    commits: number;
    pct: number;
    bold: TagWrapper;
  }) => ReactNode;
  punchCardPeakReadout: (params: {
    day: string;
    hour: string;
    commits: number;
    bold: TagWrapper;
  }) => ReactNode;
  punchCardFooterLocal: string;
  punchCardFooterUtc: string;
  punchCardWeekendShareLabel: string;
  punchCardWeekendShare: (params: { pct: number; days: string; bold: TagWrapper }) => ReactNode;
  punchCardQuietHoursLabel: string;
  punchCardQuietHoursPartial: (params: {
    commits: number;
    from: string;
    to: string;
    bold: TagWrapper;
  }) => ReactNode;
  punchCardQuietHoursAll: (params: { from: string; to: string; bold: TagWrapper }) => ReactNode;
  punchCardBusiestWeekdayLabel: string;
  punchCardBusiestWeekday: (params: { day: string; commits: number; bold: TagWrapper }) => ReactNode;
}

export interface StatsReportOwnLabels {
  thisRepo: string;
  asOf: (date: string) => string;
  headlineArchetype: (name: string, archetype: string, strong: TagWrapper) => ReactNode;
  headlineSize: (name: string, size: string, strong: TagWrapper) => ReactNode;
  sizeClass: (size: StatsSizeClass) => { name: string; blurb: string };
  indexStorage: (size: string) => string;
  scopeComplete: (range: string) => string;
  scopePartial: (commits: number, total: number, range: string) => string;
  gaugeLinesOfCode: string;
  gaugeAge: string;
  sinceDate: (date: string) => string;
  gaugePeople: string;
  gaugePeopleSub: string;
  gaugeActiveDays: string;
  gaugeActiveDaysPartial: (commits: number) => string;
  gaugeActiveDaysAll: string;
  gaugeTests: string;
  perHundredUnit: string;
  gaugeTestsSub: string;
  gaugeTakenBack: string;
  gaugeTakenBackSub: string;
  tempoTitle: string;
  latestCommits: (commits: number) => string;
  latestCount: (commits: number) => string;
  gaugeLongestStreak: string;
  gaugeLongestSilence: string;
  gaugeBusiestDay: string;
  busiestDayWithMonth: (date: string, month: string, total: number) => string;
  gaugeCodeHalfLife: string;
  gaugeCodeHalfLifeSub: string;
  gaugeLast90Days: string;
  paceBefore: string;
  paceLast90: string;
  chronotypesUnavailable: string;
}

export interface StatsLabels
  extends StatsTimeLabels,
    StatsNumbersLabels,
    RepoArchetypeLabels,
    OriginBlockLabels,
    PunchCardLabels,
    StatsReportOwnLabels {}

export const DEFAULT_STATS_LABELS: StatsLabels = {
  weekdays: ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
  weekdaysShort: ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
  hourLabel: (h) => `${h % 12 === 0 ? 12 : h % 12}${h < 12 ? "am" : "pm"}`,
  joinTwoDays: (first, second) => `${first} and ${second}`,
  dateRange: (start, end) => `${start} to ${end}`,
  daysUnit: (count) => (count === 1 ? "day" : "days"),
  hoursUnit: (count) => (count === 1 ? "hour" : "hours"),
  yearsUnit: (count) => (count === 1 ? "year" : "years"),
  commitsUnit: () => "commits",
  sentenceSeparator: " ",

  momentumRecentOnly: "in the last 90 days",
  momentumSame: (prior) => `the same as ${formatNumber(prior)} the 90 days before`,
  momentumUp: (prior) => `up from ${formatNumber(prior)} the 90 days before`,
  momentumDown: (prior) => `down from ${formatNumber(prior)} the 90 days before`,
  momentumCompare: (recent, prior) =>
    `${formatNumber(recent)} commits against ${formatNumber(prior)} the 90 days before`,
  momentumSteady: "Steady",
  underAnHourValue: "Under",
  underAnHourUnit: "an hour",

  archetypeWeekendProjectName: "Weekend Project",
  archetypeWeekendProjectBecause: (pct, days) =>
    `${pct}% of commits land on ${days}. This is somebody's nights-and-weekends thing.`,
  archetypeNightShiftName: "Night Shift",
  archetypeNightShiftBecause: (pct) => `${pct}% of commits are written between 10pm and 5am.`,
  archetypeDawnPatrolName: "Dawn Patrol",
  archetypeDawnPatrolBecause: (pct) =>
    `${pct}% of commits land before 9am, most of it shipped before the day starts.`,
  archetypeWeekendWorkshopName: "Weekend Workshop",
  archetypeWeekendWorkshopBecause: (pct, days) =>
    `${pct}% of commits land on ${days}. The week does not stop on Friday.`,
  archetypeOfficeHoursName: "Office Hours",
  archetypeOfficeHoursBecause: (pct) =>
    `${pct}% of commits fall inside working hours on working days.`,
  archetypeAlwaysOnName: "Always On",
  archetypeAlwaysOnBecause: (hours) =>
    `It takes ${hours} different hours of the day to account for 80% of the work.`,
  archetypeSteadyStateName: "Steady State",
  archetypeSteadyStateBecause: (day) =>
    `Busiest on ${day}s, with no strong pull toward any part of the clock.`,

  originRootCommit: ({ date, subject, author, quote }) =>
    frag(
      `Root commit, ${date}`,
      subject ? frag(": ", quote(subject)) : null,
      author ? ` by ${author}` : null,
      ".",
    ),

  punchCardAriaLabel: "Coding rhythm",
  punchCardTitle: "When the work happens",
  punchCardClockLocal: "Each author's local time",
  punchCardClockUtc: "Hours in UTC",
  punchCardGridAriaLabel: "Commits by weekday and hour. Use the arrow keys to read each hour.",
  punchCardCellReadout: ({ day, hour, commits, pct, bold }) =>
    frag(
      bold(`${day}, ${hour}`),
      `: ${formatNumber(commits)} commit${commits === 1 ? "" : "s"}, ${pct}% of all work.`,
    ),
  punchCardPeakReadout: ({ day, hour, commits, bold }) =>
    frag(
      "Busiest hour: ",
      bold(`${day}, ${hour}`),
      `, ${formatNumber(commits)} commits. Tap or point at any hour to read it.`,
    ),
  punchCardFooterLocal:
    "Each commit sits at its author's own local time, from the UTC offset git recorded with it.",
  punchCardFooterUtc:
    "Too few commits carry a UTC offset, so hours are shown in UTC rather than mixing two clocks.",
  punchCardWeekendShareLabel: "Weekend share",
  punchCardWeekendShare: ({ pct, days, bold }) =>
    frag(bold(`${pct}%`), ` of commits land on ${days}.`),
  punchCardQuietHoursLabel: "Quiet hours",
  punchCardQuietHoursPartial: ({ commits, from, to, bold }) =>
    frag(
      `None of the latest ${formatNumber(commits)} commits landed between `,
      bold(from),
      " and ",
      bold(to),
      ".",
    ),
  punchCardQuietHoursAll: ({ from, to, bold }) =>
    frag("No commit has ever landed between ", bold(from), " and ", bold(to), "."),
  punchCardBusiestWeekdayLabel: "Busiest weekday",
  punchCardBusiestWeekday: ({ day, commits, bold }) =>
    frag(bold(day), `, with ${formatNumber(commits)} commits.`),

  thisRepo: "This repo",
  asOf: (date) => `As of ${date}`,
  headlineArchetype: (name, archetype, strong) =>
    frag(`${name} ships like a `, strong(archetype), "."),
  headlineSize: (name, size, strong) => frag(`${name} is a `, strong(size), "."),
  sizeClass: (size) => ({ name: size.name, blurb: size.blurb }),
  indexStorage: (size) =>
    `Its Repowise index (documentation, symbols and vectors) takes ${size} on disk.`,
  scopeComplete: (range) => `Every commit, ${range}.`,
  scopePartial: (commits, total, range) =>
    `Drawn from the latest ${formatNumber(commits)} of ${formatNumber(total)} commits, ${range}.`,
  gaugeLinesOfCode: "Lines of code",
  gaugeAge: "Age",
  sinceDate: (date) => `since ${date}`,
  gaugePeople: "People",
  gaugePeopleSub: "have committed",
  gaugeActiveDays: "Active days",
  gaugeActiveDaysPartial: (commits) => `in the latest ${formatNumber(commits)} commits`,
  gaugeActiveDaysAll: "with at least one commit",
  gaugeTests: "Tests",
  perHundredUnit: "per 100",
  gaugeTestsSub: "lines of source",
  gaugeTakenBack: "Taken back",
  gaugeTakenBackSub: "lines ever written",
  tempoTitle: "Tempo",
  latestCommits: (commits) => `Latest ${formatNumber(commits)} commits`,
  latestCount: (commits) => `latest ${formatNumber(commits)}`,
  gaugeLongestStreak: "Longest streak",
  gaugeLongestSilence: "Longest silence",
  gaugeBusiestDay: "Busiest day",
  busiestDayWithMonth: (date, month, total) =>
    `${date}. Busiest month ${month}, ${formatNumber(total)}`,
  gaugeCodeHalfLife: "Code half-life",
  gaugeCodeHalfLifeSub: "Half the files have gone unchanged this long",
  gaugeLast90Days: "Last 90 days",
  paceBefore: "before",
  paceLast90: "last 90",
  chronotypesUnavailable:
    "Commit-hour habits need each commit's local time, which this index does not carry.",
};

/** The defaults with a host's overrides on top. */
export function statsLabels(overrides?: Partial<StatsLabels> | undefined): StatsLabels {
  return overrides ? { ...DEFAULT_STATS_LABELS, ...overrides } : DEFAULT_STATS_LABELS;
}

/** Join one or more weekday names using the locale's two-day joiner. */
export function joinDayNames(
  days: string[],
  joinTwo: (first: string, second: string) => string,
): string {
  if (days.length === 0) return "";
  return days.reduce((acc, day) => joinTwo(acc, day));
}
