"use client";

import { forwardRef } from "react";
import { PanelLeft, PanelLeftClose } from "lucide-react";
import { cn } from "../lib/cn";

/** Where the pages tree becomes a column beside the reader: lg, the same
 *  breakpoint as the app sidebar's full width and every other side panel. */
export const TREE_COLUMN = "(min-width: 1024px)";

/**
 * The pages-tree toggle, the first control in the docs bar and in the row's
 * own flow: positioned over the bar it landed on the view switch at phone
 * widths. It names the pages ("Pages") wherever the tree is not already a
 * visible column, so a closed tree always has a labelled way back.
 *
 * Shared by the web docs page and the VS Code webview: the labels are props
 * because the web reads them from next-intl and the webview from its own
 * English `COPY`. The defaults are the web catalog's English strings.
 */
export const TreeToggle = forwardRef<
  HTMLButtonElement,
  {
    open: boolean | null;
    onToggle: () => void;
    /** `aria-label`/`title` when the tree is closed, e.g. "Show pages tree". */
    showTreeLabel?: string;
    /** `aria-label`/`title` when the tree is open, e.g. "Hide pages tree". */
    hideTreeLabel?: string;
    /** The visible label of the tree itself, e.g. "Pages". */
    pagesLabel?: string;
  }
>(function TreeToggle(
  {
    open,
    onToggle,
    showTreeLabel = "Show pages tree",
    hideTreeLabel = "Hide pages tree",
    pagesLabel = "Pages",
  },
  ref,
) {
  const label = open === false ? showTreeLabel : hideTreeLabel;
  return (
    <button
      ref={ref}
      type="button"
      onClick={onToggle}
      aria-label={label}
      aria-expanded={open ?? undefined}
      aria-controls="docs-pages-tree"
      title={label}
      className={cn(
        "flex h-7 shrink-0 items-center gap-1.5 rounded-md px-1.5 text-xs font-medium text-[var(--color-text-secondary)] transition-colors hover:bg-[var(--color-bg-elevated)] hover:text-[var(--color-text-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]",
        open &&
          "bg-[var(--color-bg-elevated)] text-[var(--color-text-primary)] lg:bg-transparent",
      )}
    >
      {open === null ? (
        <>
          <PanelLeft className="h-3.5 w-3.5 lg:hidden" />
          <PanelLeftClose className="hidden h-3.5 w-3.5 lg:block" />
        </>
      ) : open ? (
        <PanelLeftClose className="h-3.5 w-3.5" />
      ) : (
        <PanelLeft className="h-3.5 w-3.5" />
      )}
      <span className={cn(open !== false && "lg:hidden")}>{pagesLabel}</span>
    </button>
  );
});
