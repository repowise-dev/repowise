"use client";

import { useEffect } from "react";

const HEADINGS = "h1[id], h2[id], h3[id], h4[id], h5[id], h6[id]";

/** Runs of hyphens collapsed and the ends trimmed, the way the indexer's
 *  section slug is cut. The rendered id keeps `setup---linux` for
 *  "Setup - Linux" where the section is `setup-linux`. */
function squash(slug: string): string {
  return slug.replace(/-+/g, "-").replace(/^-|-$/g, "");
}

function headingFor(slug: string): HTMLElement | undefined {
  const headings = Array.from(document.querySelectorAll<HTMLElement>(HEADINGS));
  return headings.find((h) => h.id === slug) ?? headings.find((h) => squash(h.id) === slug);
}

/**
 * Scrolls to the heading a `#<slug>` link names, on mount and on every hash
 * change. A search hit on a document section links here as `file#slug`. The
 * Markdown streams in after the browser's own fragment jump has looked and
 * found nothing, so the jump is made again once the headings exist. Only
 * headings are matched, so a fragment naming page chrome moves nothing.
 *
 * Ceiling: a heading the indexer slugs differently (non-ASCII text, a repeated
 * title it numbers `-2`) is not found and the page stays at the top.
 */
export function HeadingHashScroll() {
  useEffect(() => {
    const go = () => {
      const raw = window.location.hash.slice(1);
      let slug = raw;
      try {
        slug = decodeURIComponent(raw);
      } catch {
        /* a malformed escape: look the fragment up as written */
      }
      if (slug) headingFor(slug)?.scrollIntoView?.({ block: "start" });
    };
    go();
    window.addEventListener("hashchange", go);
    return () => window.removeEventListener("hashchange", go);
  }, []);
  return null;
}
