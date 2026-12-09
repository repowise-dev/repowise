"use client";

/**
 * A file's health before and after a change: two figures with an arrow, a
 * 0-10 track with a ghost tick at the old score and a solid one at the new,
 * and the band word with what moved. The words always say it, so the state
 * never rests on the colour or the ticks.
 *
 * `HealthChange` is one file's mark, for a table cell; `HealthChangeStrip`
 * is the list of a change's files under one heading. Both read their words
 * from `readHealthChange`, so a cell and a strip never disagree.
 */

import type * as React from "react";
import { FilePath } from "../shared/file-path";
import { healthMark, type HealthMark } from "./tokens";

export type HealthChangeKind = "held" | "fell" | "rose" | "new" | "unscored";

export interface HealthChangeRead {
  kind: HealthChangeKind;
  before: HealthMark | null;
  after: HealthMark | null;
  /** After minus before, on the one-decimal figures shown; null without both. */
  delta: number | null;
  /** The band word, then what moved: "Fair · down 0.3", "Good · new file". */
  words: string;
  /** The whole reading in one sentence, for assistive tech. */
  label: string;
  /** A drop of 0.1 or more: the after figure and the words take warning ink. */
  warn: boolean;
}

/** A drop this large or larger is news; anything smaller rounds away on screen. */
const WARN_DROP = 0.1;

/**
 * How one file's health moved. Compared on the one-decimal figures the page
 * prints, so a change too small to show reads as held, never as "down 0.0".
 */
export function readHealthChange(
  before: number | null | undefined,
  after: number | null | undefined,
  opts: { isTest?: boolean | undefined } = {},
): HealthChangeRead {
  const b = before == null ? null : healthMark(before);
  const a = after == null ? null : healthMark(after);
  const test = opts.isTest ? "test file" : null;
  if (!a) {
    const words = ["not scored", test].filter(Boolean).join(" · ");
    return {
      kind: "unscored",
      before: b,
      after: null,
      delta: null,
      words,
      label: b ? `Health ${b.value} before, not scored after` : "Health not scored",
      warn: false,
    };
  }
  if (!b) {
    return {
      kind: "new",
      before: null,
      after: a,
      delta: null,
      words: [a.label, "new file", test].filter(Boolean).join(" · "),
      label: `New file, health ${a.value} of 10, ${a.label}`,
      warn: false,
    };
  }
  const delta = Number((Number(a.value) - Number(b.value)).toFixed(1));
  const kind: HealthChangeKind = delta === 0 ? "held" : delta < 0 ? "fell" : "rose";
  const moved = kind === "held" ? "held" : `${kind === "fell" ? "down" : "up"} ${Math.abs(delta).toFixed(1)}`;
  // A test file that held says only that it is a test file; one that moved says both.
  const change = test && kind === "held" ? null : moved;
  return {
    kind,
    before: b,
    after: a,
    delta,
    words: [a.label, change, test].filter(Boolean).join(" · "),
    label: `Health ${b.value} before, ${a.value} after, ${moved}, ${a.label}`,
    warn: delta <= -WARN_DROP,
  };
}

const pct = (m: HealthMark) => `${Math.max(0, Math.min(100, Number(m.value) * 10))}%`;

/** The 0-10 track: filled to the after score in its band colour, a ghost tick at before when it moved. */
function ChangeTrack({ read }: { read: HealthChangeRead }) {
  const { before, after } = read;
  return (
    <div className="relative h-6 min-w-0" aria-hidden>
      <div className="absolute inset-x-0 top-2.5 h-1 rounded-sm bg-[var(--color-bg-inset)]" />
      {after && (
        <div
          className="absolute left-0 top-2.5 h-1 rounded-sm opacity-35"
          style={{ width: pct(after), background: after.color }}
        />
      )}
      {before && read.kind !== "held" && (
        <div
          className="absolute top-0.5 h-5 w-0.5 -translate-x-1/2 bg-[var(--color-text-tertiary)] opacity-60"
          style={{ left: pct(before) }}
        />
      )}
      {after && (
        <div className="absolute top-0.5 h-5 w-0.5 -translate-x-1/2" style={{ left: pct(after), background: after.color }} />
      )}
    </div>
  );
}

