"use client";

import { useEffect, useRef, useState } from "react";
import useSWR from "swr";
import { ApiClientError } from "@/lib/api/client";
import {
  getChangeBriefing,
  type BriefingDepth,
  type BriefingWindowKind,
  type ChangeBriefingResponse,
} from "@/lib/api/changes";
import { afterParam, sinceParam } from "@/lib/since-marker";

/** While structure is read or prose written, ask again this often... */
export const BRIEFING_POLL_MS = 4_000;
/** ...for at most this long per window and depth; then the page shows what it has. */
export const BRIEFING_POLL_LIMIT_MS = 120_000;

/** Whether the server is still preparing part of this briefing. */
export function briefingPending(b: ChangeBriefingResponse | undefined): boolean {
  return !!b && (b.prose_status === "writing" || b.coverage.structure_pending > 0);
}

function isNotFound(err: unknown): boolean {
  return err instanceof ApiClientError && err.status === 404;
}

/** The SWR key and the `since` and `after` to ask for; no key while a `since` window has no marker yet. */
function briefingRequest(
  repoId: string | null,
  kind: BriefingWindowKind,
  depth: BriefingDepth,
  marker: string | null,
): { key: string | null; since: string | undefined; after: string | undefined } {
  const since = kind === "since" && marker ? sinceParam(marker) : undefined;
  const after = kind === "since" && marker ? afterParam(marker) : undefined;
  if (!repoId || (kind === "since" && !since)) return { key: null, since, after };
  return { key: `change-briefing:${repoId}:${kind}:${since ?? ""}:${after ?? ""}:${depth}`, since, after };
}

/**
 * The "since you looked" briefing for one window and depth. `marker` is the
 * reader's stored marker, read only for a `since` window; pass `null` for
 * `repoId` to wait (before the marker has been read). Refetches every few
 * seconds while the server is still reading structure or writing prose, for
 * up to two minutes. A 404 (no changes indexed) is not retried.
 */
export function useChangeBriefing(
  repoId: string | null,
  kind: BriefingWindowKind,
  depth: BriefingDepth,
  marker: string | null,
) {
  const { key, since, after } = briefingRequest(repoId, kind, depth, marker);
  // When polling for this key started; a new key starts a new two minutes.
  const started = useRef<{ key: string | null; at: number }>({ key: null, at: 0 });
  if (started.current.key !== key) started.current = { key, at: Date.now() };

  const { data, error, isLoading } = useSWR<ChangeBriefingResponse>(
    key,
    () => getChangeBriefing(repoId!, { window: kind, since, after, depth }),
    {
      revalidateOnFocus: false,
      // The app-wide 60 s dedupe would swallow every poll below a minute.
      dedupingInterval: BRIEFING_POLL_MS / 2,
      refreshInterval: (latest) =>
        briefingPending(latest) && Date.now() - started.current.at < BRIEFING_POLL_LIMIT_MS
          ? BRIEFING_POLL_MS
          : 0,
      shouldRetryOnError: (err) => !isNotFound(err),
    },
  );
  // Polling stops after the limit; the page must then say so rather than keep
  // showing "writing" with nothing asking again.
  // Keyed by when polling started too: coming back to a window starts it afresh.
  const [expired, setExpired] = useState<{ key: string; at: number } | null>(null);
  const pending = briefingPending(data);
  useEffect(() => {
    if (!key || !pending) return;
    const at = started.current.at;
    const timer = setTimeout(() => setExpired({ key, at }), Math.max(BRIEFING_POLL_LIMIT_MS - (Date.now() - at), 0));
    return () => clearTimeout(timer);
  }, [key, pending]);
  const stalled = pending && expired?.key === key && expired.at === started.current.at;
  return { briefing: data, error, notFound: isNotFound(error), isLoading, stalled };
}
