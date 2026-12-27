import * as React from "react";
import { formatScore } from "@repowise-dev/types/health";
import type { PeriodHealthSummaryResponse, WinsResponse } from "@repowise-dev/types/history";
import type { OverviewSummaryResponse } from "@repowise-dev/types/overview";
import { readPeriodHealth } from "../commits/period-health";
import { formatDateWith, formatNumber } from "../lib/format";

/** The window the line covers, in days. */
export const WEEK_DAYS = 7;
const DAY_MS = 86_400_000;

/** A score now and how far it moved over the window; `delta` null when it moved less than rounding. */
export interface ScoreMove {
  now: number;
  delta: number | null;
}

export interface WeekChange {
  /** The window's last day: the clock `weekChange` was given. */
  until: Date;
  /** The health trend has no point a full window back yet. */
  firstWeek: boolean;
  health: ScoreMove | null;
  hotspots: ScoreMove | null;
  /** Findings the window's commits resolved or improved, and added or
   *  worsened (the Commits page's counts); null where the host has no summary
   *  or most of the window is not analysed yet, when the counts would mislead. */
  findings: { better: number; worse: number } | null;
  /** The window's biggest single cleanup, as the Commits page names it. */
  win: { sha: string; subject: string; resolved: number } | null;
  /** The health scoring changed inside the window (the trend's analyzer
   *  version differs at its two ends), so the score moves are not shown as
   *  moves: `health` and `hotspots` then carry the score with a null delta. */
  scoringChanged: boolean;
}

/** The start of the window: today's UTC midnight less the window, as the Commits page's "week" counts it. */
export function weekStart(now: Date): number {
  return Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate()) - WEEK_DAYS * DAY_MS;
}

function move(now: number | null | undefined, before: number | null | undefined): ScoreMove | null {
  if (now == null || before == null) return null;
  // Below 0.05 both figures render the same at one decimal: rounding, not news.
  return { now, delta: Math.abs(now - before) < 0.05 ? null : Math.round((now - before) * 10) / 10 };
}

/**
 * Whether the health scoring changed since a point scored by `beforeVersion`.
 * The scores compared are the live headline and that point: the headline's
 * own version when the server says it, else the newest point's. Unknown on
 * either side reads as unchanged.
 *
 * Ceiling: a scoring change that did not bump the analyzer version (which
 * files count as hotspots, say) still reads as a move.
 */
function scoringChangedSince(summary: OverviewSummaryResponse, beforeVersion: number | null | undefined): boolean {
  if (beforeVersion == null) return false;
  const newest = summary.health.history
    .filter((p) => p.taken_at != null)
    .sort((a, b) => Date.parse(a.taken_at ?? "") - Date.parse(b.taken_at ?? ""))
    .at(-1);
  const current = summary.health.analyzer_version ?? newest?.analyzer_version;
  return current != null && beforeVersion !== current;
}

/**
 * What moved over the last seven days.
 *
 * Health and hotspot health compare the live score with the stored daily
 * trend's last point at or before the window's start (`health.history`, one
 * point per day). That trend keeps a bounded number of days, so a repository
 * indexed less often than weekly compares with its last index before the
 * window, however old. Findings come from the per-commit health deltas the
 * index stores (`period`, the Commits page's summary for the same window),
 * and the named win from the same window's wins (`wins`).
 */
export function weekChange(
  summary: OverviewSummaryResponse,
  period: PeriodHealthSummaryResponse | null | undefined,
  wins: WinsResponse | null | undefined,
  now: Date,
): WeekChange {
  const start = weekStart(now);
  const before = summary.health.history
    .filter((p) => p.taken_at != null && Date.parse(p.taken_at) <= start)
    .sort((a, b) => Date.parse(a.taken_at ?? "") - Date.parse(b.taken_at ?? ""))
    .at(-1);
  const read = period ? readPeriodHealth(period) : null;
  const top = wins?.findings_resolved.top_commits?.[0];
  const scoringChanged = scoringChangedSince(summary, before?.analyzer_version);
  const scoreOnly = (now: number | null | undefined): ScoreMove | null => (now == null ? null : { now, delta: null });
  return {
    until: now,
    firstWeek: before == null,
    scoringChanged,
    health: before
      ? scoringChanged
        ? scoreOnly(summary.health.average_health)
        : move(summary.health.average_health, before.average_health)
      : null,
    hotspots:
      before && summary.stats.hotspot_count > 0
        ? scoringChanged
          ? scoreOnly(summary.health.hotspot_health)
          : move(summary.health.hotspot_health, before.hotspot_health)
        : null,
    findings:
      read && read.tone !== "catchingUp" && read.analysed > 0
        ? { better: read.findingsBetter, worse: read.findingsWorse }
        : null,
    win: top && top.resolved > 0 ? { sha: top.sha, subject: top.subject, resolved: top.resolved } : null,
  };
}

/** Whether anything in the window moved: a score, a finding, or a cleanup. */
export function weekMoved(change: WeekChange): boolean {
  return (
    change.health?.delta != null ||
    change.hotspots?.delta != null ||
    (change.findings != null && change.findings.better + change.findings.worse > 0) ||
    change.win != null
  );
}

