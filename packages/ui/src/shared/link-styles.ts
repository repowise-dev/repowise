const UNDERLINE =
  "underline decoration-[var(--color-text-tertiary)] decoration-1 underline-offset-[3px] transition-colors hover:decoration-current";

/** A link inside running text: ink with a quiet underline that firms up on hover. Never the accent. */
export const INLINE_LINK = `text-[var(--color-text-primary)] ${UNDERLINE}`;

/** An action standing alone with no arrow or icon ("Show all 4"): the same underline, a step quieter. */
export const ACTION_LINK = `text-[var(--color-text-secondary)] hover:text-[var(--color-text-primary)] ${UNDERLINE}`;
