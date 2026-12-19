"use client";

import { useEffect } from "react";

/**
 * Scrolls to the heading a `#<slug>` link names, on mount and on every hash
 * change. A search hit on a document section links here as `file#slug`. The
 * Markdown streams in after the browser's own fragment jump has looked and
 * found nothing, so the jump is made again once the headings exist.
 */
export function HeadingHashScroll() {
  useEffect(() => {
    const go = () => {
      const raw = window.location.hash.slice(1);
      let id = raw;
      try {
        id = decodeURIComponent(raw);
      } catch {
        /* a malformed escape: look the fragment up as written */
      }
      if (id) document.getElementById(id)?.scrollIntoView?.({ block: "start" });
    };
    go();
    window.addEventListener("hashchange", go);
    return () => window.removeEventListener("hashchange", go);
  }, []);
  return null;
}
