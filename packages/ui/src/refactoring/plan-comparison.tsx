"use client";

import { PlanBefore } from "./plan-before";
import { PlanDetail } from "./plan-detail";
import type { RefactoringPlan } from "@repowise-dev/types/refactoring";

export interface PlanComparisonProps {
  plan: RefactoringPlan;
  fileHref?: ((path: string, line?: number | null) => string | undefined) | undefined;
}

const LABEL =
  "mb-2 font-mono text-caption uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]";

/** The problem today, then the proposed result, in reading order. */
export function PlanComparison({ plan, fileHref }: PlanComparisonProps) {
  return (
    <div className="space-y-5">
      <div>
        <div className={LABEL}>Today</div>
        <PlanBefore plan={plan} />
      </div>
      <div className="border-t border-[var(--color-border-default)] pt-4">
        <div className={LABEL}>After</div>
        <PlanDetail plan={plan} fileHref={fileHref} hideIntro />
      </div>
    </div>
  );
}
