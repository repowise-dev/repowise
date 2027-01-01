"use client";

import type { FileSignals } from "@repowise-dev/types/health";
import { formatRelativeTimeOrNull, ordinal } from "../lib/format";
import { usersUnknownText } from "../files/dependents-text";
import { SHORT_HISTORY_DETAIL, SHORT_HISTORY_LABEL } from "./score-split";

export interface FileSignalsPanelProps {
  signals: FileSignals | null | undefined;
  /** Hide the section heading (e.g. when the host supplies its own). */
  hideHeading?: boolean;
  /** The groups to draw, for a host that files them under separate headings.
   *  Default all three. */
  groups?: readonly SignalGroup[];
}

export type SignalGroup = "process" | "people" | "topology";

const ALL_GROUPS: readonly SignalGroup[] = ["process", "people", "topology"];

/**
 * The per-file process / people / topology signals, grouped and captioned.
 * Pure surfacing of data we already compute — no scoring, no recompute. Each
 * value carries a one-line plain-language caption; an absent value reads "no
 * signal" rather than a misleading zero (the contract is null-on-absent, see
 * `FileSignals`). The whole panel is silent when the file has neither git
 * history nor a graph node. Shared by the dashboard drawer and the file-page
 * Health tab so both render identically.
 */
export function FileSignalsPanel({
  signals,
  hideHeading = false,
  groups = ALL_GROUPS,
}: FileSignalsPanelProps) {
  if (!signals || !hasAnySignal(signals, groups)) return null;

  const ownerHandoff =
    signals.recent_owner_name != null &&
    signals.primary_owner_name != null &&
    signals.recent_owner_name !== signals.primary_owner_name;

  return (
    <section className="space-y-2">
      {!hideHeading && (
        <h3 className="font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]">
          Signals
        </h3>
      )}
      <div
        className={`grid gap-3 ${
          groups.length >= 3 ? "sm:grid-cols-3" : groups.length === 2 ? "sm:grid-cols-2" : ""
        }`}
      >
        {groups.includes("process") ? (
        <Group label="Process">
          <Row
            value={priorDefectValue(signals.prior_defect_count)}
            caption={defectCaption(signals)}
            present={signals.prior_defect_count != null}
            badge={magnetBadge(signals)}
          />
          <Row
            value={
              signals.change_entropy_pct == null
                ? null
                : `${ordinal(Math.round(signals.change_entropy_pct))} pct`
            }
            caption="change scatter: how spread out its edits are"
            present={signals.change_entropy_pct != null}
          />
          <Row
            value={velocityValue(signals)}
            caption="commits and line churn in the last 90 days"
            present={signals.commit_count_90d != null}
          />
          <Row
            value={signals.age_days == null ? null : `${formatAge(signals.age_days)} old`}
            caption="first seen in git history"
            present={signals.age_days != null}
          />
          {signals.history === "short" ? (
            <Row value={SHORT_HISTORY_LABEL} caption={SHORT_HISTORY_DETAIL} present />
          ) : null}
        </Group>
        ) : null}

        {groups.includes("people") ? (
        <Group label="People">
          <Row
            value={ownerValue(signals.primary_owner_name, signals.primary_owner_commit_pct)}
            caption="primary owner (all-time)"
            present={signals.primary_owner_name != null}
          />
          <Row
            value={
              signals.recent_owner_name == null
                ? "No commits (90d)"
                : ownerValue(signals.recent_owner_name, signals.recent_owner_commit_pct)
            }
            caption={
              ownerHandoff ? "recent owner (90d), differs from primary" : "recent owner (90d)"
            }
            present={signals.recent_owner_name != null}
            emphasize={ownerHandoff}
          />
        </Group>
        ) : null}

        {groups.includes("topology") ? (
        <Group label="Topology">
          <Row
            value={
              signals.in_degree == null
                ? null
                : inboundText(signals.in_degree, signals.import_unit)
            }
            caption="inbound dependents"
            present={signals.in_degree != null}
          />
          <Row
            value={
              signals.out_degree == null
                ? null
                : `depends on ${signals.out_degree} ${plural(signals.out_degree, "file")}`
            }
            caption="outbound dependencies"
            present={signals.out_degree != null}
          />
        </Group>
        ) : null}
      </div>
    </section>
  );
}