/** The two figures with an arrow, and the words under them. */
function ChangeFigures({ read }: { read: HealthChangeRead }) {
  const { before, after, warn } = read;
  const beforeInk = warn ? "var(--color-text-primary)" : (after?.color ?? before?.color);
  const afterInk = warn ? "var(--color-warning)" : after?.color;
  return (
    <div className="flex min-w-0 flex-col items-end text-right">
      <span className="whitespace-nowrap font-mono text-[15px] tabular-nums" aria-hidden>
        <span style={{ color: beforeInk }}>{before ? before.value : "—"}</span>
        <span className="text-[var(--color-text-tertiary)]"> → </span>
        <span style={{ color: afterInk }}>{after ? after.value : "—"}</span>
      </span>
      <span className="sr-only">{read.label}</span>
      <span
        className={`text-xs ${warn ? "font-medium text-[var(--color-warning)]" : "text-[var(--color-text-secondary)]"}`}
        aria-hidden
      >
        {read.words}
      </span>
    </div>
  );
}

export interface HealthChangeProps {
  /** Score before the change, 0-10; null for a file the change added. */
  before: number | null | undefined;
  /** Score after the change, 0-10; null when it was not scored. */
  after: number | null | undefined;
  /** A test file: said in the words, so a reader does not weigh it like code. */
  isTest?: boolean | undefined;
  className?: string | undefined;
}

/** One file's health before and after, as a track and two figures with the words under them. */
export function HealthChange({ before, after, isTest, className }: HealthChangeProps) {
  const read = readHealthChange(before, after, { isTest });
  return (
    <div className={`grid min-w-0 grid-cols-[minmax(3rem,1fr)_auto] items-center gap-x-4 ${className ?? ""}`}>
      <ChangeTrack read={read} />
      <ChangeFigures read={read} />
    </div>
  );
}

export interface HealthChangeRow {
  path: string;
  before: number | null | undefined;
  after: number | null | undefined;
  isTest?: boolean | undefined;
  /** Where the path links; plain text when omitted. */
  href?: string | undefined;
}

export interface HealthChangeStripProps {
  rows: HealthChangeRow[];
  /** The heading over the rows. */
  title?: string;
  /** Router link for `href` rows; defaults to a plain anchor. */
  LinkComponent?: React.ElementType | undefined;
}

/**
 * A change's files with their health before and after, one row each: the
 * path, the track, the figures and the words. Three columns from `sm` up; on
 * a phone the path takes its own line over the track and figures. Renders
 * nothing without rows.
 */
export function HealthChangeStrip({ rows, title = "Health of changed files", LinkComponent }: HealthChangeStripProps) {
  if (rows.length === 0) return null;
  const A = LinkComponent ?? "a";
  return (
    <div className="min-w-0">
      <div className="flex items-baseline justify-between gap-3 border-b border-[var(--color-border-default)] pb-2">
        <span className="font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]">{title}</span>
        <span className="font-mono text-[10px] text-[var(--color-text-tertiary)]" aria-hidden>
          before → after
        </span>
      </div>
      <ul aria-label={title}>
        {rows.map((row) => {
          const read = readHealthChange(row.before, row.after, { isTest: row.isTest });
          const path = (
            <FilePath path={row.path} accent={Boolean(row.href)} {...(row.isTest ? { className: "text-[var(--color-text-secondary)]" } : {})} />
          );
          return (
            <li
              key={row.path}
              className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1 border-b border-[var(--color-border-default)] py-3 text-xs last:border-b-0 sm:grid-cols-[minmax(0,1fr)_minmax(5rem,13.75rem)_auto]"
            >
              <span className="col-span-2 min-w-0 font-mono sm:col-span-1">
                {row.href ? (
                  <A href={row.href} className="min-w-0 hover:underline">
                    {path}
                  </A>
                ) : (
                  path
                )}
              </span>
              <ChangeTrack read={read} />
              <ChangeFigures read={read} />
            </li>
          );
        })}
      </ul>
    </div>
  );
}
