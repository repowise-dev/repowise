"use client";

/**
 * Every file a change reaches, with the edges the map is drawn from. A server
 * that answers in pages sends the first one without edges, so the whole reach
 * is read once more on arrival; one that sends everything at once is used as is.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { AffectedSignal, BlastRadiusResponse, ChangeBlastRadiusResponse } from "@repowise-dev/types/blast-radius";
import { toFriendlyMessage } from "../lib/errors";
import { appendPage, hasEdges, isPartial, readReach, type Reach } from "./blast-map-model";

export type ReachResult = BlastRadiusResponse & { affected_signals?: AffectedSignal[] } & Partial<ChangeBlastRadiusResponse>;
/** Reads one slice of the picked change; absent for a hand-picked file set, which is never paged. */
export type LoadPage = (input: { offset: number; limit?: number; withGraph?: boolean }) => Promise<ReachResult>;

/** The most files a server sends in one answer. */
export const REACH_PAGE = 5000;

export interface WholeReach {
  /** The analysis with everything read so far. */
  result: ReachResult;
  reach: Reach;
  /** Whether the map can be drawn, is still read, or could not be. */
  map: "ready" | "reading" | "failed";
  error: string | null;
  retry: () => void;
  /** Set while the server has more files than were read: how many of how many, and how to read on. */
  partial: { read: number; total: number; more: (() => void) | undefined; loading: boolean } | null;
}

const FAILED = "Could not read the map.";

/** *first* with the reach of *graph*; the graph answer carries no review, and its counts are the same. */
function withGraph(first: ReachResult, graph: ReachResult): ReachResult {
  const { transitive_affected, affected_signals, test_gaps, next_offset } = graph;
  return {
    ...first,
    transitive_affected,
    test_gaps,
    next_offset: next_offset ?? null,
    ...(affected_signals ? { affected_signals } : {}),
  };
}

export function useWholeReach(first: ReachResult, changedFiles: string[], loadPage: LoadPage | undefined): WholeReach {
  const [read, setRead] = useState<{ first: ReachResult; result: ReachResult } | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const result = read?.first === first ? read.result : first;
  const reaches = (first.transitive_total ?? first.transitive_affected.length) > 0;
  const needsGraph = Boolean(loadPage) && reaches && !hasEdges(result);

  const run = useCallback(async (ask: () => Promise<ReachResult>, of: ReachResult) => {
    setLoading(true);
    setError(null);
    try {
      setRead({ first: of, result: await ask() });
    } catch (err) {
      setError(toFriendlyMessage(err, FAILED));
    } finally {
      setLoading(false);
    }
  }, []);

  const readGraph = () => {
    if (loadPage)
      void run(async () => withGraph(first, await loadPage({ offset: 0, limit: REACH_PAGE, withGraph: true })), first);
  };
  const readGraphRef = useRef(readGraph);
  readGraphRef.current = readGraph;
  // Once per analysis: a failed read waits for the reader rather than retrying in a loop.
  const asked = useRef<ReachResult | null>(null);
  useEffect(() => {
    if (!needsGraph || asked.current === first) return;
    asked.current = first;
    readGraphRef.current();
  }, [first, needsGraph]);

  const reach = useMemo(() => readReach(result, changedFiles), [result, changedFiles]);
  const next = result.next_offset;
  const more =
    loadPage && next != null
      ? () => void run(async () => appendPage(result, await loadPage({ offset: next, limit: REACH_PAGE, withGraph: true })), first)
      : undefined;
  return {
    result,
    reach,
    map: !needsGraph ? "ready" : error ? "failed" : "reading",
    error,
    retry: readGraph,
    partial:
      !needsGraph && isPartial(result)
        ? { read: result.transitive_affected.length, total: result.transitive_total!, more, loading }
        : null,
  };
}
