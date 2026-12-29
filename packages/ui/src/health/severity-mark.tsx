import { SEVERITY_LABEL, type Severity } from "./tokens";

/** Colour for the two severities that ask for attention. Literal class strings so Tailwind's scanner keeps them. */
const LOUD: Partial<Record<Severity, { text: string; dot: string }>> = {
  critical: { text: "text-[var(--color-error)]", dot: "bg-[var(--color-error)]" },
  high: { text: "text-[var(--color-warning)]", dot: "bg-[var(--color-warning)]" },
};

/**
 * A finding's severity in words, never a filled pill. Critical and high carry
 * a dot and a colour; medium and low are plain grey, because most rows are
 * one of them and a mark on every row says nothing.
 *
 * The word stays: colour alone is not the name of a state, and red and amber
 * are the pair colour-blind readers cannot separate. `compact` drops it to a
 * screen-reader label where the dot can stand for it, so not for medium and low.
 */
export function SeverityMark({
  severity,
  compact = false,
  label,
  className,
}: {
  severity: Severity;
  compact?: boolean;
  /** The severity word. English by default. */
  label?: string | undefined;
  className?: string;
}) {
  const loud = LOUD[severity];
  return (
    <span
      className={`inline-flex shrink-0 items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.12em] ${
        loud?.text ?? "text-[var(--color-text-tertiary)]"
      } ${className ?? ""}`}
    >
      {loud ? <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${loud.dot}`} aria-hidden /> : null}
      <span className={compact && loud ? "sr-only" : undefined}>{label ?? SEVERITY_LABEL[severity]}</span>
    </span>
  );
}
