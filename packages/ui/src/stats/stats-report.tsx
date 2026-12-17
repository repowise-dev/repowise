import * as React from "react";
import type { StatsHighlights, StatsVelocity } from "@repowise-dev/types/stats";
import { formatBytes, formatDate, formatDateWith, formatNumber } from "../lib/format";
import { repoArchetype } from "./archetype";
import { ArrivalsTimeline } from "./arrivals-timeline";
import { ChronotypeList } from "./chronotype-list";
import { ChurnLedger } from "./churn-ledger";
import { Gauges, type Gauge } from "./gauges";
import { statsLabels, type StatsLabels, type TagWrapper } from "./labels";
import { LanguageSplit } from "./language-split";
import { ageLabel, gapLabel, momentum, shortCount } from "./numbers";
import { OriginBlock } from "./origin-block";
import { PunchCard } from "./punch-card";
import { RecordsList, type RecordLinks } from "./records-list";
import { DEFAULT_WEEKEND_PRESET } from "./weekend";

export interface StatsReportProps extends RecordLinks {
  data: StatsHighlights;
  /** Weekday indices (0 = Monday) the reader counts as the weekend. */
  weekendDays?: readonly number[];
  contributorsHref?: string | undefined;
  labels?: Partial<StatsLabels> | undefined;
}

const MICRO = "font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]";
const H2 = "text-lg font-semibold text-[var(--color-text-primary)]";

/** "Mar 2026", in the viewer's zone; a date-only value stays on its own day. */
function monthYear(iso: string): string {
  return formatDateWith(iso, { month: "short", year: "numeric" });
}

function span(start: string, end: string, l: StatsLabels): string {
  return l.dateRange(formatDate(start), formatDate(end));
}

/** What history the rhythm was drawn from, said beside the chart it qualifies. */
function scopeSentence(data: StatsHighlights, l: StatsLabels): string | undefined {
  const w = data.rhythm.window;
  if (!w?.first_at || !w.last_at) return undefined;
  const range = l.dateRange(monthYear(w.first_at), monthYear(w.last_at));
  return w.complete
    ? l.scopeComplete(range)
    : l.scopePartial(w.commits, data.origin.total_commits, range);
}

/**
 * The one sentence a reader takes away: the repo named by the shape of its
 * work, with the evidence that earned the name right under it. When there is
 * too little history to name a rhythm, the size class leads instead.
 */
function Headline({
  data,
  weekendDays,
  l,
}: {
  data: StatsHighlights;
  weekendDays: readonly number[];
  l: StatsLabels;
}) {
  const name = data.repo.name || l.thisRepo;
  const archetype = repoArchetype(data.rhythm.punch_card?.matrix, weekendDays, l);
  const size = l.sizeClass(data.scale.size_class);
  const asOf = data.origin.last_commit_at;
  const strong: TagWrapper = (chunks) => <strong className="font-semibold">{chunks}</strong>;

  return (
    <header className="flex flex-col gap-3 pb-8">
      {asOf && <span className={MICRO}>{l.asOf(formatDate(asOf))}</span>}
      <p className="max-w-[24ch] text-[clamp(28px,6.5vw,44px)] font-normal leading-[1.1] tracking-[-0.02em] text-[var(--color-text-primary)] [text-wrap:balance]">
        {archetype
          ? l.headlineArchetype(name, archetype.name, strong)
          : l.headlineSize(name, size.name, strong)}
      </p>
      <p className="max-w-[60ch] text-[18px] leading-snug text-[var(--color-text-secondary)] [text-wrap:pretty]">
        {archetype ? archetype.because : size.blurb}
      </p>
      <OriginBlock data={data.origin} labels={l} />
      {data.index_storage_bytes ? (
        <p className="-mt-2 text-xs text-[var(--color-text-tertiary)]">
          {l.indexStorage(formatBytes(data.index_storage_bytes))}
        </p>
      ) : null}
    </header>
  );
}

/** The two "per 100" readouts: test lines against source, and lines taken back. */
function ratioGauges({ scale, churn }: StatsHighlights, l: StatsLabels): Gauge[] {
  const tests = scale.test_nloc ?? 0;
  const source = scale.total_nloc - tests;
  const out: Gauge[] = [];
  if (tests > 0 && source > 0) {
    out.push({
      label: l.gaugeTests,
      value: String(Math.round((tests / source) * 100)),
      unit: l.perHundredUnit,
      sub: l.gaugeTestsSub,
    });
  }
  if (churn && churn.lines_added > 0) {
    out.push({
      label: l.gaugeTakenBack,
      value: String(Math.round(churn.deleted_per_hundred)),
      unit: l.perHundredUnit,
      sub: l.gaugeTakenBackSub,
    });
  }
  return out;
}

