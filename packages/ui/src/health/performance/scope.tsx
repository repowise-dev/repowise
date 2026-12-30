"use client";

import { useState } from "react";
import type { PerformanceScope } from "@repowise-dev/types/health";

import { Segmented } from "../../shared/segmented";
import type { ExcludedReview } from "./grouping";
import { formatNumber } from "../../lib/format";
import { ACTION_LINK } from "../../shared/link-styles";

/**
 * The one scope control, which carries every scope's count, the causes to
 * investigate beside the headline, and why the default queue left causes out.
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

/**
 * The production causes to investigate before acting, counted apart from the
 * work worth doing now: a measured hotspot no rule names a fix for (Fix
 * first's rule). Nothing when there are none.
 */
export function InvestigateNote({
  scope,
  counts,
  onScope,
}: {
  scope: PerformanceScope;
  counts: ScopeCounts;
  onScope: (scope: PerformanceScope) => void;
}) {
  const count = Math.min(counts.investigate ?? 0, Math.max(0, counts.production - counts.now));
  if (count === 0) return null;
  const text = `${formatNumber(count)} ${scope === "now" ? "more " : ""}to investigate before acting`;
  return (
    <p className="text-sm tabular-nums">
      {scope === "production" ? (
        text
      ) : (
        <button type="button" onClick={() => onScope("production")} className={`${ACTION_LINK} text-left`}>
          {text}
        </button>
      )}
    </p>
  );
}

/** "Why left out?" beside the scope control, with the breakdown it opens. */
export function LeftOut({
  reviews,
  onReview,
}: {
  reviews: ExcludedReview[];
  onReview: (review: ExcludedReview) => void;
}) {
  const [open, setOpen] = useState(false);
  if (reviews.length === 0) return null;
  return (
    <div className="space-y-2">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
        className={`${ACTION_LINK} text-xs`}
      >
        {open ? "Hide why" : "Why left out?"}
      </button>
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
