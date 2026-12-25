"use client";

import { cn } from "../lib/cn";
import { VIEW_TAB_COUNT_CLASS, viewTabClass } from "../shared/view-tabs";
import type { ReaderLinkComponent } from "./docs-reader";

export interface DocsHeaderTab {
  label: string;
  href: string;
  isActive: boolean;
  /** Which view this is. No longer drawn: the tabs are plain text. */
  icon: "explorer" | "freshness" | "drift";
  /** A cheap count shown beside the label when above zero, e.g. open drift findings. */
  badge?: number | undefined;
}

/**
 * Single compact chrome row for the documentation surface: the Explorer /
 * Doc freshness / Doc drift view switch as underline tabs, and a right-aligned slot
 * for page-specific actions, which are borderless. Pure presentation — the host resolves tab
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
      className="shrink-0 flex min-h-12 flex-wrap items-center gap-x-3 border-b border-[var(--color-border-default)] px-3 sm:gap-x-4 sm:px-6"
    >
      {!pageTitled && <h1 className="sr-only">Documentation</h1>}

      {leading}

      {/* As tall as the bar, so the active underline lies on its hairline. */}
      <nav className="flex min-h-12 shrink-0 items-stretch gap-3 sm:gap-4" aria-label="Docs views">
        {tabs.map((tab) => (
          <Link
            key={tab.href}
            href={tab.href}
            aria-current={tab.isActive ? "page" : undefined}
            // The ring sits inside: the tab is as tall as the bar, which would clip it.
            className={cn(viewTabClass(tab.isActive), "focus-visible:ring-inset focus-visible:ring-offset-0")}
          >
            <span>{tab.label}</span>
            {tab.badge ? <span className={VIEW_TAB_COUNT_CLASS}>{tab.badge}</span> : null}
          </Link>
        ))}
      </nav>

      {/* Wraps to its own line before it squeezes the switch; scrolls only
          when even a full line is too narrow. */}
      <div className="ml-auto flex min-w-0 items-center gap-1 overflow-x-auto">
        {children}
      </div>
    </section>
  );
}
