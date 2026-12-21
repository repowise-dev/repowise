"use client";

import { useEffect } from "react";

/**
 * Brings the element the URL fragment names into view once it exists. The
 * change page streams its structure in after the browser's own fragment jump
 * has looked and found nothing, so a link from the briefing to one interface
 * row (`#api:<symbol_id>`) would otherwise land at the top of the page.
 */
export function HashTargetScroll() {
  useEffect(() => {
    let id = window.location.hash.slice(1);
    try {
      id = decodeURIComponent(id);
    } catch {
      /* a malformed escape: look the fragment up as written */
    }
    const el = id ? document.getElementById(id) : null;
    el?.scrollIntoView?.({ block: "center" });
    // Keyboard and screen reader land on the row too (it carries tabIndex -1).
    el?.focus?.({ preventScroll: true });
  }, []);
  return null;
}
