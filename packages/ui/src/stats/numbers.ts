/**
 * Number wording for the Stats page, kept to the precision the data can bear.
 *
 * Whole percentages only, large counts shortened with the exact figure kept
 * for `title`/`aria-label`, and momentum that refuses to put a percentage on
 * a handful of commits.
 */

import type { StatsVelocity } from "@repowise-dev/types/stats";
import { formatNumber } from "../lib/format";
import {
  DEFAULT_STATS_LABELS,
  statsLabels,
  type StatsNumbersLabels,
  type StatsTimeLabels,
} from "./labels";

/** Full below 100k, short above: 13,377 but 504k and 1.26M. */
export function shortCount(n: number): string {
  if (n < 100_000) return formatNumber(Math.round(n));
  if (n < 999_500) return `${Math.round(n / 1_000)}k`;
  return `${Number((n / 1_000_000).toFixed(2))}M`;
}

/** Whole percent of `part` in `total`, 0 for an empty total. */
export function wholePct(part: number, total: number): number {
  return total > 0 ? Math.round((part / total) * 100) : 0;
}

/** Below this on either side, a percentage change is noise, so counts are stated. */
export const MOMENTUM_MIN_COMMITS = 50;

export interface Momentum {
  /** The figure: "+174%", "Steady", or a plain commit count. */
  value: string;
  unit?: string;
  /** The sentence that says what was compared. */
  sub: string;
}

/**
 * The last 90 days against the 90 before.
 *
 * Under `MOMENTUM_MIN_COMMITS` on either side the counts are stated ("16
 * commits, up from 7") rather than turned into "+129%". When the prior window
 * reaches past the indexed sample (`pct_change` null) there is nothing honest
 * to compare against, so only the recent count shows.
 */
export function momentum(
  v: StatsVelocity | null | undefined,
  labels?: Partial<StatsNumbersLabels & Pick<StatsTimeLabels, "commitsUnit">> | undefined,
): Momentum | null {
  if (!v) return null;
  const l = statsLabels(labels);
  const { recent_90d: recent, prior_90d: prior } = v;
  if (v.pct_change == null) {
    return { value: formatNumber(recent), unit: l.commitsUnit(recent), sub: l.momentumRecentOnly };
  }
  if (recent < MOMENTUM_MIN_COMMITS || prior < MOMENTUM_MIN_COMMITS) {
    return {
      value: formatNumber(recent),
      unit: l.commitsUnit(recent),
      sub: countTrend(recent, prior, l),
    };
  }
  const pct = Math.round(((recent - prior) / prior) * 100);
  const sub = l.momentumCompare(recent, prior);
  if (Math.abs(pct) < 10) return { value: l.momentumSteady, sub };
  return { value: `${pct > 0 ? "+" : ""}${pct}%`, sub };
}

function countTrend(recent: number, prior: number, l: StatsNumbersLabels): string {
  if (recent === prior) return l.momentumSame(prior);
  return recent > prior ? l.momentumUp(prior) : l.momentumDown(prior);
}

/** A gap in hours: "Under an hour", whole hours under two days, whole days above. */
export function gapLabel(
  hours: number,
  labels?:
    | Partial<
        Pick<StatsNumbersLabels, "underAnHourValue" | "underAnHourUnit"> &
          Pick<StatsTimeLabels, "hoursUnit" | "daysUnit">
      >
    | undefined,
): { value: string; unit: string } {
  const l = statsLabels(labels);
  if (hours < 1) return { value: l.underAnHourValue, unit: l.underAnHourUnit };
  if (hours < 48) {
    const whole = Math.round(hours);
    return { value: formatNumber(whole), unit: l.hoursUnit(whole) };
  }
  const days = Math.round(hours / 24);
  return { value: formatNumber(days), unit: l.daysUnit(days) };
}

/** An age in days, as days under a year and whole years above. */
export function ageLabel(
  days: number,
  labels?: Partial<Pick<StatsTimeLabels, "daysUnit" | "yearsUnit">> | undefined,
): { value: string; unit: string } {
  const l = statsLabels(labels);
  if (days < 365) return { value: formatNumber(days), unit: l.daysUnit(days) };
  const years = Math.max(1, Math.floor(days / 365.25));
  return { value: formatNumber(years), unit: l.yearsUnit(years) };
}

/** 0 -> "12am", 13 -> "1pm". */
export function hourLabel(
  h: number,
  labels?: Partial<Pick<StatsTimeLabels, "hourLabel">> | undefined,
): string {
  return (labels?.hourLabel ?? DEFAULT_STATS_LABELS.hourLabel)(h);
}
