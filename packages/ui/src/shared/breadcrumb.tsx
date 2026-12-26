"use client";

import { useRef, useState } from "react";
import { ChevronRight } from "lucide-react";
import { cn } from "../lib/cn";

export interface BreadcrumbSegment {
  label: string;
  href?: string;
  /** In-page navigation instead of a link, e.g. climbing a zoomable map. */
  onSelect?: () => void;
}

interface BreadcrumbProps {
  segments: BreadcrumbSegment[];
  /** False when the trail stops above the page on screen, so its last step is a link too. */
  endsAtCurrent?: boolean;
  className?: string;
  /** Accessible name of the "…" that stands for the folded middle on a phone. */
  expandLabel?: string;
  LinkComponent?: React.ElementType<{
    href: string;
    className?: string;
    children: React.ReactNode;
  }>;
}

/** Below `sm`, a trail longer than this keeps its first step and its last two and folds the rest. */
const PHONE_STEPS = 4;

const STEP = "min-w-0 [overflow-wrap:anywhere]";
const STEP_LINK = cn(
  STEP,
  "rounded text-left text-[var(--color-text-secondary)] transition-colors hover:text-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]",
);

const Separator = () => (
  <ChevronRight aria-hidden className="h-3.5 w-3.5 shrink-0 text-[var(--color-text-tertiary)]" />
);

export function Breadcrumb({
  segments,
  endsAtCurrent = true,
  className,
  expandLabel = "Show the whole path",
  LinkComponent = "a",
}: BreadcrumbProps) {
  const [expanded, setExpanded] = useState(false);
  const nav = useRef<HTMLElement>(null);
  if (segments.length === 0) return null;

  const Link = LinkComponent;
  const folds = !expanded && segments.length > PHONE_STEPS;
  const lastFolded = segments.length - 3;

  const step = (segment: BreadcrumbSegment, isCurrent: boolean) => {
    if (isCurrent) {
      return (
        <span aria-current="location" className={cn(STEP, "font-medium text-[var(--color-text-primary)]")}>
          {segment.label}
        </span>
      );
    }
    if (segment.onSelect) {
      return (
        <button type="button" onClick={segment.onSelect} className={STEP_LINK}>
          {segment.label}
        </button>
      );
    }
    if (segment.href) {
      return (
        <Link href={segment.href} className={STEP_LINK}>
          {segment.label}
        </Link>
      );
    }
    return <span className={cn(STEP, "text-[var(--color-text-secondary)]")}>{segment.label}</span>;
  };

  return (
    <nav
      ref={nav}
      tabIndex={-1}
      aria-label="Breadcrumb"
      className={cn("flex min-w-0 flex-wrap items-center gap-x-1 gap-y-0.5 text-sm outline-none", className)}
    >
      {segments.map((segment, i) => (
        <span
          key={i}
          className={cn(
            "flex min-w-0 items-center gap-1",
            folds && i > 0 && i < lastFolded && "max-sm:hidden",
          )}
        >
          {i > 0 && <Separator />}
          {folds && i === lastFolded ? (
            <>
              <button
                type="button"
                aria-label={expandLabel}
                onClick={() => {
                  // The button goes away with the fold, so the trail takes its focus.
                  nav.current?.focus();
                  setExpanded(true);
                }}
                className={cn(STEP_LINK, "px-1 sm:hidden")}
              >
                …
              </button>
              <span className="flex min-w-0 max-sm:hidden">
                {step(segment, false)}
              </span>
            </>
          ) : (
            step(segment, endsAtCurrent && i === segments.length - 1)
          )}
        </span>
      ))}
    </nav>
  );
}
