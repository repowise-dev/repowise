import { GOOD_MIN, formatScore } from "@repowise-dev/types/health";

import { healthMark } from "../health/tokens";
import { cn } from "../lib/cn";

/** A 0-10 health score and its bar. Neutral while the score is good; its band's colour below that. */
export function HealthBar({ score, className }: { score: number; className?: string }) {
  const low = score < GOOD_MIN;
  return (
    <span className={cn("flex items-center gap-2.5", className)}>
      <span className="w-7 shrink-0 text-[15px] font-semibold tabular-nums text-[var(--color-text-primary)]">
        {formatScore(score)}
      </span>
      <span aria-hidden className="h-[5px] min-w-8 flex-1 overflow-hidden rounded-full bg-[var(--color-border-default)]">
        <span
          className="block h-full rounded-full"
          style={{
            width: `${Math.max(0, Math.min(10, score)) * 10}%`,
            background: low ? healthMark(score).color : "var(--color-text-secondary)",
          }}
        />
      </span>
    </span>
  );
}
