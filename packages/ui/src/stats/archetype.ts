/**
 * Naming the shape of when work happens.
 *
 * A heatmap says *when*. A name says what kind of team this is, and that is the
 * part someone screenshots. The rule that keeps it from being a horoscope: every
 * name is earned by a stated threshold, and the reason travels with it so the
 * page can always show its working. When nothing is distinctive, the honest
 * neutral label wins rather than a forced joke.
 *
 * Naming lives here rather than server-side for one reason that is not
 * stylistic: half the thresholds depend on which days count as the weekend, and
 * that is a reader preference. A "weekend warrior" decided in Python would be
 * wrong for every team that rests Friday and Saturday.
 */

import type { StatsChronotype } from "@repowise-dev/types/stats";
import {
  joinDayNames,
  statsLabels,
  type ArchetypeLabels,
  type StatsTimeLabels,
} from "./labels";

export interface Archetype {
  /** Short display name. */
  name: string;
  /** The evidence that earned it. Rendered next to the name, always. */
  because: string;
}

/**
 * Below this, a label is noise rather than a habit.
 *
 * The chronotype list itself keeps the server's lower floor, because a peak
 * hour off 10 commits is still a fact. A *name* off 10 commits is a guess
 * wearing a costume, so naming holds out for more.
 */
export const NAME_MIN_COMMITS = 25;

/** Hours counted as the night block, and as the dawn block. */
const NIGHT_HOURS = [22, 23, 0, 1, 2, 3, 4];
const DAWN_HOURS = [5, 6, 7, 8];
/** Conventional working hours, 9am through 5:59pm. */
const CORE_HOURS = [9, 10, 11, 12, 13, 14, 15, 16, 17];

const sum = (ns: number[]): number => ns.reduce((a, b) => a + b, 0);
const pct = (part: number, total: number): number =>
  total > 0 ? Math.round((part / total) * 1000) / 10 : 0;

function shareOfHours(hours: number[], picks: number[], total: number): number {
  return pct(
    picks.reduce((a, h) => a + (hours[h] ?? 0), 0),
    total,
  );
}

/**
 * Fewest distinct hours-of-day that together hold 80% of the commits.
 *
 * A concentration measure that survives volume: someone with 600 commits inside
 * a six-hour window and someone with 30 inside the same window score the same.
 * High values mean the work never really stops.
 */
function hoursToCover80(hours: number[], total: number): number {
  if (total <= 0) return 0;
  const target = total * 0.8;
  let acc = 0;
  let n = 0;
  for (const v of [...hours].sort((a, b) => b - a)) {
    acc += v;
    n += 1;
    if (acc >= target) break;
  }
  return n;
}

/**
 * Name a repository from its weekday-by-hour commit matrix.
 *
 * Tested in order, first match wins, so the most distinctive trait is the one
 * that gets to name you. Ordering is by how unusual the shape is, not by how
 * flattering it sounds: a repo that is both weekend-heavy and nocturnal is more
 * interestingly nocturnal.
 *
 * Returns null when there is not enough history to say anything.
 */
