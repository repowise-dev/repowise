import type { StatsChronotype } from "@repowise-dev/types/stats";
import { DEFAULT_WEEKEND_PRESET } from "./weekend";
import { contributorArchetype, NAME_MIN_COMMITS } from "./archetype";
import {
  statsLabels,
  type ArchetypeLabels,
  type ChronotypeListLabels,
  type StatsTimeLabels,
} from "./labels";

const MICRO = "font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]";
const COLS = "grid grid-cols-[minmax(0,1fr)_112px] gap-x-4 sm:grid-cols-[minmax(0,1.2fr)_minmax(96px,1.6fr)_minmax(0,1fr)]";
const AXIS_HOURS = [0, 6, 12, 18, 0] as const;

/** One person's 24 hours as small bars, scaled to their own busiest hour. */
function DayStrip({ hours, ariaLabel }: { hours: number[]; ariaLabel: string }) {
  const max = Math.max(...hours, 1);
  return (
    <div className="flex h-[22px] items-end gap-px" role="img" aria-label={ariaLabel}>
      {hours.map((v, h) => (
        <div
          key={h}
          className="min-h-px flex-1 bg-[var(--color-text-primary)] opacity-50"
          style={{ height: `${Math.round((v / max) * 100)}%` }}
        />
      ))}
    </div>
  );
}

/**
 * When each frequent contributor commits, drawn as their own 24-hour strip,
 * and the habit that earns them a name.
 *
 * Only rendered when the index carries per-commit UTC offsets. In UTC mode the
 * "night owl" award would just go to whoever lives furthest east, so the
 * server withholds the data rather than publish a timezone artifact as a
 * personality trait.
 *
 * Names are earned by threshold and the reason is printed beside the name,
 * not hidden in a tooltip, so it reads on touch too. Under `NAME_MIN_COMMITS`
 * nobody gets one: a habit needs enough commits to be a habit.
 */
export function ChronotypeList({
  people,
  weekendDays = DEFAULT_WEEKEND_PRESET.days,
  labels,
}: {
  people: StatsChronotype[];
  /** Weekday indices (0 = Monday) counted as the weekend. */
  weekendDays?: readonly number[];
  labels?: Partial<ChronotypeListLabels & ArchetypeLabels & StatsTimeLabels> | undefined;
}) {
  if (!people || people.length === 0) return null;
  const l = statsLabels(labels);
  const plain: Record<StatsChronotype["label"], string> = {
    night_owl: l.chronotypePlainNightOwl,
    early_bird: l.chronotypePlainEarlyBird,
    daylight: l.chronotypePlainDaylight,
  };

  return (
    <section aria-label={l.chronotypeAriaLabel} className="flex flex-col gap-4">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h2 className="text-lg font-semibold text-[var(--color-text-primary)]">{l.chronotypeTitle}</h2>
        <span className={MICRO}>{l.chronotypeSubtitle(NAME_MIN_COMMITS)}</span>
      </div>

      <ul className="flex flex-col border-t border-[var(--color-border-default)]">
        {people.map((p) => {
          const earned = contributorArchetype(p, weekendDays, l);
          const hours = p.hour_commits?.length === 24 ? p.hour_commits : null;
          return (
            <li
              key={p.name}
              className={`${COLS} items-center gap-y-1 border-b border-[var(--color-border-default)] py-2.5`}
            >
              <div className="min-w-0">
                <p className="break-words text-[15px] text-[var(--color-text-primary)]">{p.name}</p>
                <p className="text-xs tabular-nums text-[var(--color-text-tertiary)]">
                  {l.chronotypeCommits(p.commits)}
                </p>
              </div>
              <div className="row-span-2 sm:row-span-1">
                {hours && <DayStrip hours={hours} ariaLabel={l.chronotypeStripAriaLabel(p.name)} />}
              </div>
              <p className="text-xs leading-snug text-[var(--color-text-secondary)] sm:text-right">
                <b className="font-medium text-[var(--color-text-primary)] sm:block sm:text-[15px]">
                  {earned?.name ?? plain[p.label] ?? plain.daylight}
                  <span className="sm:hidden">:</span>
                </b>{" "}
                {earned ? earned.because : l.chronotypePeaksAround(l.hourLabel(p.peak_hour))}
              </p>
            </li>
          );
        })}
      </ul>
      <div className={`${COLS} -mt-2`} aria-hidden>
        <span />
        <div className="hidden justify-between font-mono text-[10px] text-[var(--color-text-tertiary)] sm:flex">
          {AXIS_HOURS.map((h, i) => (
            <span key={i}>{l.hourLabel(h)}</span>
          ))}
        </div>
      </div>
    </section>
  );
}
