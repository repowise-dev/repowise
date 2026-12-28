import * as React from "react";
import { formatScore, type HealthBand } from "@repowise-dev/types/health";
import { cn } from "../lib/cn";
import { healthBand100 } from "../health/tokens";

/** The API serves module health on 0 to 100; every surface prints it out of 10. */
export function moduleScore10(score: number): number {
  return score / 10;
}

/* Literal class strings per band so Tailwind's static scanner keeps them. */
const BAND_CHIP: Record<HealthBand, string> = {
  excellent:
    "text-[var(--color-success)] bg-[var(--color-success)]/10 border-[var(--color-success)]/40",
  good: "text-[var(--color-success)] bg-[var(--color-success)]/10 border-[var(--color-success)]/40",
  fair: "text-[var(--color-caution)] bg-[var(--color-caution)]/10 border-[var(--color-caution)]/40",
  needs_work:
    "text-[var(--color-warning)] bg-[var(--color-warning)]/10 border-[var(--color-warning)]/40",
  at_risk: "text-[var(--color-error)] bg-[var(--color-error)]/10 border-[var(--color-error)]/40",
};

/** Colour classes for a 0–100 module health score. */
export function scoreColor(score: number): string {
  return BAND_CHIP[healthBand100(score)];
}

export interface HealthChipProps {
  /** Raw 0–100 health score, printed out of 10. */
  score: number;
  className?: string;
}

/** The module health score on a card. */
export function HealthChip({ score, className }: HealthChipProps) {
  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center rounded-md border px-2 py-1 text-center",
        scoreColor(score),
        className,
      )}
      title="Module health, out of 10"
    >
      <span className="text-lg font-bold leading-none tabular-nums">
        {formatScore(moduleScore10(score))}
      </span>
      <span className="text-[10px] uppercase tracking-wider opacity-70">health</span>
    </div>
  );
}

export interface MetricTileProps {
  label: string;
  value: string | number;
  icon?: React.ReactNode;
}

/** One figure in the card's compact grid. */
export function MetricTile({ label, value, icon }: MetricTileProps) {
  return (
    <div>
      <div className="flex items-center gap-0.5 text-[10px] uppercase tracking-wider text-[var(--color-text-tertiary)]">
        {icon}
        {label}
      </div>
      <div className="font-semibold tabular-nums text-[var(--color-text-primary)]">{value}</div>
    </div>
  );
}