function leadGauges(
  data: StatsHighlights,
  contributorsHref: string | undefined,
  l: StatsLabels,
): Gauge[] {
  const { scale, origin, rhythm } = data;
  const w = rhythm.window;
  const nloc = shortCount(scale.total_nloc);
  const exact = formatNumber(scale.total_nloc);
  const out: Gauge[] = [
    {
      label: l.gaugeLinesOfCode,
      value: nloc,
      exact: nloc === exact ? undefined : exact,
      sub: l.sizeClass(scale.size_class).name,
    },
  ];
  if (origin.age_days != null) {
    const since = origin.first_commit_at ? l.sinceDate(monthYear(origin.first_commit_at)) : undefined;
    out.push({ label: l.gaugeAge, ...ageLabel(origin.age_days, l), sub: since });
  }
  out.push(
    {
      label: l.gaugePeople,
      value: formatNumber(origin.contributor_count),
      sub: l.gaugePeopleSub,
      href: contributorsHref,
    },
    {
      label: l.gaugeActiveDays,
      value: formatNumber(rhythm.active_days),
      sub: w && !w.complete ? l.gaugeActiveDaysPartial(w.commits) : l.gaugeActiveDaysAll,
    },
    ...ratioGauges(data, l),
  );
  return out;
}

const markInk = "bg-[var(--color-text-primary)]";

function streakGauge({ longest_streak: s }: StatsHighlights["rhythm"], l: StatsLabels): Gauge | null {
  if (!s) return null;
  const ticks = Array.from({ length: Math.min(s.days, 60) }, (_, i) => (
    <span key={i} className={`max-w-[3px] flex-1 ${markInk} opacity-50`} />
  ));
  return {
    label: l.gaugeLongestStreak,
    value: formatNumber(s.days),
    unit: l.daysUnit(s.days),
    mark: <div className="flex h-3 gap-px overflow-hidden">{ticks}</div>,
    sub: span(s.start, s.end, l),
  };
}

function silenceGauge({ longest_silence: s }: StatsHighlights["rhythm"], l: StatsLabels): Gauge | null {
  if (!s) return null;
  return {
    label: l.gaugeLongestSilence,
    ...gapLabel(s.hours, l),
    mark: (
      <div className="relative h-3 border-x border-[var(--color-text-tertiary)]">
        <span className="absolute inset-x-0 top-1/2 border-t border-dashed border-[var(--color-text-tertiary)]" />
      </div>
    ),
    sub: span(s.start, s.end, l),
  };
}

function busiestDayGauge(
  { busiest_day: day, busiest_month: month }: StatsHighlights["rhythm"],
  l: StatsLabels,
): Gauge | null {
  if (!day) return null;
  const date = formatDate(day.date);
  return {
    label: l.gaugeBusiestDay,
    value: formatNumber(day.commits),
    unit: l.commitsUnit(day.commits),
    sub: month ? l.busiestDayWithMonth(date, monthYear(`${month.month}-01`), month.total) : date,
  };
}

function halfLifeGauge({ code_half_life_days: d }: StatsHighlights["rhythm"], l: StatsLabels): Gauge | null {
  if (d == null) return null;
  return {
    label: l.gaugeCodeHalfLife,
    value: formatNumber(d),
    unit: l.daysUnit(d),
    mark: (
      <div className="flex h-1.5">
        <span className={`flex-1 ${markInk} opacity-35`} />
        <span className={`flex-1 ${markInk} opacity-10`} />
      </div>
    ),
    sub: l.gaugeCodeHalfLifeSub,
  };
}

/** The 90 days before against the last 90, drawn only when the comparison holds. */
function PaceBars({
  v,
  beforeLabel,
  last90Label,
}: {
  v: StatsVelocity;
  beforeLabel: string;
  last90Label: string;
}) {
  const peak = Math.max(v.recent_90d, v.prior_90d, 1);
  const bars: Array<[string, string, number, string]> = [
    ["before", beforeLabel, v.prior_90d, "opacity-35"],
    ["last90", last90Label, v.recent_90d, "opacity-80"],
  ];
  return (
    <div className="grid gap-1 font-mono text-[10px] text-[var(--color-text-tertiary)]">
      {bars.map(([key, label, n, op]) => (
        <div key={key} className="grid grid-cols-[42px_minmax(0,1fr)] items-center gap-1.5">
          {label}
          <span className={`h-1.5 ${markInk} ${op}`} style={{ width: `${Math.round((n / peak) * 100)}%` }} />
        </div>
      ))}
    </div>
  );
}

