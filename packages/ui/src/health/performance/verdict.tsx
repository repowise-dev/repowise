"use client";

import type { ReactNode } from "react";
import type { PerformanceScope } from "@repowise-dev/types/health";

import { PageLede } from "../../shared/page-lede";
import { formatNumber } from "../../lib/format";

/**
 * The lede: the count in the selected scope, named for that scope. The other
 * scopes' counts stand on the scope control; the method notes and the commit
 * live behind the label's info tip.
 */

export interface Verdict {
  value: number;
  unit: string;
}

const plural = (n: number, one: string, many: string) => (n === 1 ? one : many);

const UNIT: Record<PerformanceScope, [string, string]> = {
  now: ["change worth making now", "changes worth making now"],
  production: ["production cause", "production causes"],
  all: ["cause across all code", "causes across all code"],
};

/**
 * The figure is the scope's total under its filters, the same number the
 * actionability bar sums to.
 */
export function verdictOf(scope: PerformanceScope, total: number): Verdict {
  const [one, many] = UNIT[scope];
  return {
    value: total,
    unit: plural(total, one, many),
  };
}

export function PerformanceVerdict({
  verdict,
  analyzedCommit,
  children,
}: {
  verdict: Verdict;
  analyzedCommit: string | null | undefined;
  /** What stands beside the count, under it. */
  children: ReactNode;
}) {
  return (
    <PageLede
      label="Performance"
      labelHint={`Static, high-precision signals read from the code's shape, not measured latency. Repeated call paths fold into one cause, one place to edit, so a row answers what to change once and every observation stays readable as evidence. Evidence confidence, actionability and fix safety are separate judgements.${analyzedCommit ? ` Analysed at ${analyzedCommit.slice(0, 7)}.` : ""}`}
      value={formatNumber(verdict.value)}
      unit={verdict.unit}
    >
      {children}
    </PageLede>
  );
}