export function repoArchetype(
  matrix: number[][],
  weekendDays: readonly number[],
  labels?: Partial<ArchetypeLabels & StatsTimeLabels> | undefined,
): Archetype | null {
  if (!matrix || matrix.length !== 7) return null;

  const dayTotals = matrix.map(sum);
  const total = sum(dayTotals);
  if (total < NAME_MIN_COMMITS) return null;

  const l = statsLabels(labels);
  const hours = Array.from({ length: 24 }, (_, h) => matrix.reduce((a, r) => a + (r[h] ?? 0), 0));
  const weekend = pct(
    dayTotals.reduce((a, v, wd) => a + (weekendDays.includes(wd) ? v : 0), 0),
    total,
  );
  const night = shareOfHours(hours, NIGHT_HOURS, total);
  const dawn = shareOfHours(hours, DAWN_HOURS, total);
  // The repo matrix carries the joint distribution, so "core" here is exact:
  // working hours on working days, not two marginals multiplied together.
  const core = pct(
    matrix.reduce(
      (a, row, wd) =>
        a + (weekendDays.includes(wd) ? 0 : CORE_HOURS.reduce((b, h) => b + (row[h] ?? 0), 0)),
      0,
    ),
    total,
  );
  const spread = hoursToCover80(hours, total);

  const busiestDay = l.weekdays[dayTotals.indexOf(Math.max(...dayTotals))] ?? "";
  const weekendNames = joinDayNames(
    weekendDays.map((d) => l.weekdaysShort[d]).filter((d): d is string => Boolean(d)),
    l.joinTwoDays,
  );

  if (weekend >= 45) {
    return {
      name: l.archetypeWeekendProjectName,
      because: l.archetypeWeekendProjectBecause(Math.round(weekend), weekendNames),
    };
  }
  if (night >= 20) {
    return {
      name: l.archetypeNightShiftName,
      because: l.archetypeNightShiftBecause(Math.round(night)),
    };
  }
  if (dawn >= 20) {
    return {
      name: l.archetypeDawnPatrolName,
      because: l.archetypeDawnPatrolBecause(Math.round(dawn)),
    };
  }
  if (weekend >= 28) {
    return {
      name: l.archetypeWeekendWorkshopName,
      because: l.archetypeWeekendWorkshopBecause(Math.round(weekend), weekendNames),
    };
  }
  if (core >= 65 && weekend < 15) {
    return {
      name: l.archetypeOfficeHoursName,
      because: l.archetypeOfficeHoursBecause(Math.round(core)),
    };
  }
  if (spread >= 14) {
    return {
      name: l.archetypeAlwaysOnName,
      because: l.archetypeAlwaysOnBecause(spread),
    };
  }
  return {
    name: l.archetypeSteadyStateName,
    because: l.archetypeSteadyStateBecause(busiestDay),
  };
}

/**
 * Name a single contributor from their two marginal histograms.
 *
 * Only the marginals are available here, so "nine to fiver" is a conjunction of
 * two separate facts (mostly core hours, almost never at the weekend) rather
 * than a true joint measurement. That is a deliberate trade: the exact version
 * costs 168 numbers per person over the wire to sharpen one word.
 *
 * Returns null below the naming floor, or on a payload predating the arrays.
 */
export function contributorArchetype(
  person: StatsChronotype,
  weekendDays: readonly number[],
  labels?: Partial<ArchetypeLabels & StatsTimeLabels> | undefined,
): Archetype | null {
  const hours = person.hour_commits;
  const weekdays = person.weekday_commits;
  if (!hours || hours.length !== 24 || !weekdays || weekdays.length !== 7) return null;

  const total = sum(hours);
  if (total < NAME_MIN_COMMITS) return null;

  const l = statsLabels(labels);
  const weekend = pct(
    weekdays.reduce((a, v, wd) => a + (weekendDays.includes(wd) ? v : 0), 0),
    total,
  );
  const night = shareOfHours(hours, NIGHT_HOURS, total);
  const dawn = shareOfHours(hours, DAWN_HOURS, total);
  const core = shareOfHours(hours, CORE_HOURS, total);
  const spread = hoursToCover80(hours, total);
  const peak = person.peak_hour;

  if (night >= 25 || peak >= 22 || peak <= 4) {
    return {
      name: l.contributorNightOwlName,
      because: l.contributorNightOwlBecause(Math.round(night)),
    };
  }
  if (dawn >= 25 || (peak >= 5 && peak <= 8)) {
    return {
      name: l.contributorDawnPatrolName,
      because: l.contributorDawnPatrolBecause(Math.round(dawn)),
    };
  }
  if (weekend >= 33) {
    return {
      name: l.contributorWeekendWarriorName,
      because: l.contributorWeekendWarriorBecause(Math.round(weekend)),
    };
  }
  if (core >= 70 && weekend < 15) {
    return {
      name: l.contributorNineToFiverName,
      because: l.contributorNineToFiverBecause(Math.round(core)),
    };
  }
  if (spread <= 6) {
    return {
      name: l.contributorClockworkName,
      because: l.contributorClockworkBecause(spread),
    };
  }
  if (peak >= 17 && peak <= 21) {
    return {
      name: l.contributorTheCloserName,
      because: l.contributorTheCloserBecause(l.hourLabel(peak)),
    };
  }
  if (peak >= 12 && peak <= 16) {
    return {
      name: l.contributorAfternoonRegularName,
      because: l.contributorAfternoonRegularBecause(l.hourLabel(peak)),
    };
  }
  return {
    name: l.contributorDaylightName,
    because: l.contributorDaylightBecause(l.hourLabel(peak)),
  };
}
