"use client";

import * as React from "react";
import { config } from "@/lib/config";

/** Where the sidebar has room for its full width: lg, the same breakpoint
 *  every side panel (docs pages tree, settings nav, graph inspector) uses to
 *  become a column. Between md and lg it is the icon rail. */
export const SIDEBAR_FULL = "(min-width: 1024px)";

/**
 * Whether the desktop sidebar shows icons only. A choice made with its toggle
 * is kept across reloads and wins at every width; until one is made the width
 * decides, live, so a window narrowed below lg folds to the rail.
 *
 * Starts full (the server cannot see the viewport); the layout effect corrects
 * it before the first paint after hydration.
 */
export function useSidebarCollapsed(): [boolean, () => void] {
  const [collapsed, setCollapsed] = React.useState(false);
  const chosen = React.useRef<boolean | null>(null);

  React.useLayoutEffect(() => {
    chosen.current = config.getSidebarCollapsed();
    const mq = typeof window.matchMedia === "function" ? window.matchMedia(SIDEBAR_FULL) : null;
    const apply = () => setCollapsed(chosen.current ?? !(mq?.matches ?? true));
    apply();
    mq?.addEventListener("change", apply);
    return () => mq?.removeEventListener("change", apply);
  }, []);

  const toggle = React.useCallback(() => {
    const next = !collapsed;
    chosen.current = next;
    config.setSidebarCollapsed(next);
    setCollapsed(next);
  }, [collapsed]);

  return [collapsed, toggle];
}
