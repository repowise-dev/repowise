"use client";

/**
 * One edge's evidence rows through the host's loader: one kind, one
 * direction, no paging. A reply for an earlier edge is dropped.
 */

import { useEffect, useState } from "react";
import type { ServiceLinkEntry, ServiceLinksBetween } from "@repowise-dev/types/workspace";
import { isStale, type LoadLinksBetween } from "./link-evidence";

export interface EdgeRoutes {
  loading: boolean;
  error: boolean;
  /** Rows of the edge's kind running source to target, at most `limit`. */
  rows: ServiceLinkEntry[];
  /** Rows of that kind and direction on the server. */
  total: number;
  stale: boolean;
}

const EDGE_LOADING: EdgeRoutes = { loading: true, error: false, rows: [], total: 0, stale: false };
const EDGE_FAILED: EdgeRoutes = { loading: false, error: true, rows: [], total: 0, stale: false };

/** One edge's rows from a page of its pair: its kind, source to target. */
function edgeRoutesFrom(page: ServiceLinksBetween, kind: string): EdgeRoutes {
  // Files that change together run neither way.
  const runs = (r: { direction: string }) => r.direction === "a_to_b" || r.direction === "both";
  const total = page.totals.find((t) => t.kind === kind && runs(t))?.count ?? 0;
  return { loading: false, error: false, rows: page.links.filter(runs), total, stale: isStale(page) };
}

/**
 * The routes behind one edge: its kind, from its source (the consumer) to its
 * target. Rows come ordered by direction, so the first page holds this
 * direction's rows first. Null without a loader or without an edge to read.
 */
export function useEdgeRoutes(
  load: LoadLinksBetween | undefined,
  edge: { source: string; target: string; kind: string } | null,
  limit: number,
): EdgeRoutes | null {
  const [state, setState] = useState<{ key: string; value: EdgeRoutes } | null>(null);
  const source = edge?.source ?? "";
  const target = edge?.target ?? "";
  const kind = edge?.kind ?? "";
  const key = `${source}\u0000${target}\u0000${kind}`;
  useEffect(() => {
    if (!load || !source) return;
    let cancelled = false;
    load(source, target, { kind, limit }).then(
      (page) => !cancelled && setState({ key, value: edgeRoutesFrom(page, kind) }),
      () => !cancelled && setState({ key, value: EDGE_FAILED }),
    );
    return () => {
      cancelled = true;
    };
  }, [load, source, target, kind, key, limit]);
  if (!load || !edge) return null;
  return state?.key === key ? state.value : EDGE_LOADING;
}
