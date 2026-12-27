"use client";

import { useState } from "react";
import type { PerformanceScope } from "@repowise-dev/types/health";

import { Segmented } from "../../shared/segmented";
import type { ExcludedReview } from "./grouping";
import { formatNumber } from "../../lib/format";
import { ACTION_LINK } from "../../shared/link-styles";

/**
 * The one scope control and the sentence that accounts for what the scope
 * leaves out. Every figure on the page is counted inside the selected scope;
 * the sentence is where the rest of the repository is named, each part a
 * link to the scope that lists it.
 */

/** `investigate`: the production causes stored `investigate` that Fix first
 *  lists (measured hotspots with no next step); never part of `now`. */
export type ScopeCounts = Record<PerformanceScope, number> & { investigate?: number };

const SCOPE_LABEL: Record<PerformanceScope, string> = {
  now: "Worth doing now",
  production: "All production",
  all: "Everything",
};

const SCOPE_HINT: Record<PerformanceScope, string> = {
  now: "Production causes with a fix to make, whose cost is shown to grow with the data.",
  production: "Every production cause, including expected repetition and ones without a fix yet.",
  all: "Every cause, in tests, tooling and unclassified code too.",
};

export function ScopeControl({
  value,
  counts,
  onChange,
}: {
  value: PerformanceScope;
  counts: ScopeCounts;
  onChange: (scope: PerformanceScope) => void;
}) {
  return (
    <Segmented
      label="Scope"
      value={value}
      onChange={onChange}
      options={(["now", "production", "all"] as const).map((scope) => ({
        value: scope,
        label: SCOPE_LABEL[scope],
        count: formatNumber(counts[scope]),
        hint: SCOPE_HINT[scope],
      }))}
    />
  );
}

/** One clause of the accounting sentence; `scope` makes its figure a link. */
export interface ScopeClause {
  count: number;
  text: string;
  scope: PerformanceScope | null;
}

const plural = (n: number, one: string, many: string) => (n === 1 ? one : many);

/**
 * What the selected scope shows and where the rest of the repository is, as
 * clauses. Zero-count clauses are dropped: nothing hidden is not worth a link.
 */
export function scopeAccount(scope: PerformanceScope, counts: ScopeCounts): ScopeClause[] {
  const { now, production, all } = counts;
  const investigate = Math.min(counts.investigate ?? 0, Math.max(0, production - now));
  const outside = all - production;
  const waiting = production - now - investigate;
  // Counted as the headline counts them: a measured hotspot no rule names a
  // fix for is to investigate, not worth doing now (Fix first's rule). They
  // are production causes, so their clause opens that scope.
  const nowClauses = (link: PerformanceScope | null, here: boolean): ScopeClause[] => [
    { count: now, text: "worth doing now", scope: link },
    { count: investigate, text: "to investigate before acting", scope: here ? null : "production" },
  ];
  const clauses: ScopeClause[] =
    scope === "now"
      ? [
          ...nowClauses(null, false),
          {
            count: waiting,
            text: `more production ${plural(waiting, "cause is", "causes are")} not ready to act on`,
            scope: "production",
          },
          {
            count: outside,
            text: `${plural(outside, "is", "are")} outside production code`,
            scope: "all",
          },
        ]
      : scope === "production"
        ? [
            { count: production, text: plural(production, "production cause", "production causes"), scope: null },
            ...nowClauses("now", true),
            {
              count: outside,
              text: `more ${plural(outside, "is", "are")} outside production code`,
              scope: "all",
            },
          ]
        : [
            { count: all, text: plural(all, "cause across all code", "causes across all code"), scope: null },
            { count: production, text: "in production", scope: "production" },
            ...nowClauses("now", false),
          ];
  return clauses.filter((clause, index) => index === 0 || clause.count > 0);
}

/**
 * The accounting sentence, with the default queue's left-out breakdown behind
 * a disclosure on it rather than in a second list.
 */
export function ScopeSentence({
  scope,
  counts,
  reviews,
  onScope,
  onReview,
}: {
  scope: PerformanceScope;
  counts: ScopeCounts;
  reviews: ExcludedReview[];
  onScope: (scope: PerformanceScope) => void;
  onReview: (review: ExcludedReview) => void;
}) {
  const [open, setOpen] = useState(false);
  const clauses = scopeAccount(scope, counts);
  return (
    <div className="space-y-2 text-sm text-[var(--color-text-secondary)]">
      {/* Said once, visibly: a second hidden copy for screen readers was read
          (and copied) twice, and a live region around these links would
          re-announce them on every count change. */}
      <p>
        {clauses.map((clause, index) => (
          <span key={clause.text}>
            {index === 0 ? "" : scope === "now" ? ". " : ", "}
            {clause.scope ? (
              <button type="button" onClick={() => onScope(clause.scope!)} className={`${ACTION_LINK} text-left`}>
                <span className="tabular-nums">{formatNumber(clause.count)}</span> {clause.text}
              </button>
            ) : (
              <>
                <span className="tabular-nums">{formatNumber(clause.count)}</span> {clause.text}
              </>
            )}
          </span>
        ))}
        .
        {reviews.length > 0 ? (
          <>
            {" "}
            <button
              type="button"
              aria-expanded={open}
              onClick={() => setOpen((value) => !value)}
              className={`${ACTION_LINK} text-xs`}
            >
              {open ? "Hide why" : "Why left out?"}
            </button>
          </>
        ) : null}
      </p>
      {open ? <LeftOutBreakdown reviews={reviews} onReview={onReview} /> : null}
    </div>
  );
}

/** Why the default queue left each cause out, counts as text, reasons as links. */
function LeftOutBreakdown({
  reviews,
  onReview,
}: {
  reviews: ExcludedReview[];
  onReview: (review: ExcludedReview) => void;
}) {
  return (
    <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-[var(--color-text-tertiary)]">
      {reviews.map((review) => (
        <li key={review.reason}>
          <span className="tabular-nums">{formatNumber(review.count)}</span>{" "}
          <button type="button" onClick={() => onReview(review)} className={ACTION_LINK}>
            {review.label}
          </button>
        </li>
      ))}
    </ul>
  );
}
