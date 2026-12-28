/** Text and icon styles every piece of the map page shares. Links are ink, not the accent: the map keeps colour for the chosen part. */

export const TEXT_LINK =
  "cursor-pointer rounded-sm text-[var(--color-text-primary)] underline decoration-[var(--color-border-hover)] underline-offset-[3px] hover:decoration-current focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]";
export const MICRO_LABEL = "font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-secondary)]";
export const NOTE = "text-xs leading-relaxed text-[var(--color-text-secondary)] [text-wrap:pretty]";
/** The weight of a kind's icon, wherever it is drawn. */
export const NODE_ICON = { strokeWidth: 1.75 } as const;