function paceGauge({ velocity: v }: StatsHighlights["rhythm"], l: StatsLabels): Gauge | null {
  const m = momentum(v, l);
  if (!v || !m) return null;
  return {
    label: l.gaugeLast90Days,
    value: m.value,
    unit: m.unit,
    mark:
      v.pct_change != null ? (
        <PaceBars v={v} beforeLabel={l.paceBefore} last90Label={l.paceLast90} />
      ) : undefined,
    sub: m.sub,
  };
}

function tempoGauges(data: StatsHighlights, l: StatsLabels): Gauge[] {
  return [streakGauge, silenceGauge, busiestDayGauge, halfLifeGauge, paceGauge]
    .map((g) => g(data.rhythm, l))
    .filter((g): g is Gauge => g !== null);
}

/**
 * The Stats page as an instrument panel: one headline sentence, a ribbon of
 * readouts, then a hairline grid of the rhythm, tempo, records, ledger and
 * people. Ownership figures (truck factor, single-owner files, silos) are left
 * to Contributors, and file, symbol and commit totals to Overview and Commits.
 *
 * Shared by every host; the host supplies the weekend preference and whatever
 * routes it has.
 */
export function StatsReport({
  data,
  weekendDays = DEFAULT_WEEKEND_PRESET.days,
  contributorsHref,
  labels,
  ...links
}: StatsReportProps) {
  const l = statsLabels(labels);
  const { churn, rhythm, people, records } = data;
  const sample = rhythm.window;
  const partial = sample != null && !sample.complete;
  const tempo = tempoGauges(data, l);
  const languages = data.scale.languages ?? [];
  const block = "border-b border-[var(--color-border-default)] py-7";

  return (
    <div className="flex min-w-0 flex-col">
      <Headline data={data} weekendDays={weekendDays} l={l} />
      <Gauges
        gauges={leadGauges(data, contributorsHref, l)}
        LinkComponent={links.LinkComponent}
        className="border-y border-t-[var(--color-text-primary)] border-b-[var(--color-border-default)]"
      />

      <div className={block}>
        <PunchCard
          data={rhythm.punch_card}
          weekendDays={weekendDays}
          scope={scopeSentence(data, l)}
          partialCommits={partial ? sample.commits : undefined}
          labels={l}
        />
      </div>

      {tempo.length > 0 && (
        <section aria-label={l.tempoTitle} className={`${block} flex flex-col gap-2`}>
          <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
            <h2 className={H2}>{l.tempoTitle}</h2>
            {partial && <span className={MICRO}>{l.latestCommits(sample.commits)}</span>}
          </div>
          <Gauges gauges={tempo} />
        </section>
      )}

      <div className={`${block} grid grid-cols-1 gap-y-8 lg:grid-cols-12`}>
        <div className="min-w-0 lg:col-span-7 lg:pr-6">
          <RecordsList
            records={records}
            commitScope={partial ? l.latestCount(sample.commits) : undefined}
            labels={l}
            {...links}
          />
        </div>
        <aside className="flex min-w-0 flex-col gap-8 border-t border-[var(--color-border-default)] pt-8 lg:col-span-5 lg:border-l lg:border-t-0 lg:pl-6 lg:pt-0">
          {churn && <ChurnLedger data={churn} labels={l} />}
          {languages.length > 0 && <LanguageSplit languages={languages} labels={l} />}
          <ArrivalsTimeline
            arrivals={people.arrivals}
            partialSince={partial ? sample.first_at : null}
            labels={l}
          />
        </aside>
      </div>

      {people.chronotypes.length > 0 ? (
        <div className="py-7">
          <ChronotypeList people={people.chronotypes} weekendDays={weekendDays} labels={l} />
        </div>
      ) : (
        rhythm.punch_card.timezone_mode === "utc" && (
          <p className="py-7 text-xs text-[var(--color-text-secondary)]">{l.chronotypesUnavailable}</p>
        )
      )}
    </div>
  );
}