export interface WeekChangeCopy {
  label: string;
  /** The label when the window ended before today: "7 days to Oct 24". */
  labelTo: (day: string) => string;
  /** `delta` is signed ("+0.2", "−0.1"), or null when the score held. */
  health: (score: string, delta: string | null) => string;
  hotspots: (score: string, delta: string | null) => string;
  /** The score alone, when the scoring changed inside the window. */
  healthScore: (score: string) => string;
  hotspotsScore: (score: string) => string;
  /** Resolved or improved first, then added or worsened. */
  findings: (better: number, worse: number) => string;
  /** The biggest single cleanup, as the Commits page words it. */
  win: (subject: string, resolved: number) => string;
  /** The scoring changed inside the window, so no move is shown. */
  scoringChanged: string;
  /** Nothing moved in the window. */
  nothing: string;
  /** No trend point a week back and nothing else to report. */
  firstWeek: string;
  /** `nothing` and `firstWeek` for a window that ended before today. */
  nothingThen: string;
  firstThen: string;
}

export const WEEK_CHANGE_COPY: WeekChangeCopy = {
  label: "Last 7 days",
  labelTo: (day) => `7 days to ${day}`,
  health: (score, delta) => `Health ${score} ${delta ? `(${delta})` : "(no change)"}`,
  hotspots: (score, delta) => `hotspots ${score} ${delta ? `(${delta})` : "(no change)"}`,
  healthScore: (score) => `Health ${score}`,
  hotspotsScore: (score) => `hotspots ${score}`,
  findings: (better, worse) =>
    `${formatNumber(better)} ${better === 1 ? "finding" : "findings"} resolved or improved, ${formatNumber(worse)} added or worsened`,
  win: (subject, resolved) =>
    `Biggest single cleanup: ${subject}, ${formatNumber(resolved)} ${resolved === 1 ? "finding" : "findings"} resolved.`,
  scoringChanged: "scoring changed this week",
  nothing: "Nothing changed this week.",
  firstWeek: "First week: changes show from next week.",
  nothingThen: "Nothing changed that week.",
  firstThen: "Nothing earlier to compare with.",
};

/**
 * The window's day when it ended before *today*: a host that anchors the
 * window to an index time (a snapshot opened weeks later) must not call that
 * week the last seven days. Null when it ends today, or the host gave no
 * wall clock (its window then runs to now).
 */
export function weekEndedBefore(until: Date, today: Date | null | undefined): string | null {
  // The epoch is `newestSnapshot`'s "no snapshot": no window to name.
  if (today == null || until.getTime() <= 0) return null;
  const day = (d: Date) => Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate());
  if (day(until) >= day(today)) return null;
  return formatDateWith(until, { month: "short", day: "numeric", timeZone: "UTC" });
}

/** "+0.2" or "−0.1", with a true minus sign. */
export function signed(delta: number): string {
  return `${delta > 0 ? "+" : "−"}${Math.abs(delta).toFixed(1)}`;
}

/**
 * The one line under the snapshot: the health move, findings resolved before
 * findings added, the hotspot move, and the week's biggest cleanup by name.
 * Wins and declines share one size and one colour; up and down are signs.
 */
export function WeekChangeLine({
  change,
  winHref,
  LinkComponent,
  copy,
  today,
}: {
  change: WeekChange;
  /** The wall clock, when the window is anchored to something older (an index time). */
  today?: Date | undefined;
  /** Where the named cleanup links: its commit. Omitted, it is plain text. */
  winHref?: ((sha: string) => string) | undefined;
  LinkComponent?: React.ElementType | undefined;
  copy?: Partial<WeekChangeCopy> | undefined;
}) {
  const c = { ...WEEK_CHANGE_COPY, ...copy };
  const A = LinkComponent ?? "a";
  const score = (m: ScoreMove) => [formatScore(m.now), m.delta == null ? null : signed(m.delta)] as const;
  const parts: string[] = [];
  // Across a scoring change the scores are shown alone: neither a move nor "no change".
  const health = (m: ScoreMove) => (change.scoringChanged ? c.healthScore(formatScore(m.now)) : c.health(...score(m)));
  const hotspots = (m: ScoreMove) => (change.scoringChanged ? c.hotspotsScore(formatScore(m.now)) : c.hotspots(...score(m)));
  if (change.health) parts.push(health(change.health));
  if (change.findings) parts.push(c.findings(change.findings.better, change.findings.worse));
  if (change.hotspots) parts.push(hotspots(change.hotspots));
  if (change.scoringChanged && parts.length) parts.push(c.scoringChanged);
  const { win } = change;
  const ended = weekEndedBefore(change.until, today);
  const quiet = weekMoved(change) || change.scoringChanged
    ? null
    : change.firstWeek
      ? ended ? c.firstThen : c.firstWeek
      : ended ? c.nothingThen : c.nothing;

  return (
    <p className="m-0 flex flex-wrap items-baseline gap-x-2 gap-y-1 text-xs leading-relaxed text-[var(--color-text-secondary)]">
      <span className="font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]">
        {ended ? c.labelTo(ended) : c.label}
      </span>
      {quiet ? (
        <span>{quiet}</span>
      ) : (
        <span className="min-w-0 tabular-nums [overflow-wrap:anywhere] [text-wrap:pretty]">
          {parts.join(" · ")}
          {win ? (
            <>
              {parts.length ? " · " : null}
              {winHref ? (
                <A href={winHref(win.sha)} className="hover:text-[var(--color-text-primary)] hover:underline">
                  {c.win(win.subject, win.resolved)}
                </A>
              ) : (
                c.win(win.subject, win.resolved)
              )}
            </>
          ) : null}
        </span>
      )}
    </p>
  );
}
