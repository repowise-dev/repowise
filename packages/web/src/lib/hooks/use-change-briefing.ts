"use client";

import {
  getChangeBriefing,
  type BriefingDepth,
  type BriefingWindowKind,
  type ChangeBriefingResponse,
} from "@/lib/api/changes";
import { usePolledBriefing } from "@/lib/hooks/use-polled-briefing";
import { sinceQuery } from "@/lib/since-marker";

/** Whether the server is still preparing part of this briefing. */
export function briefingPending(b: ChangeBriefingResponse | undefined): boolean {
  return !!b && (b.prose_status === "writing" || b.coverage.structure_pending > 0);
}

/**
 * The "since you looked" briefing for one window and depth. `marker` is the
 * reader's stored marker, read only for a `since` window; pass `null` for
 * `repoId` to wait (before the marker has been read).
 */
export function useChangeBriefing(
  repoId: string | null,
  kind: BriefingWindowKind,
  depth: BriefingDepth,
  marker: string | null,
) {
  const query = sinceQuery(kind, marker);
  return usePolledBriefing<ChangeBriefingResponse>(
    repoId && query
      ? `change-briefing:${repoId}:${kind}:${query.since ?? ""}:${query.after ?? ""}:${depth}`
      : null,
    () => getChangeBriefing(repoId!, { ...query!, depth }),
    briefingPending,
  );
}
