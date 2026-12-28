/** The one table header: a quiet mono label over a hairline, with no ground of its own. */
export const TABLE_HEAD =
  "font-mono text-[10px] font-normal uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]";

/** For a head that sticks while rows scroll under it: the page's own plane, so it reads as no ground. */
export const TABLE_HEAD_STICKY = "sticky top-0 z-10 bg-[var(--color-bg-root)]";
