"use client";

/**
 * GraphTruncationBanner — states the bound when the server capped the
 * full-graph response to top-N by PageRank, and offers a stepped "load more"
 * escape hatch (one page of importance at a time).
 *
 * A cap is normal on any large repo, not a fault, so this reads as a status
 * line rather than a warning: no amber fill, no alert glyph, no border box. It
 * used to spend all three on a message that fires on every big-repo load, and
 * sat directly above the canvas it was describing. Rule 10 — a marker means
 * there is something to do.
 *
 * Lives in `packages/ui` so the hosted frontend can reuse it.
 */

import type { ReactNode } from "react";
import { cn } from "../lib/cn";
import { formatNumber } from "../lib/format";

export const LOAD_MORE_STEP = 1500;

/**
 * Highest node cap the "load more" ladder will offer.
 *
 * Was 6,000 — a number nothing had rendered, promised while the canvas was
 * still spending 8-12 seconds in an FA2 worker on every load. The layout is
 * seeded-and-painted now (no worker), and the largest graph actually measured
 * end to end is this repo's whole file set: 3,192 nodes / 13,216 edges, which
 * paints immediately. 3,000 is inside that, and it is exactly two presses of
 * the 1,500 step. Raising it again is a benchmark, not an edit.
 */
export const LOAD_MORE_CEILING = 3000;

const SLOW_HINT_THRESHOLD = 3000;

export interface GraphTruncationBannerCopy {
  /** `shown` and `total` arrive as emphasised figures. */
  showing: (shown: ReactNode, total: ReactNode) => ReactNode;
  /** Follows the sentence directly, so it carries its own leading space. */
  slowerHint: string;
  seeAllGrouped: string;
  /** `count` is already formatted. */
  loadMore: (count: string) => string;
}

export const GRAPH_TRUNCATION_BANNER_COPY: GraphTruncationBannerCopy = {
  showing: (shown, total) => (
    <>
      Showing the {shown} most-connected files of {total}.
    </>
  ),
  slowerHint: " Loading more will be slower.",
  seeAllGrouped: "See all of them grouped",
  loadMore: (count) => `Load ${count} more`,
};

export interface GraphTruncationBannerProps {
  /** Files in view and in the repository: the figures the sentence reads. */
  shown: number;
  total: number;
  /** Current node cap in effect; drives the next stepped target. */
  limit: number;
  /** Every node the cap ranks, the most a load can ask for. A graph payload
   *  also carries third-party nodes, so this can exceed `total`; defaults to it. */
  nodeTotal?: number | undefined;
  /** Step the cap up by LOAD_MORE_STEP (capped at LOAD_MORE_CEILING). */
  onLoadMore?: (nextLimit: number) => void;
  /** When known, suggests a healthier scope to switch to. */
  onSwitchToArchitecture?: () => void;
  className?: string;
  copy?: Partial<GraphTruncationBannerCopy> | undefined;
}

/**
 * The banner's figures from a capped graph payload: files, not nodes, because
 * the payload also carries third-party packages and import targets. An older
 * server that sends no file counts falls back to its node counts.
 */
export function truncationFigures(graph: {
  nodes: readonly unknown[];
  total_node_count?: number | null | undefined;
  total_file_count?: number | null | undefined;
  files_in_view?: number | null | undefined;
}): Pick<GraphTruncationBannerProps, "shown" | "total" | "nodeTotal"> {
  const nodeTotal = graph.total_node_count ?? graph.nodes.length;
  return {
    shown: graph.files_in_view ?? graph.nodes.length,
    total: graph.total_file_count ?? nodeTotal,
    nodeTotal,
  };
}

const linkClass =
  "shrink-0 font-medium text-[var(--color-text-secondary)] underline-offset-2 hover:text-[var(--color-text-primary)] hover:underline";

export function GraphTruncationBanner({
  shown,
  total,
  limit,
  nodeTotal,
  onLoadMore,
  onSwitchToArchitecture,
  className,
  copy,
}: GraphTruncationBannerProps) {
  const c = { ...GRAPH_TRUNCATION_BANNER_COPY, ...copy };
  const nextLimit = Math.min(limit + LOAD_MORE_STEP, LOAD_MORE_CEILING, nodeTotal ?? total);
  // Every file already in view: more nodes would only be third-party ones.
  const canLoadMore = nextLimit > limit && shown < total;
  const slowHint = nextLimit > SLOW_HINT_THRESHOLD;

  return (
    <div
      role="status"
      aria-live="polite"
      className={cn(
        "flex flex-wrap items-baseline gap-x-3 gap-y-1 text-[12px] text-[var(--color-text-secondary)]",
        className,
      )}
    >
      <p className="min-w-0 flex-1">
        {c.showing(
          <span className="font-medium tabular-nums text-[var(--color-text-primary)]">
            {formatNumber(shown)}
          </span>,
          <span className="font-medium tabular-nums text-[var(--color-text-primary)]">
            {formatNumber(total)}
          </span>,
        )}
        {slowHint && canLoadMore && c.slowerHint}
      </p>
      {onSwitchToArchitecture && (
        <button type="button" onClick={onSwitchToArchitecture} className={linkClass}>
          {c.seeAllGrouped}
        </button>
      )}
      {onLoadMore && canLoadMore && (
        <button
          type="button"
          onClick={() => onLoadMore(nextLimit)}
          className={linkClass}
        >
          {c.loadMore(formatNumber(Math.min(LOAD_MORE_STEP, nextLimit - limit)))}
        </button>
      )}
    </div>
  );
}
