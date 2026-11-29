import * as React from "react";
import type { DefectAccuracy } from "@repowise-dev/types/health";
import { formatNumber } from "../lib/format";

export interface VerdictCopy {
  /** Mono label over the score validation. */
  proofLabel: string;
  /** Beside the multiplier: "the 17% baseline". */
  proofBaseline: (pct: number) => string;
  /** "All 20 of the 20 lowest-scoring files needed a bug fix in the last 6 months." */
  proofSentence: (hits: number, k: number, months: number) => string;
  /** Mono label over the ownership posture. */
  ownershipLabel: string;
  /** "7 of 7 components rest on one person." */
  ownershipSentence: (single: number, components: number) => string;
  ownershipLink: string;
}

export const VERDICT_COPY: VerdictCopy = {
  proofLabel: "The score predicts bugs",
  proofBaseline: (pct) => `the ${pct}% baseline`,
  proofSentence: (hits, k, months) =>
    `${hits === k ? "All " : ""}${formatNumber(hits)} of the ${formatNumber(k)} lowest-scoring files needed a bug fix in the last ${months === 1 ? "month" : `${months} months`}.`,
  ownershipLabel: "Ownership",
  ownershipSentence: (single, components) =>
    `${formatNumber(single)} of ${formatNumber(components)} ${components === 1 ? "component rests" : "components rest"} on one person.`,
  ownershipLink: "Who owns what",
};

const LABEL = "font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]";

/** One read in the verdict's right column: a mono label, then its sentence. */
export function VerdictRead({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-1.5">
      <span className={LABEL}>{label}</span>
      <div className="text-[13px] leading-relaxed text-[var(--color-text-secondary)] [text-wrap:pretty]">
        {children}
      </div>
    </div>
  );
}

/**
 * The backtest behind the health score, promoted beside it: how many of the
 * lowest-scoring files went on to need a bug fix, against the base rate.
 */
export function ScoreProof({
  accuracy,
  href,
  LinkComponent,
  copy,
}: {
  accuracy: DefectAccuracy | null | undefined;
  href: string;
  LinkComponent?: React.ElementType | undefined;
  copy?: Partial<VerdictCopy> | undefined;
}) {
  if (!accuracy || accuracy.k <= 0) return null;
  const c = { ...VERDICT_COPY, ...copy };
  const A = LinkComponent ?? "a";
  const months = Math.max(1, Math.round(accuracy.window_days / 30));
  return (
    <A href={href} className="group flex flex-col gap-1.5 no-underline">
      <span className={LABEL}>{c.proofLabel}</span>
      <span className="flex items-baseline gap-2">
        <span className="text-[28px] font-semibold leading-none tracking-tight tabular-nums text-[var(--color-text-primary)] group-hover:text-[var(--color-accent-primary)]">
          {accuracy.lift != null
            ? `${accuracy.lift.toFixed(1)}×`
            : `${formatNumber(accuracy.hits)}/${formatNumber(accuracy.k)}`}
        </span>
        {accuracy.lift != null ? (
          <span className="text-[13px] text-[var(--color-text-secondary)]">
            {c.proofBaseline(Math.round(accuracy.base_rate * 100))}
          </span>
        ) : null}
      </span>
      <span className="text-[13px] leading-relaxed text-[var(--color-text-secondary)] [text-wrap:pretty]">
        {c.proofSentence(accuracy.hits, accuracy.k, months)}
      </span>
    </A>
  );
}

/** The ownership posture: a standing condition, read beside the health figure rather than listed as work. */
export function OwnershipPosture({
  single,
  components,
  href,
  LinkComponent,
  copy,
}: {
  single: number;
  components: number;
  href: string;
  LinkComponent?: React.ElementType | undefined;
  copy?: Partial<VerdictCopy> | undefined;
}) {
  const c = { ...VERDICT_COPY, ...copy };
  const A = LinkComponent ?? "a";
  return (
    <VerdictRead label={c.ownershipLabel}>
      {c.ownershipSentence(single, components)}{" "}
      <A href={href} className="whitespace-nowrap font-medium text-[var(--color-accent-primary)] hover:underline">
        {c.ownershipLink} →
      </A>
    </VerdictRead>
  );
}