export function hasAnySignal(
  s: FileSignals,
  groups: readonly SignalGroup[] = ALL_GROUPS,
): boolean {
  return (
    (groups.includes("process") &&
      (s.prior_defect_count != null ||
        s.change_entropy_pct != null ||
        s.commit_count_90d != null ||
        s.age_days != null ||
        s.history === "short")) ||
    (groups.includes("people") &&
      (s.primary_owner_name != null || s.recent_owner_name != null)) ||
    (groups.includes("topology") && (s.in_degree != null || s.out_degree != null))
  );
}

function priorDefectValue(n: number | null): string | null {
  if (n == null) return null;
  return n === 0 ? "No bug-fixes" : `${n} bug-fix${n === 1 ? "" : "es"}`;
}

/** The bug-fix caption, with recency folded in when we know it. */
function defectCaption(s: FileSignals): string {
  const base = "bug-fix commits in the last 6 months";
  const last = formatRelativeTimeOrNull(s.last_fix_at, "");
  return last ? `${base}, last ${last}` : base;
}

/**
 * The magnet tag, and only when the caption can carry an age beside it.
 *
 * `bug_magnet` is a claim about *recent* fix pressure, so the contract requires
 * any copy showing it to show `last_fix_at` too: a file fixed four times two
 * years ago must not read like one fixed four times this month. Without a
 * timestamp the badge would say exactly that, so it goes quiet instead. The
 * count beside it is windowed and stands on its own.
 */
function magnetBadge(s: FileSignals): string | undefined {
  if (!s.bug_magnet || !s.prior_defect_count) return undefined;
  return formatRelativeTimeOrNull(s.last_fix_at, "") ? "Bug magnet" : undefined;
}

function velocityValue(s: FileSignals): string | null {
  if (s.commit_count_90d == null) return null;
  const added = s.lines_added_90d ?? 0;
  const deleted = s.lines_deleted_90d ?? 0;
  return `${s.commit_count_90d} ${plural(s.commit_count_90d, "commit")} · +${added} / −${deleted}`;
}

function ownerValue(name: string | null, pct: number | null): string | null {
  if (name == null) return null;
  return pct == null ? name : `${name} (${Math.round(pct * 100)}%)`;
}

function formatAge(days: number): string {
  if (days >= 365) {
    const years = days / 365;
    return `${years.toFixed(years >= 10 ? 0 : 1)}y`;
  }
  if (days >= 30) return `${Math.round(days / 30)}mo`;
  return `${days}d`;
}

function inboundText(count: number, unit: string | null | undefined): string {
  if (unit && count === 0) return usersUnknownText(unit);
  return `${count} ${plural(count, "file")} depend on ${unit ? `its ${unit}` : "this"}`;
}

function plural(n: number, word: string): string {
  return n === 1 ? word : `${word}s`;
}

/**
 * One signal column. A hairline above it rather than a box around it: three
 * bordered cards side by side make the group labels compete with the values
 * they label, and on the 640px drawer they were most of the panel's ink.
 */
function Group({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-2 border-t border-[var(--color-border-default)] pt-2.5">
      <p className="font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]">
        {label}
      </p>
      <div className="space-y-2">{children}</div>
    </div>
  );
}

function Row({
  value,
  caption,
  present,
  emphasize = false,
  badge,
}: {
  value: string | null;
  caption: string;
  present: boolean;
  emphasize?: boolean;
  /** Optional grey word after the value (e.g. "Bug magnet"). */
  badge?: string | undefined;
}) {
  return (
    <div>
      <p
        className={`flex items-center gap-1.5 text-xs font-semibold tabular-nums ${
          present
            ? emphasize
              ? "text-[var(--color-text-primary)] underline decoration-dotted underline-offset-2"
              : "text-[var(--color-text-primary)]"
            : "text-[var(--color-text-tertiary)]"
        }`}
      >
        {present ? value : "No signal"}
        {present && badge != null && (
          <span className="font-normal text-[var(--color-text-secondary)]">{badge}</span>
        )}
      </p>
      <p className="text-[10px] leading-tight text-[var(--color-text-tertiary)]">{caption}</p>
    </div>
  );
}
