"use client";

import { BookOpen, BarChart3, FileWarning } from "lucide-react";
import { cn } from "../lib/cn";
import type { ReaderLinkComponent } from "./docs-reader";

export interface DocsHeaderTab {
  label: string;
  href: string;
  isActive: boolean;
  icon: "explorer" | "freshness" | "drift";
  /** A cheap count shown beside the label, e.g. open drift findings. */
  badge?: number | undefined;
}

const ICONS = {
  explorer: BookOpen,
  freshness: BarChart3,
  drift: FileWarning,
} as const;

/**
 * Single compact chrome row for the documentation surface: the Explorer /
 * Doc freshness / Doc drift view switch as a segmented control, and a right-aligned slot
 * for page-specific actions. Pure presentation — the host resolves tab
 * hrefs/active state and injects a router-aware ``LinkComponent``.
 *
 * The row sits beside the pages tree rather than above it, so the tree keeps
 * the full height of the window and this bar spans only the surface it acts
 * on. It is a region named "Documentation". The page's one h1 is the open
 * page's own title when the host says one is showing (`pageTitled`), and
 * otherwise an unseen "Documentation" heading here, so every docs view has
 * exactly one.
 */
export function DocsHeader({
  tabs,
  LinkComponent,
  leading,
  pageTitled = false,
  children,
}: {
  tabs: DocsHeaderTab[];
  LinkComponent: ReaderLinkComponent;
  /** In-flow control before the view switch, e.g. the pages-tree toggle.
   *  In the row rather than positioned over it, so the two never overlap. */
  leading?: React.ReactNode;
  /** The view below shows a page with its own h1, so this bar adds none. */
  pageTitled?: boolean;
  children?: React.ReactNode;
}) {
  const Link = LinkComponent;
  return (
    // Wraps rather than squeezes: on a narrow screen the actions take a second
    // line, so the view switch keeps its labels and no action is cut off.
    <section
      aria-label="Documentation"
      className="shrink-0 flex min-h-12 flex-wrap items-center gap-x-1.5 gap-y-2 border-b border-[var(--color-border-default)] px-3 py-2 sm:gap-3 sm:px-6"
    >
      {!pageTitled && <h1 className="sr-only">Documentation</h1>}

      {leading}

      <nav
        // h-7 to match the bar's right-hand controls (Search, More).
        className="flex h-7 shrink-0 items-center rounded-lg bg-[var(--color-bg-elevated)] p-0.5"
        aria-label="Docs views"
      >
        {tabs.map((tab) => {
          const Icon = ICONS[tab.icon];
          return (
            <Link
              key={tab.href}
              href={tab.href}
              aria-current={tab.isActive ? "page" : undefined}
              title={tab.label}
              className={cn(
                "flex h-6 items-center gap-1.5 rounded-md px-2 text-xs font-medium whitespace-nowrap transition-colors sm:px-2.5",
                tab.isActive
                  ? "bg-[var(--color-bg-surface)] text-[var(--color-text-primary)] shadow-sm"
                  : "text-[var(--color-text-tertiary)] hover:text-[var(--color-text-secondary)]",
              )}
            >
              <Icon aria-hidden className="hidden h-3.5 w-3.5 shrink-0 sm:block" />
              <span>{tab.label}</span>
              {tab.badge !== undefined && (
                <span className="font-mono text-[10px] font-normal tabular-nums text-[var(--color-text-tertiary)]">
                  {tab.badge}
                </span>
              )}
            </Link>
          );
        })}
      </nav>

      {/* Wraps to its own line before it squeezes the switch; scrolls only
          when even a full line is too narrow. */}
      <div className="ml-auto flex min-w-0 items-center gap-1.5 sm:gap-2 overflow-x-auto">
        {children}
      </div>
    </section>
  );
}
