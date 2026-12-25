"use client";

/**
 * One axis, one control: a radiogroup of mutually exclusive options, with
 * roving focus and arrow keys. Shared so every lens switch in the product
 * behaves and reads the same way.
 */

import { useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "../ui/tooltip";

export interface SegmentOption<T extends string> {
  value: T;
  label: string;
  /** Figure after the label, e.g. a finding count. */
  count?: string | undefined;
  /** Set to disable the option; the reason is its tooltip and accessible description. */
  disabledReason?: string | undefined;
  hint?: string | undefined;
}

/**
 * One axis, one control: a radiogroup of mutually exclusive options. A
 * disabled option stays visible with its reason rather than vanishing, so the
 * reader learns the lens exists and why it has nothing to show.
 *
 * The reason floats in a tooltip on hover, focus or tap. It must not take room
 * in the layout: an inline reason line widened the group, which moved the
 * hovered option out from under the pointer, which hid the line again, so the
 * whole section shook while the pointer rested on a disabled option.
 */
export function Segmented<T extends string>({
  label,
  value,
  options,
  onChange,
  variant = "boxed",
}: {
  label: string;
  value: T;
  options: SegmentOption<T>[];
  onChange: (value: T) => void;
  /** `plain` draws words with the chosen one underlined, for a quiet heading row. */
  variant?: "boxed" | "plain";
}) {
  const plain = variant === "plain";
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  // The disabled option whose reason is showing.
  const [reasonFor, setReasonFor] = useState<T | null>(null);
  // The roving tab stop: the active option, or the first enabled one when the
  // active option is disabled, so the group never drops out of the tab order.
  const activeIndex = options.findIndex((o) => o.value === value && !o.disabledReason);
  const tabStop = activeIndex >= 0 ? activeIndex : Math.max(options.findIndex((o) => !o.disabledReason), 0);

  // Arrows walk every option, disabled ones included, so a keyboard reader can
  // reach a disabled lens and hear why; only enabled ones are selected.
  const onKeyDown = (e: ReactKeyboardEvent) => {
    const i = refs.current.findIndex((el) => el === document.activeElement);
    const from = i >= 0 ? i : tabStop;
    let next: number;
    if (e.key === "ArrowRight" || e.key === "ArrowDown") next = (from + 1) % options.length;
    else if (e.key === "ArrowLeft" || e.key === "ArrowUp") next = (from - 1 + options.length) % options.length;
    else return;
    e.preventDefault();
    refs.current[next]?.focus();
    const target = options[next];
    if (target && !target.disabledReason) onChange(target.value);
  };

  return (
    // Own provider: hosts that never mount one (tests, other apps) still work.
    <TooltipProvider delayDuration={150}>
      <div
        role="radiogroup"
        aria-label={label}
        onKeyDown={onKeyDown}
        className={`inline-flex max-w-full flex-wrap self-start ${
          plain ? "gap-x-4" : "rounded-md border border-[var(--color-border-default)] p-0.5"
        }`}
      >
        {options.map((o, i) => {
          const active = o.value === value && !o.disabledReason;
          const reasonId = o.disabledReason ? `seg-reason-${label}-${o.value}`.replace(/\s+/g, "-") : undefined;
          const button = (
            <button
              key={o.value}
              ref={(el) => {
                refs.current[i] = el;
              }}
              type="button"
              role="radio"
              aria-checked={active}
              aria-disabled={o.disabledReason ? true : undefined}
              aria-describedby={reasonId}
              tabIndex={i === tabStop ? 0 : -1}
              title={o.disabledReason ? undefined : o.hint}
              onClick={(e) => {
                if (!o.disabledReason) return onChange(o.value);
                // A tap has no hover, so it shows the reason too. Prevented so
                // the tooltip trigger's own click handler does not close it again.
                e.preventDefault();
                setReasonFor(o.value);
              }}
              className={`inline-flex items-center gap-1.5 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] ${
                plain ? `border-b-2 py-0.5 text-[13px] ${active ? "border-[var(--color-text-primary)]" : "border-transparent"}` : "rounded px-2.5 py-1 text-xs"
              } ${
                active
                  ? `font-semibold text-[var(--color-text-primary)] ${plain ? "" : "bg-[var(--color-bg-elevated)]"}`
                  : o.disabledReason
                    ? "cursor-help font-medium text-[var(--color-text-tertiary)]"
                    : "font-medium text-[var(--color-text-secondary)] hover:text-[var(--color-text-primary)]"
              }`}
            >
              {o.label}
              {o.count !== undefined && (
                <span className="font-mono text-[10px] tabular-nums text-[var(--color-text-tertiary)]">{o.count}</span>
              )}
              {reasonId && (
                <span id={reasonId} className="sr-only">
                  {o.disabledReason}
                </span>
              )}
            </button>
          );
          if (!o.disabledReason) return button;
          return (
            <Tooltip
              key={o.value}
              open={reasonFor === o.value}
              onOpenChange={(open) => setReasonFor(open ? o.value : null)}
            >
              <TooltipTrigger asChild>{button}</TooltipTrigger>
              <TooltipContent side="bottom" collisionPadding={8} className="max-w-[18rem] leading-relaxed">
                {o.disabledReason}
              </TooltipContent>
            </Tooltip>
          );
        })}
      </div>
    </TooltipProvider>
  );
}
