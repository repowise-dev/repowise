import { Sparkles } from "lucide-react";

import { cn } from "../lib/cn";

/**
 * The drift page's one AI action, as plain model-coloured text: the same
 * treatment as the wiki page's "Write this page with AI".
 */
export function FixWithAi({
  label,
  ariaLabel,
  onClick,
  className,
}: {
  label: string;
  /** Names the row where the visible label repeats down a list. */
  ariaLabel?: string | undefined;
  onClick: () => void;
  className?: string | undefined;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={ariaLabel}
      className={cn(
        "inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded text-xs font-medium text-[var(--color-model)] transition-colors hover:text-[var(--color-model-hover)] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-model)]",
        className,
      )}
    >
      <Sparkles aria-hidden className="h-3 w-3" />
      {label}
    </button>
  );
}
