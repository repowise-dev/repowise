/**
 * Sidebar panel that lists pages linking *into* the current page.
 *
 * Reads ``page.metadata.backlinks`` populated by the backend's
 * interlinking post-processor. Empty/missing metadata renders nothing
 * (graceful fallback for pages generated before interlinking shipped).
 */

import * as React from "react";
import { PageName, RailLabel, pageRefFromId } from "../docs/page-name";
import type { Backlink } from "./wiki-links-types";

export interface BacklinksPanelProps {
  /** ``page.metadata.backlinks`` from the page response. */
  backlinks: Backlink[];
  /** Repo ID for routing the source-page links. */
  repoId: string;
  /** Maximum entries to show before "+N more". */
  limit?: number;
  /** The section label, given how many pages link here. */
  label?: ((count: number) => string) | undefined;
  /** Optional URL builder; defaults to ``/repos/{repoId}/wiki/{pageId}``. */
  buildHref?: (repoId: string, pageId: string) => string;
  /**
   * Render-prop for the link element so the host can plug Next's `<Link>`
   * (or any router link) without dragging a framework dep into ui/.
   * Defaults to a plain `<a>`.
   */
  renderLink?: (props: {
    href: string;
    className: string;
    title: string;
    children: React.ReactNode;
  }) => React.ReactNode;
}

const DEFAULT_LIMIT = 6;

function defaultHref(repoId: string, pageId: string): string {
  // PageIds are like ``file_page:src/foo.py``. The router resolves them
  // via the catch-all slug parameter.
  return `/repos/${repoId}/wiki/${encodeURIComponent(pageId)}`;
}

const LINK_CLASS =
  "block text-[var(--color-text-secondary)] hover:text-[var(--color-text-primary)] transition-colors";

export function BacklinksPanel({
  backlinks,
  repoId,
  limit = DEFAULT_LIMIT,
  label = (count) => `Linked by ${count}`,
  buildHref = defaultHref,
  renderLink,
}: BacklinksPanelProps) {
  if (!backlinks || backlinks.length === 0) {
    return null;
  }

  const visible = backlinks.slice(0, limit);
  const extra = backlinks.length - visible.length;

  return (
    <div>
      <RailLabel>{label(backlinks.length)}</RailLabel>
      <ul className="space-y-2.5">
        {visible.map((bl) => {
          const href = buildHref(repoId, bl.source_page_id);
          const title = bl.source_title;
          const children = (
            <PageName page={pageRefFromId(bl.source_page_id, bl.source_title)} />
          );
          return (
            <li key={bl.source_page_id} className="text-xs">
              {renderLink ? (
                renderLink({ href, className: LINK_CLASS, title, children })
              ) : (
                <a href={href} className={LINK_CLASS} title={title}>
                  {children}
                </a>
              )}
            </li>
          );
        })}
      </ul>
      {extra > 0 && (
        <p className="text-[11px] text-[var(--color-text-tertiary)] mt-2">
          + {extra} more
        </p>
      )}
    </div>
  );
}
