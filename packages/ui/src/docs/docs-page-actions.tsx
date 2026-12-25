"use client";

import { forwardRef, useState } from "react";
import {
  ChevronDown,
  Download,
  FileText,
  FolderArchive,
  PanelLeft,
  PanelLeftClose,
  PanelRight,
  PanelRightClose,
} from "lucide-react";
import { Spinner } from "../ui/spinner";
import { Button } from "../ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "../ui/popover";
import { ConfidenceBadge } from "../wiki/confidence-badge";
import { READER_PERSONAS, type ReaderPersona } from "./reader-persona";
import { cn } from "../lib/cn";

export interface TreeToggleProps {
  open: boolean | null;
  onToggle: () => void;
  showLabel: string;
  hideLabel: string;
  pagesLabel: string;
  controlsId?: string;
}

/**
 * The pages-tree toggle, the first control in the docs bar and in the row's
 * own flow: positioned over the bar it landed on the view switch at phone
 * widths. It names the pages ("Pages") wherever the tree is not already a
 * visible column, so a closed tree always has a labelled way back.
 */
export const TreeToggle = forwardRef<HTMLButtonElement, TreeToggleProps>(
  function TreeToggle(
    {
      open,
      onToggle,
      showLabel,
      hideLabel,
      pagesLabel,
      controlsId = "docs-pages-tree",
    },
    ref,
  ) {
    const label = open === false ? showLabel : hideLabel;
    return (
      <button
        ref={ref}
        type="button"
        onClick={onToggle}
        aria-label={label}
        aria-expanded={open ?? undefined}
        aria-controls={controlsId}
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
  },
);

/**
 * The reader-level segmented control: how much of a page to show. Render it
 * only when filtering changes the page; on curated pages it is a no-op.
 */
export function ReaderLevelControl({
  persona,
  setPersona,
  className,
}: {
  persona: ReaderPersona;
  setPersona: (next: ReaderPersona) => void;
  className?: string;
}) {
  return (
    <div
      className={cn(
        "inline-flex items-center rounded-md border border-[var(--color-border-default)] p-0.5 shrink-0",
        className,
      )}
      role="group"
      aria-label="Reader level"
    >
      {READER_PERSONAS.map((p) => (
        <button
          key={p.value}
          onClick={() => setPersona(p.value)}
          title={p.hint}
          aria-pressed={persona === p.value}
          className={cn(
            "rounded px-1.5 py-0.5 text-[10px] font-medium transition-colors",
            persona === p.value
              ? "bg-[var(--color-control-selected)] text-[var(--color-control-selected-text)]"
              : "text-[var(--color-text-tertiary)] hover:text-[var(--color-text-primary)]",
          )}
        >
          {p.label}
        </button>
      ))}
    </div>
  );
}

/**
 * Per-page controls for the DocsHeader row: the compact freshness badge and
 * the reader-level control. The reader control renders only when filtering
 * actually changes this page; on curated pages it disappears.
 */
export function DocsPageActions({
  confidence,
  freshnessStatus,
  persona,
  setPersona,
  personaHasEffect,
}: {
  confidence: number;
  freshnessStatus: string;
  persona: ReaderPersona;
  setPersona: (next: ReaderPersona) => void;
  personaHasEffect: boolean;
}) {
  return (
    <>
      <ConfidenceBadge score={confidence} status={freshnessStatus} compact />
      {personaHasEffect && (
        <ReaderLevelControl persona={persona} setPersona={setPersona} />
      )}
    </>
  );
}

/** Insights-rail toggle, header-resident. Shown from 2xl, the breakpoint the
 *  reader draws the rail at: below it the toggle would switch nothing. */
export function SidebarToggle({
  open,
  onToggle,
}: {
  open: boolean;
  onToggle: () => void;
}) {
  return (
    <button
      onClick={onToggle}
      className={cn(
        "hidden 2xl:inline-flex rounded-md p-1.5 transition-colors",
        open
          ? "text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-elevated)] hover:text-[var(--color-text-primary)]"
          : "text-[var(--color-text-tertiary)] hover:bg-[var(--color-bg-elevated)] hover:text-[var(--color-text-primary)]",
      )}
      title={open ? "Hide insights" : "Show insights"}
      aria-label="Insights"
      aria-expanded={open}
    >
      {open ? (
        <PanelRightClose className="h-3.5 w-3.5" />
      ) : (
        <PanelRight className="h-3.5 w-3.5" />
      )}
    </button>
  );
}

/**
 * Single Export menu. The host owns the actual download side-effects (file
 * writes / blob hrefs) — this shell only renders the menu and calls back.
 * There is no "Open full page" item: docs and wiki are one reader now.
 */
export function ExportMenu({
  isExporting,
  onExportPage,
  onExportAll,
  zipHref,
  hasPage,
}: {
  isExporting: boolean;
  onExportPage: () => void;
  onExportAll: () => void;
  zipHref: string;
  hasPage: boolean;
}) {
  const [open, setOpen] = useState(false);
  const itemClass =
    "flex w-full items-center gap-2 rounded px-2 py-1.5 text-xs text-[var(--color-text-secondary)] transition-colors hover:bg-[var(--color-bg-elevated)] hover:text-[var(--color-text-primary)]";

  // The menu is portalled: the docs header scrolls its actions horizontally, and
  // an absolutely positioned menu inside that scroll container gets clipped.
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button
          variant="outline"
          size="sm"
          disabled={isExporting}
          aria-haspopup="menu"
          aria-expanded={open}
        >
          {isExporting ? (
            <Spinner size="sm" className="mr-1.5" />
          ) : (
            <Download className="h-3.5 w-3.5 mr-1.5" />
          )}
          Export
          <ChevronDown className="h-3 w-3 ml-1 opacity-60" />
        </Button>
      </PopoverTrigger>
      <PopoverContent role="menu" align="end" className="w-52 p-1">
        {hasPage && (
          <>
            <button
              role="menuitem"
              className={itemClass}
              onClick={() => {
                setOpen(false);
                onExportPage();
              }}
            >
              <Download className="h-3.5 w-3.5 shrink-0" />
              This page (Markdown)
            </button>
            <div className="my-1 border-t border-[var(--color-border-default)]" />
          </>
        )}
        <button
          role="menuitem"
          className={itemClass}
          onClick={() => {
            setOpen(false);
            onExportAll();
          }}
        >
          <FileText className="h-3.5 w-3.5 shrink-0" />
          All pages (Markdown)
        </button>
        <a
          role="menuitem"
          href={zipHref}
          download
          className={itemClass}
          onClick={() => setOpen(false)}
        >
          <FolderArchive className="h-3.5 w-3.5 shrink-0" />
          ZIP archive
        </a>
      </PopoverContent>
    </Popover>
  );
}
