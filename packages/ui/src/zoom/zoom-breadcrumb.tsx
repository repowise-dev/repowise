"use client";

/**
 * "You are here" breadcrumb for the zoom canvas. Renders the root -> focus chain
 * the canvas reports; clicking a crumb flies the camera to that node. Purely
 * presentational: the host owns the chain state and the fly callback, and
 * passes a translated accessible name when it has one.
 */

import { ChevronRight, Home } from "lucide-react";
import type { ZoomNode } from "./types";

export interface ZoomBreadcrumbProps {
  chain: ZoomNode[];
  onCrumb: (id: string) => void;
  /** Accessible name of the nav landmark. */
  label?: string;
}

export function ZoomBreadcrumb({ chain, onCrumb, label = "Zoom location" }: ZoomBreadcrumbProps) {
  const root = chain[0];
  // At the root there is nowhere to go back to.
  if (!root || chain.length < 2) return null;
  const rest = chain.slice(1);

  return (
    <nav
      aria-label={label}
      className="flex min-w-0 items-center gap-1 overflow-x-auto text-xs text-[var(--color-text-secondary)]"
    >
      <button
        type="button"
        onClick={() => onCrumb(root.id)}
        className="flex shrink-0 items-center gap-1 rounded px-1.5 py-1 hover:bg-[var(--color-bg-wash-hover)] hover:text-[var(--color-text-primary)]"
        title={root.name}
      >
        <Home className="h-3.5 w-3.5" />
        <span className="hidden sm:inline">{root.name}</span>
      </button>
      {rest.map((node, i) => {
        const isLast = i === rest.length - 1;
        return (
          <span key={node.id} className="flex shrink-0 items-center gap-1">
            <ChevronRight className="h-3.5 w-3.5 text-[var(--color-text-muted)]" />
            {isLast ? (
              <span className="max-w-[16rem] truncate px-1 py-1 font-medium text-[var(--color-text-primary)]">
                {node.name}
              </span>
            ) : (
              <button
                type="button"
                onClick={() => onCrumb(node.id)}
                className="max-w-[12rem] truncate rounded px-1.5 py-1 hover:bg-[var(--color-bg-wash-hover)] hover:text-[var(--color-text-primary)]"
                title={node.path || node.name}
              >
                {node.name}
              </button>
            )}
          </span>
        );
      })}
    </nav>
  );
}
