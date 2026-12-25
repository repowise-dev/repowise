"use client";

import * as React from "react";
import { cn } from "../lib/cn";

export interface ViewTab {
  id: string;
  label: string;
  /** How much is behind this tab, so a clean one says so before it is clicked.
   *  A string carries a unit where the figure needs one ("61%"). */
  badge?: number | string;
  /** Optional leading icon. Lets a host carry a canonical icon for a tab (e.g.
   *  the Architecture/Knowledge-Graph surface) so both apps render the same
   *  glyph from one tab definition instead of hand-rolling their own toggle.
   *  Omit it and the tab is label-only. */
  icon?: React.ReactNode;
  /** Trailing mark the host renders, e.g. the web app's "New" for a tab the
   *  latest release highlighted. */
  mark?: React.ReactNode;
}

export interface ViewTabsProps {
  tabs: ViewTab[];
  value: string;
  onValueChange: (id: string) => void;
  /** The active panel, rendered below the tab row. */
  children?: React.ReactNode;
  /** Id of a panel the host renders itself, for layouts where the panel cannot
   *  be a child (a full-height canvas that must be a flex sibling). The host
   *  puts `role="tabpanel"`, this id and `tabIndex={0}` on that container, and
   *  labels it `aria-labelledby={`${panelId}-tab-${activeTabId}`}` — tab ids are
   *  derived from this value so the host can name them without a callback. */
  panelId?: string;
  className?: string;
  /** Names the row when a page carries more than one, so the two are
   *  distinguishable to a screen reader announcing "tab list". */
  "aria-label"?: string;
}

/** The look of one tab in the row, for a host whose tabs are links to other routes. */
export function viewTabClass(active: boolean): string {
  return cn(
    "inline-flex items-center gap-1.5 whitespace-nowrap border-b-2 border-transparent px-1 -mb-px text-sm font-medium ring-offset-[var(--color-bg-root)] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] focus-visible:ring-offset-2",
    active
      ? "border-[var(--color-tab-active)] text-[var(--color-text-primary)]"
      : "text-[var(--color-text-secondary)] hover:text-[var(--color-text-primary)]",
  );
}

/** A figure beside a tab's name: mono text, no ground. */
export const VIEW_TAB_COUNT_CLASS =
  "font-mono text-[11px] tabular-nums text-[var(--color-text-tertiary)]";

/**
 * The single borderless-underline tab row. Pure presentation: callers own URL
 * sync via `value`/`onValueChange`. Replaces the segmented primitive usage and
 * bespoke `border-b` switchers.
 */
export function ViewTabs({
  tabs,
  value,
  onValueChange,
  children,
  panelId: externalPanelId,
  className,
  "aria-label": ariaLabel,
}: ViewTabsProps) {
  // Stable id base so each tab can be aria-labelled to the shared panel and
  // the panel can point back at the active tab.
  const baseId = React.useId();
  // Derived from the host's panelId when it owns the panel, so the two sides
  // agree on ids without threading a callback.
  const tabId = (id: string) => `${externalPanelId ?? baseId}-tab-${id}`;
  // Only claim a panel we can actually point at: an internal one when children
  // were given, otherwise the host's. With neither, `aria-controls` is dropped
  // rather than left dangling on an element that does not exist.
  const ownsPanel = children != null;
  const panelId = ownsPanel ? `${baseId}-panel` : externalPanelId;
  const tabRefs = React.useRef<Record<string, HTMLButtonElement | null>>({});

  // Keep the active tab in view, since the row's scrollbar is hidden. Only the
  // row scrolls: moving the page here would pull a tab row below the fold into
  // view on load.
  React.useEffect(() => {
    const tab = tabRefs.current[value];
    const row = tab?.parentElement;
    if (!tab || !row) return;
    const left = tab.offsetLeft - row.offsetLeft;
    if (left < row.scrollLeft) row.scrollLeft = left;
    else if (left + tab.offsetWidth > row.scrollLeft + row.clientWidth) {
      row.scrollLeft = left + tab.offsetWidth - row.clientWidth;
    }
  }, [value]);

  // Left/right arrow keys move selection (and focus) between tabs; Home/End
  // jump to the ends. Roving tabIndex keeps a single tab-stop for the row.
  const onKeyDown = (e: React.KeyboardEvent) => {
    const i = tabs.findIndex((t) => t.id === value);
    if (i < 0) return;
    let next = i;
    if (e.key === "ArrowRight") next = (i + 1) % tabs.length;
    else if (e.key === "ArrowLeft") next = (i - 1 + tabs.length) % tabs.length;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = tabs.length - 1;
    else return;
    e.preventDefault();
    const nextTab = tabs[next];
    if (!nextTab) return;
    onValueChange(nextTab.id);
    tabRefs.current[nextTab.id]?.focus();
  };

  return (
    <div className={cn("space-y-4", className)}>
      <div
        role="tablist"
        aria-label={ariaLabel}
        onKeyDown={onKeyDown}
        className="flex items-center gap-4 overflow-x-auto border-b border-[var(--color-border-default)] [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
      >
        {tabs.map((tab) => {
          const active = tab.id === value;
          return (
            <button
              key={tab.id}
              ref={(el) => {
                tabRefs.current[tab.id] = el;
              }}
              id={tabId(tab.id)}
              type="button"
              role="tab"
              aria-selected={active}
              {...(panelId ? { "aria-controls": panelId } : {})}
              tabIndex={active ? 0 : -1}
              onClick={() => onValueChange(tab.id)}
              className={cn(viewTabClass(active), "pb-2")}
            >
              {tab.icon != null && (
                <span className="inline-flex shrink-0 items-center" aria-hidden>
                  {tab.icon}
                </span>
              )}
              {tab.label}
              {/* Mono text, no ground. A filled pill on every tab is a ground
                  that does not respond to anything — the count is a figure, and
                  figures the machine produced are set in mono. */}
              {tab.badge !== undefined && (
                <span className={VIEW_TAB_COUNT_CLASS}>
                  {tab.badge}
                </span>
              )}
              {tab.mark}
            </button>
          );
        })}
      </div>
      {ownsPanel && (
        <div id={panelId} role="tabpanel" aria-labelledby={tabId(value)} tabIndex={0}>
          {children}
        </div>
      )}
    </div>
  );
}
