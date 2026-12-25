/** The small-caps eyebrow and the severity chip workspace rows and panels share. */

import type { ReactNode } from "react";

/** Small-caps eyebrow, the rail's one label idiom. */
export function RailEyebrow({ children }: { children: ReactNode }) {
  return (
    <span className="text-[10px] font-bold uppercase tracking-[0.06em] text-[var(--color-text-tertiary)]">
      {children}
    </span>
  );
}

/**
 * Severity chip. Replaces four hand-rolled copies of the same colour-mix pill.
 * The caller passes the token so the chip stays in whatever colour band its
 * feature owns.
 */
export function RailChip({
  color,
  children,
}: {
  color: string;
  children: ReactNode;
}) {
  return (
    <span
      className="shrink-0 rounded-[var(--radius-sm)] px-1.5 py-px text-[9px] font-bold uppercase"
      style={{
        color,
        border: `1px solid color-mix(in srgb, ${color} 45%, transparent)`,
        background: `color-mix(in srgb, ${color} 16%, transparent)`,
      }}
    >
      {children}
    </span>
  );
}
